"""RAG 入库链路：将 PDF 加载解析 成 Markdown → 切分 → 子块向量化 → 子块入 Milvus / 父块入 PostgreSQL。

**分工：fixture 是固化输入，MinerU 只在生成 fixture 时用一次。**

本模块的入库被拆成两段：

- `ingest(product)`：**解析 PDF**（MinerU 云端 + 大模型整理）→ 调 `ingest_markdown`。
- `ingest_markdown(product, markdown)`：**切分 → 入库**，不做任何解析。

拆分的理由是评测（openspec 变更 `add-rag-retrieval-eval`）：评测要重复入库很多次，
每次都去调 MinerU 会让评测依赖密钥、依赖外网、而且每次解析出的 Markdown 可能有
细微差异——那样评测结果就不可复现。所以评测用的是**已解析好的条款 Markdown**
（`data/eval/fixtures/<product_id>.md`，随仓库提交），入库时直接走
`ingest_markdown`，**一行 MinerU 代码都不用碰**。

MinerU 只在「生成 fixture」这一步用一次（`evals/generate_fixtures.py`），
生成后的 fixture 进仓库，评测与 CI 都只读 fixture。

`ingest_markdown` 是 `ingest` 的后半段，**原 `ingest` 的行为完全不变**。
"""

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from langchain_core.documents import Document
from langchain_milvus import Milvus
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)
from mineru import MinerU

from app.core.config import APP_ROOT, settings
from app.infra.llm import build_chat_model
from app.infra.database import AsyncSessionFactory
from app.modules.product.models import Product
from app.rag.models import ParentChunk
from app.rag.repository import ParentChunkRepository
from app.core.logging import get_logger
logger = get_logger(__name__)


MARKDOWN_OPTIMIZATION_PROMPT = """
下面这份 Markdown 文档是从保险条款 PDF 解析得来，由于 PDF 中的各个小节是以表格形式存在，所以解析时出现错乱。你分析内容，帮我转为格式正确的 Markdown，特别是标题编号要正确。
- 标题等级要从 1 级标题开始，逐层增加，目录和文档名不计入标题等级。
- 输出结果中不要包含正文开始之前的部分。
- 输出结果只包含 Markdown 正文，不要解释或代码围栏。
- 不要修改保险条款。
""".strip()


def _count_headings(markdown: str) -> int:
    """数 Markdown 标题（`#`~`####`）的个数。"""
    count = 0
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            hashes = stripped.split(" ", 1)[0]
            if 1 <= len(hashes) <= 4 and set(hashes) == {"#"}:
                count += 1
    return count


def _looks_truncated(raw: str, optimized: str) -> bool:
    """判断「整理后的 Markdown」是不是被截断了一半。

    **为什么不能只看 `finish_reason`**：MiniMax 的 Token Plan 额度用尽时，
    会在**生成过程中**把响应掐断，而响应里的 `finish_reason` 仍然是 `stop`
    ——服务端认为这次请求正常结束了。

    所以用两个**互相独立**的信号：

    1. **长度比**：整理这一步「不修改保险条款」，主要做的是补标题层级、去目录、
       修表格。去掉目录会让长度略降（一份 60 页条款的目录通常不到 5%），
       但不可能砍掉一半以上。低于 60% 即判为截断。
    2. **标题数比**（更可靠）：整理要求「不修改保险条款」，所以**标题必须全在**。
       整理后的标题数少于原始的 80%，说明后半截的小节根本没被输出。
       长度比可能被「表格被压缩」之类的正常收缩掩盖，标题数不会。

    实测：一份 63 页的少儿重疾条款被截断后，字符数只掉了约 35%（长度比没抓到），
    但标题数从 206 掉到不足 200 且最后一个小节停在半句话上——靠标题数才认出来。
    """
    if not optimized.strip():
        return True

    if len(raw) >= 2000 and len(optimized) < len(raw) * 0.6:
        return True

    raw_headings = _count_headings(raw)
    if raw_headings >= 5 and _count_headings(optimized) < raw_headings * 0.8:
        return True

    return False


@dataclass
class ParsedClause:
    """一份条款的解析结果（**只给 fixture 生成用**）。

    记录三件事，让 fixture 的来源是**可审计**的，而不是「反正存下来了」：

    - `markdown`：最终采用的文本（整理过的，或回退后的原始 Markdown）；
    - `raw`：MinerU 的原始 Markdown；
    - `optimized`：大模型整理的结果（`None` = 整理失败）；
    - `truncated`：整理结果是否疑似被截断；
    - `source`：最终文本来自哪条路径（`llm-optimized` / `mineru-raw`）。
    """

    markdown: str
    raw: str
    optimized: str | None
    truncated: bool
    source: str


# embedding 分批大小。一批 = 一次 /api/embed 请求。
#
# 32 是个折中：太小则请求数多（每条子块都要单独往返），太大则单次请求的
# tokenize 缓冲会把本地 embedding 服务挤爆（实测 300+ 子块一次性提交会让
# Ollama 的模型服务被 kill，表现为 connection reset by peer）。
EMBED_BATCH_SIZE = 32


class RAGPipeline:
    def __init__(self, vector_store: Milvus, markdown_max_tokens: int = 10000) -> None:
        """构造入库链路。

        Args:
            vector_store: Milvus 客户端
            markdown_max_tokens: 大模型整理 Markdown 时的输出预算。
                默认 10000 是**生产行为**（不变）；评测集 fixture 的生成脚本
                会传更大的值——一份 60 页条款的 Markdown 远超 1 万 token，
                截断出来的 fixture 少了大半个文档，评测集只能覆盖前半截，
                而「后半截不存在」这件事**不会报错**，只会让评测静默失真。
        """
        self._vector_store = vector_store

        # 1.初始化文档解析工具
        self._mineru = MinerU(settings.rag.mineru_token)

        self._model = build_chat_model(max_tokens=markdown_max_tokens)

        # 2.初始化文档切分工具
        self._markdown_splitter = MarkdownHeaderTextSplitter(
            headers_to_split_on=[
                ("#", "h1"),
                ("##", "h2"),
                ("###", "h3"),
                ("####", "h4"),
            ],
            strip_headers=True,
        )
        self._child_splitter = RecursiveCharacterTextSplitter(
            chunk_size=500,
            chunk_overlap=50,
            separators=["\n\n", "\n", "。", "；", ";", "，", ","],
            keep_separator="end",
        )
        logger.info("RAG Pipeline 初始化完成✅️")

    async def ingest(self, product: Product) -> None:
        """解析条款 PDF 并入库（**行为不变**，见模块 docstring）。"""
        # 1.解析并优化保险条款
        markdown = self._parse_and_optimize(product.clause_name)

        # 2.切分父块和子块 + 入库
        await self.ingest_markdown(product, markdown)

    async def ingest_markdown(self, product: Product, markdown: str) -> None:
        """把**已解析好的**条款 Markdown 切分并入库。

        这是 `ingest` 的后半段（切分 → 子块入 Milvus → 父块入 PostgreSQL），
        单独暴露出来是为了让评测能直接吃预解析的 fixture，
        不必经过 MinerU（见模块 docstring 的「fixture 是固化输入」）。

        重复调用是安全的：子块按 `product_id` 先删后加，父块同理。
        """
        # 1.切分父块和子块
        parent_chunks, child_chunks = self._chunk(markdown, product)

        # 2.子块存入Milvus
        self._save_child_chunks(product.id, child_chunks)

        # 3.父块存入PostgreSQL
        await self._save_parent_chunks(product.id, parent_chunks)

    def parse_clause(self, product: Product) -> ParsedClause:
        """解析条款 PDF 并整理成规范 Markdown（**只解析，不切分、不入库**）。

        MinerU 链路的唯一对外入口：评测集 fixture 的生成脚本
        （`evals/generate_fixtures.py`）用它把条款固化成 Markdown 提交进仓库。

        MinerU 只在「生成 fixture」这一步用一次——评测与 CI 都只读 fixture。

        **与生产 `ingest` 的区别（本方法专有的两条容错）**：

        1. 大模型整理失败 → 回退到 MinerU 的**原始 Markdown**。生产入库没有这个
           回退——整理失败就该失败，不然入库的是排版错乱的条款。
        2. 整理结果疑似被截断 → 同样回退到原始 Markdown。

        这两条存在的理由：fixture 是**评测的输入**，输入少了一半，后半截条款就
        「不存在」了——评测集只能覆盖前半截，而且**不报任何错**。
        宁可要一份排版没那么规整但**完整**的条款，也不要一份看着漂亮却缺了
        大半个文档的条款。
        """
        raw = self._parse_raw_markdown(product.clause_name)
        try:
            optimized, finish_reason = self._optimize_markdown(raw)
        except Exception as exc:  # noqa: BLE001 - 整理失败必须能降级
            logger.warning(
                f"条款 {product.clause_name} 的大模型整理失败（{type(exc).__name__}: {exc}），"
                f"回退到 MinerU 原始 Markdown"
            )
            return ParsedClause(
                markdown=raw,
                raw=raw,
                optimized=None,
                truncated=False,
                source="mineru-raw",
            )

        # finish_reason == "length" 是**最直接**的截断信号：模型自己说
        # 「我是因为输出预算到了才停的」。它必须参与判定——
        # 只靠长度比/标题数比会漏掉「内容没截断但恰好短了一点」的情况。
        if finish_reason == "length" or _looks_truncated(raw, optimized):
            logger.warning(
                f"条款 {product.clause_name} 的大模型整理结果疑似被截断"
                f"（原始 {len(raw)} 字符/{_count_headings(raw)} 个标题 → "
                f"整理后 {len(optimized)} 字符/{_count_headings(optimized)} 个标题），"
                f"回退到 MinerU 原始 Markdown"
            )
            return ParsedClause(
                markdown=raw,
                raw=raw,
                optimized=optimized,
                truncated=True,
                source="mineru-raw",
            )

        return ParsedClause(
            markdown=optimized,
            raw=raw,
            optimized=optimized,
            truncated=False,
            source="llm-optimized",
        )

    def _parse_raw_markdown(self, clause_name: str) -> str:
        """只用 MinerU 解析 PDF，不经大模型整理。"""
        file_path = Path(APP_ROOT / "data" / "raw" / "kb" / clause_name)
        result = self._mineru.extract(str(file_path))
        return result.markdown

    def _optimize_markdown(self, raw_markdown: str) -> tuple[str, str | None]:
        """用大模型把 MinerU 的原始 Markdown 整理成规范 Markdown。

        Returns:
            `(整理后的文本, finish_reason)`。finish_reason 传出去是为了让
            调用方知道**这一份是不是被输出预算截断的**——`length` 意味着模型
            停在半句话上，文本不完整。
        """
        response = self._model.invoke(
            [
                {"role": "system", "content": MARKDOWN_OPTIMIZATION_PROMPT},
                {"role": "user", "content": raw_markdown},
            ]
        )

        finish_reason = (getattr(response, "response_metadata", None) or {}).get(
            "finish_reason"
        )
        if finish_reason == "length":
            logger.warning(
                f"Markdown 被输出预算截断，内容不完整（max_tokens={self._model.max_tokens}）"
            )

        return response.content, finish_reason

    def _parse_and_optimize(self, clause_name: str) -> str:
        # 1.使用MinerU解析PDF
        file_path = Path(APP_ROOT / "data" / "raw" / "kb" / clause_name)
        result = self._mineru.extract(str(file_path))

        # 2.使用大模型优化Markdown
        response = self._model.invoke(
            [
                {"role": "system", "content": MARKDOWN_OPTIMIZATION_PROMPT},
                {"role": "user", "content": result.markdown},
            ]
        )

        # 3.截断检测。输出预算不够时模型会**静默**停在半句话上——
        #    对生产入库只是「这份条款没整理全」，对评测 fixture 却是灾难：
        #    后半截条款凭空消失，评测集只能覆盖前半截，而且不报任何错。
        finish_reason = (getattr(response, "response_metadata", None) or {}).get(
            "finish_reason"
        )
        if finish_reason == "length":
            logger.warning(
                f"条款 {clause_name} 的 Markdown 被输出预算截断，内容不完整"
                f"（max_tokens={self._model.max_tokens}）"
            )

        return response.content

    def _chunk(
        self,
        markdown: str,
        product: Product,
    ) -> tuple[list[ParentChunk], list[Document]]:
        # 1.按照Markdown标题切分父块
        sections = self._markdown_splitter.split_text(markdown)
        parent_chunks: list[ParentChunk] = []
        child_chunks: list[Document] = []

        # 2.遍历父块，继续切分子块
        for section in sections:
            section_path = list(section.metadata.values())
            parent = ParentChunk(
                id=uuid4(),
                product_id=product.id,
                clause_name=product.clause_name,
                section_path=section_path,
                content=section.page_content,
            )
            parent_chunks.append(parent)

            # 子块通过parent_id关联父块
            section.metadata = {
                "product_id": product.id,
                "parent_id": str(parent.id),
            }
            children = self._child_splitter.split_documents([section])

            # 把章节路径拼接到子块正文中，补充语义上下文
            section_header = "\n".join(section_path) + "\n"
            for child in children:
                child.page_content = section_header + child.page_content
            child_chunks.extend(children)

        return parent_chunks, child_chunks

    def _save_child_chunks(
        self,
        product_id: int,
        child_chunks: list[Document],
    ) -> None:
        # Collection存在时，先删除该产品的旧子块
        if self._vector_store.client.has_collection(
            self._vector_store.collection_name
        ):
            self._vector_store.delete(expr=f"product_id == {product_id}")
        # 再新增子块
        self._add_child_chunks_in_batches(child_chunks)

    def _add_child_chunks_in_batches(self, child_chunks: list[Document]) -> None:
        """分批写入子块。

        **为什么要分批**：`add_documents` 会把**所有**文档一次性交给 embedding
        模型。一份 60 页条款切出来 300+ 个子块时，那就是一个 6 万字符的
        单次请求——本机实测会让 Ollama 的模型服务被内存压力挤掉
        （`connection reset by peer`），入库中途失败，Milvus 里留下**半份**数据。

        分批不影响结果：bge-m3 是逐条编码的（BERT + mean pooling），
        同一段文本单独算和放在批次里算，向量完全一样。
        """
        for start in range(0, len(child_chunks), EMBED_BATCH_SIZE):
            batch = child_chunks[start : start + EMBED_BATCH_SIZE]
            self._vector_store.add_documents(batch)

    async def _save_parent_chunks(
        self,
        product_id: int,
        parent_chunks: list[ParentChunk],
    ) -> None:
        async with AsyncSessionFactory() as session:
            async with session.begin():
                repository = ParentChunkRepository(session)
                # 删除旧父块
                await repository.delete_by_product(product_id)
                # 添加新父块
                repository.add_all(parent_chunks)

    def close(self):
        """关闭mineru连接"""

        self._mineru.close()