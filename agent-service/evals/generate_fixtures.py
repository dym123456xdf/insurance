"""用 MinerU 解析条款 PDF，生成评测用的 fixture（**一次性脚本**）。

**分工：fixture 是固化输入，MinerU 只在生成 fixture 时用一次。**

本脚本是整条评测链路上**唯一**需要 MinerU 密钥、需要外网的地方。
它把条款 PDF 解析成规范 Markdown，落盘到 `data/eval/fixtures/<product_id>.md`，
并把内容的 sha256 登记进 `data/eval/fixtures/index.json`。

之后评测（`evals/fixtures_to_collection.py` → `evals/run_retrieval_eval.py`）
与 CI 都只读 fixture，不再碰 MinerU——这样评测的输入完全确定，
本地与 CI 产生同样的子块、同样的向量，指标可复现。

用法：

    .venv/bin/python -m evals.generate_fixtures --product-id 1 --product-id 6
    .venv/bin/python -m evals.generate_fixtures --all
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from sqlalchemy import select  # noqa: E402

from app.core.logging import get_logger  # noqa: E402
from app.infra.database import AsyncSessionFactory  # noqa: E402
from app.modules.product.models import Product  # noqa: E402
from app.rag.eval.golden_set import compute_sha256  # noqa: E402

logger = get_logger(__name__)

DEFAULT_FIXTURES_DIR = APP_ROOT / "data" / "eval" / "fixtures"
INDEX_NAME = "index.json"

# 大模型整理 Markdown 时的输出预算。
#
# 生产默认是 10000（`RAGPipeline` 的默认值，不变）。fixture 生成要用更大的：
# 一份 60 页条款的 Markdown 远超 1 万 token，截断出来的 fixture 少了大半个文档——
# 而「后半截条款不见了」这件事**不报错**，只会让评测集静默地只覆盖前半截。
DEFAULT_MARKDOWN_MAX_TOKENS = 32768


async def _load_products(product_ids: list[int] | None) -> list[Product]:
    async with AsyncSessionFactory() as session:
        stmt = select(Product).order_by(Product.id)
        if product_ids:
            stmt = stmt.where(Product.id.in_(product_ids))
        result = await session.scalars(stmt)
        return list(result.all())


def _read_index(fixtures_dir: Path) -> dict[str, dict]:
    index_path = fixtures_dir / INDEX_NAME
    if not index_path.exists():
        return {}
    raw = json.loads(index_path.read_text(encoding="utf-8"))
    entries = raw.get("fixtures", raw) if isinstance(raw, dict) else {}
    return dict(entries) if isinstance(entries, dict) else {}


def _write_index(fixtures_dir: Path, entries: dict[str, dict]) -> None:
    index_path = fixtures_dir / INDEX_NAME
    payload = {"fixtures": {key: entries[key] for key in sorted(entries, key=lambda k: int(k))}}
    index_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


async def generate(
    product_ids: list[int] | None = None,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    markdown_max_tokens: int = DEFAULT_MARKDOWN_MAX_TOKENS,
    raw_dump_dir: Path | None = None,
) -> int:
    """生成 fixture。返回生成的数量。"""
    fixtures_dir.mkdir(parents=True, exist_ok=True)

    products = await _load_products(product_ids)
    if not products:
        logger.warning("没有找到任何产品")
        return 0

    from app.rag import init_rag, vector_store
    from app.rag.pipeline import RAGPipeline

    init_rag()

    # 单独构造 Pipeline：fixture 的 Markdown 整理要用更大的输出预算
    # （生产默认 10000 不变，见 RAGPipeline.__init__ 的说明）
    pipeline = RAGPipeline(vector_store, markdown_max_tokens=markdown_max_tokens)

    entries = _read_index(fixtures_dir)
    generated = 0
    for product in products:
        logger.info(f"解析产品 {product.id}（{product.name}）的条款：{product.clause_name}")
        parsed = await asyncio.to_thread(pipeline.parse_clause, product)
        markdown = parsed.markdown
        if not markdown or not markdown.strip():
            logger.error(f"产品 {product.id} 解析结果为空，跳过")
            continue

        if raw_dump_dir is not None:
            # 诊断用：把 MinerU 的原始 Markdown 也落盘，便于对比「整理版 vs 原始版」
            raw_dump_dir.mkdir(parents=True, exist_ok=True)
            raw_path = raw_dump_dir / f"{product.id}.raw.md"
            raw_path.write_text(parsed.raw, encoding="utf-8")
            logger.info(f"  原始 Markdown 已落盘：{raw_path}（{len(parsed.raw)} 字符）")

        fixture_path = fixtures_dir / f"{product.id}.md"
        fixture_path.write_text(markdown, encoding="utf-8")
        sha256 = compute_sha256(fixture_path)
        entries[str(product.id)] = {
            "product_id": product.id,
            "file": fixture_path.name,
            "sha256": sha256,
            "product_name": product.name,
            "category": product.category,
            "chars": len(markdown),
            # fixture 的来源：llm-optimized（大模型整理过）/ mineru-raw（回退到原始 Markdown）
            "source": parsed.source,
            "truncated": parsed.truncated,
            "raw_chars": len(parsed.raw),
        }
        _write_index(fixtures_dir, entries)
        logger.info(
            f"产品 {product.id} 的 fixture 已写入 {fixture_path}"
            f"（sha256 {sha256[:12]}…，{len(markdown)} 字符，来源 {parsed.source}）"
        )
        generated += 1

    return generated


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用 MinerU 解析条款生成评测 fixture")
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
        help="处理 products 表里的全部产品",
    )
    parser.add_argument(
        "--fixtures-dir",
        type=Path,
        default=DEFAULT_FIXTURES_DIR,
        help=f"fixture 目录（默认 {DEFAULT_FIXTURES_DIR}）",
    )
    parser.add_argument(
        "--dump-raw",
        type=Path,
        default=None,
        help="诊断用：把 MinerU 的原始 Markdown 也落盘到这个目录",
    )
    parser.add_argument(
        "--markdown-max-tokens",
        type=int,
        default=DEFAULT_MARKDOWN_MAX_TOKENS,
        help=(
            "大模型整理 Markdown 的输出预算。"
            f"默认 {DEFAULT_MARKDOWN_MAX_TOKENS}——比生产的 10000 大，"
            "因为长条款被截断出来的 fixture 会少掉大半个文档，而且不报错"
        ),
    )
    args = parser.parse_args(argv)

    product_ids = None if (args.all or not args.product_ids) else args.product_ids
    generated = asyncio.run(
        generate(
            product_ids=product_ids,
            fixtures_dir=args.fixtures_dir,
            markdown_max_tokens=args.markdown_max_tokens,
            raw_dump_dir=args.dump_raw,
        )
    )
    print(f"生成了 {generated} 个 fixture")
    return 0


if __name__ == "__main__":
    sys.exit(main())
