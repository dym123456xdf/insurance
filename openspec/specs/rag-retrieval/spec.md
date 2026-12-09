# rag-retrieval Specification

## Purpose
定义 RAG 检索层的能力契约：多路召回（稠密语义路 + 稀疏关键词路）、基于排名的 RRF 融合、基于本地 cross-encoder（`bge-reranker-v2-m3`）的重排、重排不可用时的降级行为，以及重排结果到父块的有序展开。该能力保证「保险条款检索端到端可用、且不依赖任何会失效的云端 key」，同时保证精排服务不可用时检索链路不整体失败。

## Requirements

### Requirement: 检索 MUST 执行多路召回

系统 SHALL 从至少两路独立召回候选，MUST NOT 只依赖单一召回方式。两路 MUST 为：

- **稠密语义路**：以查询的向量表示检索，捕获语义相近但用词不同的条款；
- **稀疏关键词路**：以查询的原始文本走全文检索（BM25），捕获含专有名词、条款编号、术语的条款。

每一路 SHALL 在检索时按 `product_id` 过滤，MUST NOT 先召回再过滤（否则有效候选会被其它产品占满召回额度）。两路的候选排名 SHALL 分别保留，SHALL NOT 在召回阶段就互相加权。

#### Scenario: 稠密路召回语义相近的条款
- **WHEN** 用户查询与条款用词完全不同但语义相同（例如问「多久之后能理赔」而条款写「自事故发生之日起满 90 天」）
- **THEN** 稠密路召回该条款

#### Scenario: 稀疏路召回含专名的条款
- **WHEN** 用户查询包含条款中的专有名词或编号（例如「犹豫期」或某个条款编号）
- **THEN** 稀疏路召回包含该词条的条款

#### Scenario: 召回受产品范围约束
- **WHEN** 检索某个 `product_id` 的条款
- **THEN** 两路召回的候选 MUST 全部属于该产品，MUST NOT 出现其它产品的子块

#### Scenario: 单路召回失败
- **WHEN** 某一路召回抛出异常
- **THEN** 系统记录错误并使用其余路的候选继续检索，MUST NOT 因单路失败而让整个检索失败

### Requirement: 多路候选 MUST 用 RRF 排名融合

系统 SHALL 使用 Reciprocal Rank Fusion 合并多路候选：`score(d) = Σ 1 / (k + rank_i(d))`，其中 `rank_i(d)` 是文档 `d` 在第 `i` 路中的名次（从 1 开始），`k` 为可配置的平滑常数，默认值 SHALL 为 `60`。融合 MUST 只使用名次，MUST NOT 直接相加各路原始分数（BM25 分数无上界、余弦分数在 [-1,1]，量纲不一致且会随语料漂移）。

命中多路的文档 SHALL 获得多路贡献之和，其分数 SHALL 在**与其名次可比时**高于同等名次的单路文档。系统 MUST NOT 把「命中多路」当作在任意名次下都优于「只命中一路」的保证 —— `RRF_K` 被配置为小值时，单路的第 1 名分数 `1/(k+1)` 可高于双路的末位分数 `2/(k+rank)`。

#### Scenario: 两路都命中的文档排在单路命中文档之前
- **WHEN** 文档 A 在稠密路与稀疏路均命中，文档 B 只在稠密路命中，且两者在稠密路的名次相同
- **THEN** 融合后 A 的分数高于 B，A 排在 B 之前

#### Scenario: 融合不依赖原始分数
- **WHEN** 两路候选的原始分数量纲完全不同（BM25 分数为 12.7、余弦相似度为 0.83）
- **THEN** 融合结果 MUST 仅由名次决定，MUST NOT 受原始分数数值大小影响

#### Scenario: k 值可配置
- **WHEN** 配置 `RRF_K` 为 1 或 100
- **THEN** 融合使用该值计算分数，默认值为 60

#### Scenario: 候选去重
- **WHEN** 同一文档出现在多路候选中
- **THEN** 融合结果中该文档 MUST 只出现一次，且其分数为各路贡献之和

#### Scenario: 多路优势不是无条件保证
- **WHEN** `RRF_K` 配置为 1，文档 A 只在稀疏路命中且排名第 1、文档 B 在两路都命中但都排在末位
- **THEN** A 的融合分数高于 B，系统 MUST NOT 因 B 命中多路而强行把它排在 A 之前

#### Scenario: 融合结果受候选上限约束
- **WHEN** 两路候选合并去重后的数量超过配置的候选上限
- **THEN** 融合结果 MUST 截断到该上限，且 MUST 按融合分数降序保留靠前的候选

### Requirement: 融合结果 MUST 经本地 cross-encoder 重排

系统 SHALL 使用 cross-encoder 模型对融合后的候选重排。模型 SHALL 为 `bge-reranker-v2-m3`（或兼容的 cross-encoder 模型），SHALL 通过本地 HTTP 服务调用，MUST NOT 调用云端 rerank API（保险条款内容与用户查询 MUST NOT 离开本机）。重排的最终排序 MUST 由 cross-encoder 的相关性分数决定。送入重排的候选数 SHALL 受配置上限约束（默认 30）。

#### Scenario: 重排改变最终排序
- **WHEN** 融合序把文档 A 排在文档 B 之前，但 cross-encoder 判定 B 与查询更相关
- **THEN** 最终返回顺序中 B 在 A 之前

#### Scenario: 默认使用 bge-reranker-v2-m3
- **WHEN** 未显式配置重排模型
- **THEN** 系统使用 `bge-reranker-v2-m3` 作为重排模型，且重排请求发往本机地址

#### Scenario: 候选数上限生效
- **WHEN** 融合后的候选数为 100，且 `RERANK_TOP_N` 为 30
- **THEN** 只有前 30 个候选被送入 cross-encoder 重排

#### Scenario: 重排服务不可达
- **WHEN** 本机重排服务未启动或端口不通
- **THEN** 系统记录 WARN 并降级为直接使用 RRF 排序结果返回，MUST NOT 使整个检索失败，MUST NOT 返回空结果

#### Scenario: 重排请求超时
- **WHEN** 重排请求超过配置的超时时间
- **THEN** 系统按超时处理并降级为 RRF 排序，MUST NOT 无限等待

#### Scenario: 重排服务返回异常响应
- **WHEN** 重排服务返回非 2xx 或无法解析的响应体
- **THEN** 系统降级为 RRF 排序并记录原因，MUST NOT 抛出未处理异常打断检索调用

### Requirement: 重排 MUST 可配置关闭，关闭时召回与融合链路保持完整

系统 SHALL 提供配置项关闭 cross-encoder 重排。关闭时系统 SHALL 仍然执行多路召回与 RRF 融合，MUST NOT 向重排服务发起任何请求，最终排序 SHALL 为 RRF 融合序。关闭重排 MUST NOT 被视为异常，MUST NOT 产生降级告警。关闭重排是系统的一等公民运行模式，MUST NOT 需要修改代码即可切换。

#### Scenario: 关闭重排的运行模式
- **WHEN** 配置关闭重排
- **THEN** 检索链路完整执行双路召回与 RRF 融合，返回结果按 RRF 序排列，MUST NOT 发出任何重排请求，MUST NOT 记录降级告警

#### Scenario: 关闭重排不影响检索可用性
- **WHEN** 重排被关闭且重排服务未启动
- **THEN** 检索链路正常完成并返回非空结果，MUST NOT 因服务不可达而失败或降级

### Requirement: 检索 MUST NOT 依赖失效的云端重排

系统 MUST NOT 使用需要 API key 的云厂商内置重排（如 Milvus 的 DashScope `gte-rerank-v2` rerank function）。系统 MUST NOT 在检索链路上因云端 key 失效而失败。系统的向量库与重排能力 SHALL 均可完全在本机运行。

#### Scenario: 移除云端重排配置后检索仍可用
- **WHEN** 向量库配置中不存在任何云端 rerank 凭据
- **THEN** 检索链路正常完成，稠密与稀疏两路召回正常工作

#### Scenario: 重排调用只发往本机
- **WHEN** 系统发起重排请求
- **THEN** 请求目标为配置的本机地址，MUST NOT 将条款文本或用户查询发送到外部服务

### Requirement: 重排结果 MUST 展开为父块并保序去重

系统 SHALL 把重排后的子块候选映射到父块：MUST 按子块顺序取出 `parent_id`、MUST 去掉重复的父块（同一父块只保留首次出现的位置）、SHALL 从数据库查询父块内容，并 SHALL 按去重后的父块顺序返回。返回的父块数量 MUST NOT 超过请求的 `k`。

#### Scenario: 同一父块只出现一次
- **WHEN** 前 5 个子块中有 3 个属于同一父块
- **THEN** 返回结果中该父块只出现一次，且位置由其最佳子块的排名决定

#### Scenario: 返回数量受 k 约束
- **WHEN** 请求 `k=3` 且召回到 5 个不同父块
- **THEN** 返回最多 3 个父块

#### Scenario: 父块内容缺失不阻断
- **WHEN** 某个 `parent_id` 在数据库中查不到对应父块
- **THEN** 该条被跳过，其余父块正常返回，MUST NOT 抛出未处理异常

### Requirement: 检索链路 MUST 可观测

系统 SHALL 记录检索链路的诊断信息：每一路的召回条数、融合后的候选数、送入重排的候选数、重排耗时、是否发生降级及降级原因、最终返回的父块数。日志 MUST NOT 包含条款正文或用户查询的完整内容以外的敏感数据。

#### Scenario: 正常检索的日志
- **WHEN** 一次检索完成且重排成功
- **THEN** 日志中可查到各路召回数、融合候选数、重排耗时与最终返回数

#### Scenario: 降级时的日志
- **WHEN** 重排服务不可达导致降级
- **THEN** 日志中明确记录「重排降级」及原因（如连接失败 / 超时），可据此统计降级率
