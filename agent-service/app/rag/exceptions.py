"""RAG 层的自定义异常。

**为什么单独一个 exceptions.py：**
RAG 层会抛出的自定义异常集中在这里，`app/rag/` 下的功能模块（检索、重排、
查询改写）不再各自夹带异常类定义 —— "这一层会抛哪些异常"只需读这一个文件。

**依赖约束（重要）**：`app/rag/__init__.py` 是 PEP 562 懒加载装配层，
在**首次访问** `vector_store` / `embeddings` / `rag_pipeline` / `retriever` 时
才会创建 Milvus 客户端并做 embedding 指纹校验。因此本模块
MUST NOT import `app.rag` 的任何其它名字，MUST 只依赖标准库 ——
否则"导入异常类"就变成了"连 Milvus"，仓库「测试不连外部服务」的约定当场破掉。
"""


class RerankUnavailableException(Exception):
    """重排服务不可用。

    触发条件：连接失败 / 超时 / 非 2xx / 响应体无法解析。
    异常信息里带具体原因，方便日志归因。

    **为什么不是故障而是降级信号**：重排是"锦上添花"，不是"生死攸攸"。
    `llama-server` 可能没启动、可能正在加载模型、可能端口被占，
    这类失败 MUST 降级为 RRF 序返回，MUST NOT 让整个检索链路失败。
    """

