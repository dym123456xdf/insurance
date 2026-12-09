"""评测工具脚本包。

**这里放「跑一次」的工具，不进 `app` 包**：

- `fixtures_to_collection.py`：把条款 fixture 切分入库（跳过 MinerU 解析）
- `generate_golden_candidates.py`：用大模型生成候选问题（人工校验前）
- `generate_fixtures.py`：用 MinerU 解析条款 PDF 生成 fixture（**一次性**）
- `run_retrieval_eval.py`：跑评测、出报告、用退出码表达达标与否

指标计算本身不在这里，而在 `app/rag/eval/`——因为指标是**纯函数**，
必须能被仓库既有的「不连外部服务」的测试方式直接 import 并单测。
"""
