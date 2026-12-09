"""用大模型批量生成**候选**评测问题（人工校验前）。

**LLM 只负责提效，不负责正确性。** 本脚本产出的每一条候选都带
`verified: false`，**不计入任何指标**——真正进评测集的是人工逐条核对过、
把 `verified` 改成 `true` 的那些（见 `data/eval/README.md` 的维护约定）。

**期望路径怎么保证「逐字来自 Markdown」**：脚本自己用**生产同款**的
`MarkdownHeaderTextSplitter` 把 fixture 切成小节，拿到每个小节的完整标题路径
（形如 `["第六章 保险责任", "6.1 住院医疗"]`），编成带编号的目录交给模型；
模型只回答「第几号小节 + 问题是什么」，脚本再把编号换回路径。
这样模型**不可能**编造路径——它连路径字符串都写不出来。

用法：

    .venv/bin/python -m evals.generate_golden_candidates --product-id 6
    .venv/bin/python -m evals.generate_golden_candidates --all
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from langchain_text_splitters import MarkdownHeaderTextSplitter  # noqa: E402

from app.core.logging import configure_logging, get_logger  # noqa: E402
from app.infra.llm import build_chat_model  # noqa: E402
from app.rag.eval.golden_set import load_fixture_index  # noqa: E402

logger = get_logger(__name__)

DEFAULT_FIXTURES_DIR = APP_ROOT / "data" / "eval" / "fixtures"
DEFAULT_CANDIDATES_DIR = APP_ROOT / "data" / "eval" / "candidates"

# 一批放几个小节。批太大 → 模型输出被 max_tokens 截断（MiniMax-M3 的推理
# token 与正文共用预算），批太小 → 调用次数多、慢。
SECTIONS_PER_BATCH = 6

# 每小节要几条问题。1~2 条比较自然：一条口语化、一条偏精确引用。
MAX_QUESTIONS_PER_SECTION = 2

# 每条小节给模型看多少字正文。太多挤占输出预算，太少模型编不出合理问题。
EXCERPT_CHARS = 700

PROMPT_TEMPLATE = """下面是一份保险条款的若干小节。请针对每个小节提出**用户会怎么问**的问题。

要求：
1. 问题必须是**用户视角的口语化提问**（「住院能报吗」「要等多久」「理赔要什么材料」），
   不是条款原句的复述。
2. 每条问题必须对应**下面明确给出的某一个小节编号**——只允许引用目录里真实存在的小节。
   不要自己编造章节标题，也不要改写字幕（标题里的空格、标点都必须原样保留）。
3. 不确定这个条款能不能回答某个问题，就**少提几条**，宁可少提也不要编。
4. 每个小节最多提 {max_questions} 条问题。
5. 标注问题类型：
   - `exact`：用户明确引用了条款编号、专有名词或具体术语（例：「第 3 条等待期是多久」「豁免既往症怎么算」）
   - `semantic`：用户用自己的话描述场景，需要语义理解才能匹配上（例：「刚买没多久就出险能赔吗」）
6. 只输出 JSON，不要解释、不要代码围栏。格式：

{{"items": [{{"section": 3, "query": "...", "query_type": "exact"}}]}}

可用小节目录（编号 → 标题路径 + 正文摘录）：

{catalog}
"""


def _split_sections(markdown: str) -> list[dict]:
    """按**生产同款**的切分器把小节切开，拿到完整标题路径。

    必须用同一个切分器：标题路径是「逐元素相等」判定命中的锚点，
    切分方式不同 → 路径不同 → 标注全失配。
    """
    splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=[
            ("#", "h1"),
            ("##", "h2"),
            ("###", "h3"),
            ("####", "h4"),
        ],
        strip_headers=True,
    )
    sections: list[dict] = []
    for section in splitter.split_text(markdown):
        path = [str(value) for value in section.metadata.values()]
        content = (section.page_content or "").strip()
        if not path or not content:
            continue
        sections.append({"path": path, "content": content})
    return sections


def _build_catalog(sections: list[dict], start: int = 1) -> str:
    lines = []
    for offset, section in enumerate(sections):
        index = start + offset
        path_text = " > ".join(section["path"])
        excerpt = section["content"][:EXCERPT_CHARS]
        lines.append(f"[{index}] 标题路径：{path_text}")
        lines.append(f"     正文摘录：{excerpt}")
    return "\n".join(lines)


def _response_text(response: Any) -> str:
    """取模型回复的纯文本。

    OpenAI 兼容接口的 `content` 可能是字符串，也可能是内容块列表
    （`[{"type": "text", "text": "..."}, ...]`）——两种都要能取到。
    """
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return str(content)


def _extract_json(text: str) -> list[dict]:
    """从模型回复里抠出 JSON 数组。

    模型有时会带上解释文字或代码围栏，所以用「第一个 [ 到最后一个 ]」截取，
    再逐层 try/except 兜底。
    """
    candidates = []
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    candidates.append(text)

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            # 再试一次：把尾部多余的逗号去掉
            cleaned = re.sub(r",\s*([\]}])", r"\1", candidate)
            try:
                parsed = json.loads(cleaned)
            except json.JSONDecodeError:
                continue
        if isinstance(parsed, dict):
            parsed = parsed.get("items", [])
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    return []


def generate_for_product(
    product_id: int,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    candidates_dir: Path = DEFAULT_CANDIDATES_DIR,
    batch_size: int = SECTIONS_PER_BATCH,
) -> list[dict]:
    """为一个产品生成候选问题。"""
    fixture_path = fixtures_dir / f"{product_id}.md"
    if not fixture_path.exists():
        logger.warning(f"产品 {product_id} 没有 fixture：{fixture_path}，跳过")
        return []

    markdown = fixture_path.read_text(encoding="utf-8")
    sections = _split_sections(markdown)
    if not sections:
        logger.warning(f"产品 {product_id} 的 fixture 切不出小节，跳过")
        return []

    model = build_chat_model(max_tokens=16000, temperature=0.6)

    candidates: list[dict] = []
    failed_batches: list[int] = []
    for batch_start in range(0, len(sections), batch_size):
        batch = sections[batch_start : batch_start + batch_size]
        catalog = _build_catalog(batch, start=batch_start + 1)
        prompt = PROMPT_TEMPLATE.format(
            max_questions=MAX_QUESTIONS_PER_SECTION,
            catalog=catalog,
        )
        # 单批失败不能拖垮整个产品：条款里某个小节可能触发模型服务的内容
        # 审核（医疗险的疾病定义、责任免除这类文本实测会被判 422
        # `input new_sensitive`），或者网络抖动。一批坏掉就跳过这一批，
        # 其余批次照常产出——少几条候选不影响评测集建设，人工校验时补上即可。
        try:
            response = model.invoke(
                [
                    {"role": "system", "content": "你是保险条款评测集的设计者。"},
                    {"role": "user", "content": prompt},
                ]
            )
        except Exception as exc:  # noqa: BLE001 - 单批失败必须能降级
            logger.warning(
                f"产品 {product_id} 第 {batch_start // batch_size + 1} 批生成失败"
                f"（{type(exc).__name__}: {str(exc)[:160]}），跳过这一批"
            )
            failed_batches.append(batch_start // batch_size + 1)
            continue
        items = _extract_json(_response_text(response))
        if not items:
            logger.warning(
                f"产品 {product_id} 第 {batch_start // batch_size + 1} 批没有解析出候选，"
                f"原文前 200 字：{_response_text(response)[:200]}"
            )
            continue

        for item in items:
            index = item.get("section")
            query = str(item.get("query") or "").strip()
            if not isinstance(index, int) or not query:
                continue
            # 编号是 1-based 且从本批起始编号开始；越界说明模型编了编号
            offset = index - (batch_start + 1)
            if offset < 0 or offset >= len(batch):
                logger.warning(f"产品 {product_id} 候选引用了越界的小节编号 {index}，丢弃")
                continue
            section = batch[offset]
            candidates.append(
                {
                    "id": f"cand-{product_id:02d}-{len(candidates) + 1:03d}",
                    "product_id": product_id,
                    "query": query,
                    "expected_section_paths": [list(section["path"])],
                    "source": "llm-generated",
                    "verified": False,
                    "query_type": str(item.get("query_type") or "semantic"),
                    "excerpt": section["content"][:200],
                }
            )

    candidates_dir.mkdir(parents=True, exist_ok=True)
    output_path = candidates_dir / f"{product_id}.jsonl"
    output_path.write_text(
        "\n".join(
            json.dumps(candidate, ensure_ascii=False) for candidate in candidates
        )
        + ("\n" if candidates else ""),
        encoding="utf-8",
    )
    logger.info(f"产品 {product_id}：生成 {len(candidates)} 条候选 → {output_path}")
    if failed_batches:
        logger.warning(
            f"产品 {product_id}：第 {failed_batches} 批生成失败（已跳过），"
            f"这些小节暂时没有候选问题"
        )
    return candidates


def main(argv: list[str] | None = None) -> int:
    configure_logging("INFO")
    parser = argparse.ArgumentParser(description="用大模型生成候选评测问题")
    parser.add_argument(
        "--product-id",
        type=int,
        action="append",
        dest="product_ids",
        help="只处理指定产品（可重复）",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="处理所有有 fixture 的产品",
    )
    parser.add_argument(
        "--fixtures-dir", type=Path, default=DEFAULT_FIXTURES_DIR, help="fixture 目录"
    )
    parser.add_argument(
        "--candidates-dir", type=Path, default=DEFAULT_CANDIDATES_DIR, help="候选输出目录"
    )
    parser.add_argument(
        "--batch-size", type=int, default=SECTIONS_PER_BATCH, help="每批几个小节"
    )
    args = parser.parse_args(argv)

    index = load_fixture_index(args.fixtures_dir)
    product_ids = (
        sorted(index.keys())
        if (args.all or not args.product_ids)
        else sorted(set(args.product_ids))
    )
    if not product_ids:
        print("没有可处理的产品（先跑 evals.generate_fixtures 生成 fixture）")
        return 1

    total = 0
    for product_id in product_ids:
        total += len(
            generate_for_product(
                product_id,
                fixtures_dir=args.fixtures_dir,
                candidates_dir=args.candidates_dir,
                batch_size=args.batch_size,
            )
        )
    print(f"共生成 {total} 条候选")
    return 0


if __name__ == "__main__":
    sys.exit(main())
