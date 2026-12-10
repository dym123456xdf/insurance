"""基础设施异常分类：判定一次失败是不是"依赖挂了"。

**为什么放在 infra 层而不是 core 层：**
"哪些异常代表依赖故障"是基础设施知识——它取决于底下用了哪些库（SQLAlchemy / psycopg /
pymilvus / httpx / asyncio / socket）。core 层不该反向依赖这些具体库，
放到 core 会破坏分层。

**清单里刻意不含 `Exception` 本身：**
- 依赖故障 → SystemException（503）：不是用户的错，稍后重试就行；
- 代码 bug（TypeError / AttributeError 之类）→ 500 兜底：得暴露出来排查。

两种失败的处置方式完全不同，边界必须清晰。否则真正的代码 bug 会被伪装成
"服务暂时不可用"，线上就再也找不到了。

**清单里刻意不含 `RerankUnavailableException`：**
它是 RAG 层的**有意降级信号**，不是故障。`rag-retrieval` 规格要求
"重排服务不可用时降级为 RRF 序返回"，重排客户端自己先把 httpx 异常转成了
`RerankUnavailableException`（见 `app/rag/exceptions.py`），外层根本看不到 httpx 异常——
所以下面把 `httpx.HTTPError` 纳进来**不会**破坏降级行为。
"""

import httpx
import psycopg
from pymilvus.exceptions import MilvusException
from sqlalchemy.exc import SQLAlchemyError

# 基础设施类失败：不是用户的错，是我依赖的组件坏了
INFRASTRUCTURE_EXCEPTIONS: tuple[type[BaseException], ...] = (
    # 数据库（业务库）：连不上、查询报错、提交失败、连接池耗尽
    #（连接池等待超时的 sqlalchemy.exc.TimeoutError 已经是它的子类）
    SQLAlchemyError,
    # 数据库（checkpointer 用的 psycopg 连接池）：连接失败、连接池等待超时
    #（psycopg_pool.PoolTimeout 继承自 psycopg.OperationalError，也是 psycopg.Error 的子类）
    psycopg.Error,
    # 向量库（Milvus）：连接失败、集合不存在、写入或检索报错
    MilvusException,
    # 第三方 HTTP 服务（重排服务等）：连接失败、连接超时、HTTP 状态码异常
    #（httpx.TimeoutException 是 httpx.HTTPError 的子类，一并覆盖）
    httpx.HTTPError,
    # 内置超时：Python 3.11+ 起 asyncio.TimeoutError 就是它
    #（涵盖连接池等待超时、请求下游服务超时）
    TimeoutError,
    # socket 层连接失败（ConnectionError 是 OSError 的子类，单列是为了表意更清楚）
    ConnectionError,
    # socket 层 I/O 失败（TimeoutError / ConnectionError 都是它的子类）
    OSError,
)
