"""把条款 fixture 切分入库（Milvus 子块 + PostgreSQL 父块）。

**分工：fixture 是固化输入，MinerU 只在生成 fixture 时用一次。**

本脚本读 `data/eval/fixtures/<product_id>.md`（MinerU 解析 + 大模型整理后
**固化进仓库**的条款 Markdown），走 `RAGPipeline.ingest_markdown` 入库。

为什么不用 `RAGPipeline.ingest`：`ingest` 会调 MinerU 云端解析 PDF，
需要密钥、需要外网，而且**每次解析出的 Markdown 可能有细微差异**——
那样评测的输入就不确定了，指标不可复现，CI 也跑不了。
把解析结果固化进仓库后，同一份 fixture 在本地和 CI 里产生同样的子块、同样的向量。

**重复执行是安全的**：子块按 `product_id` 先删后加（Milvus），
父块同样先删后加（PostgreSQL），都复用 `RAGPipeline` 里已有的删除逻辑。
所以连续跑两次，子块数与父块数**不会翻倍**。

用法：

    .venv/bin/python -m evals.fixtures_to_collection            # 入库全部 fixture
    .venv/bin/python -m evals.fixtures_to_collection --product-id 1 --product-id 6
    .venv/bin/python -m evals.fixtures_to_collection --check    # 只统计不写入
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from sqlalchemy import func, select  # noqa: E402

from app.core.logging import get_logger  # noqa: E402
from app.infra.database import AsyncSessionFactory  # noqa: E402
from app.modules.product.models import Product  # noqa: E402
from app.rag.models import ParentChunk  # noqa: E402
from app.rag.eval.golden_set import load_fixture_index  # noqa: E402

logger = get_logger(__name__)

DEFAULT_FIXTURES_DIR = APP_ROOT / "data" / "eval" / "fixtures"


def _fixture_path(fixtures_dir: Path, product_id: int, entry: dict | None) -> Path:
    """取 fixture 文件路径。索引里登记了文件名就用登记的，否则按约定命名。"""
    file_name = (entry or {}).get("file") or f"{product_id}.md"
    return fixtures_dir / file_name


async def _load_products(product_ids: list[int]) -> dict[int, Product]:
    """按 id 取产品行。"""
    async with AsyncSessionFactory() as session:
        result = await session.scalars(
            select(Product).where(Product.id.in_(product_ids))
        )
        return {product.id: product for product in result.all()}


async def _count_parents(product_id: int) -> int:
    async with AsyncSessionFactory() as session:
        result = await session.scalar(
            select(func.count()).select_from(ParentChunk).where(
                ParentChunk.product_id == product_id
            )
        )
    return int(result or 0)


def _count_children(vector_store, product_id: int) -> int:
    """统计 Milvus 里该产品的子块数。"""
    if not vector_store.client.has_collection(vector_store.collection_name):
        return 0
    rows = vector_store.client.query(
        collection_name=vector_store.collection_name,
        filter=f"product_id == {product_id}",
        output_fields=["count(*)"],
    )
    total = 0
    for row in rows:
        total += int(row.get("count(*)", 0))
    return total


async def ingest_fixtures(
    product_ids: list[int] | None = None,
    fixtures_dir: Path = DEFAULT_FIXTURES_DIR,
    check_only: bool = False,
) -> int:
    """把 fixture 入库。返回处理的 fixture 数量。"""
    index = load_fixture_index(fixtures_dir)

    # 没登记索引时，退化成「目录里有哪些 <product_id>.md 就处理哪些」
    if index:
        candidates = sorted(index.keys())
    else:
        candidates = sorted(
            int(path.stem)
            for path in fixtures_dir.glob("*.md")
            if path.stem.isdigit()
        )

    if product_ids:
        wanted = set(product_ids)
        candidates = [pid for pid in candidates if pid in wanted]

    if not candidates:
        logger.warning(f"没有找到任何 fixture（目录：{fixtures_dir}）")
        return 0

    products = await _load_products(candidates)
    missing = [pid for pid in candidates if pid not in products]
    if missing:
        raise RuntimeError(
            f"fixture 对应的产品在 products 表里不存在：{missing}——"
            f"评测集引用了不存在的产品，评测结果没有意义"
        )

    # 延迟到这里才 import app.rag 的重依赖（Milvus 客户端、embedding 模型）：
    # 上面那些校验步骤不需要连外部服务，失败得快比失败得慢重要。
    from app.rag import init_rag, rag_pipeline, vector_store

    init_rag()

    processed = 0
    for product_id in candidates:
        entry = index.get(product_id)
        path = _fixture_path(fixtures_dir, product_id, entry)
        if not path.exists():
            logger.warning(f"产品 {product_id} 的 fixture 文件不存在：{path}，跳过")
            continue

        product = products[product_id]
        if check_only:
            logger.info(
                f"产品 {product_id}（{product.name}）："
                f"子块 {_count_children(vector_store, product_id)} 个，"
                f"父块 {await _count_parents(product_id)} 个"
            )
            processed += 1
            continue

        markdown = path.read_text(encoding="utf-8")
        await rag_pipeline.ingest_markdown(product, markdown)

        children = _count_children(vector_store, product_id)
        parents = await _count_parents(product_id)
        logger.info(
            f"产品 {product_id}（{product.name}）入库完成："
            f"子块 {children} 个，父块 {parents} 个"
        )
        processed += 1

    return processed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把条款 fixture 入库")
    parser.add_argument(
        "--product-id",
        type=int,
        action="append",
        dest="product_ids",
        help="只处理指定产品（可重复）；不传则处理全部 fixture",
    )
    parser.add_argument(
        "--fixtures-dir",
        type=Path,
        default=DEFAULT_FIXTURES_DIR,
        help=f"fixture 目录（默认 {DEFAULT_FIXTURES_DIR}）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="只统计各产品的子块/父块数，不写入",
    )
    args = parser.parse_args(argv)

    processed = asyncio.run(
        ingest_fixtures(
            product_ids=args.product_ids,
            fixtures_dir=args.fixtures_dir,
            check_only=args.check,
        )
    )
    print(f"处理了 {processed} 个产品的 fixture")
    return 0


if __name__ == "__main__":
    sys.exit(main())
