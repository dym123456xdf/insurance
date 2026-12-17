"""应用生命周期：启动时准备资源，关闭时按创建顺序的逆序释放。

**为什么放在 app 根目录（而不是 core 或 common）：**
它要编排 `infra`（业务库、Checkpointer）、`rag`（Milvus 客户端）、
`agents`（Agent 单例）这三种不同来源的资源——位置在业务层之上，属于**应用装配层**。
放 `core` 会让最底层反向依赖基础设施；放 `common` 会让公共层依赖业务资源。

**重依赖延迟到启动期：**
`app.rag` 的 Milvus 客户端是懒加载的，`app.agents` 会建模型客户端，
所以它们统一放到 lifespan 里导入——单纯 `import app.main`（跑单测、写脚本）
不会误连外部服务。因此本模块**顶层不允许 import 任何 app.* 包**。
"""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期：启动时准备资源，关闭时按创建顺序的逆序释放。

    资源创建顺序：Langfuse(追踪客户端) → RAG(Milvus 客户端，懒加载，这里显式触发)
    → 业务库 → Checkpointer → Agent；
    释放顺序由 AsyncExitStack 保证为其逆序：Agent → Checkpointer → 业务库 → RAG → Langfuse。
    """
    logger.info("应用启动中", app_name=settings.app.name)

    # 重依赖延迟到启动期导入：app.rag 在 import 时就会创建 Milvus 客户端
    from app.agents.orchestrator import init_insurance_agent
    from app.infra.checkpointer import close_checkpointer, init_checkpointer
    from app.infra.database import check_database, close_database
    from app.infra.langfuse import init_langfuse, shutdown_langfuse
    from app.rag import close_rag, init_rag

    async with AsyncExitStack() as stack:
        # Langfuse 追踪客户端：构造失败只记 warning，**MUST NOT 阻塞应用启动**。
        # 追踪是旁路——密钥写错、服务没起，都只是「少一层链路」，不是「服务不可用」。
        # 关闭时 flush + shutdown：注册在最前面 → 退出时最后执行（逆序释放）。
        stack.callback(shutdown_langfuse)
        try:
            init_langfuse()
        except Exception:
            logger.warning("Langfuse 初始化异常，追踪未启用", exc_info=True)

        # Milvus 客户端是懒加载的（见 app/rag/__init__.py），这里显式触发一次，
        # 让 embedding 指纹校验在**启动时**发生，而不是推迟到第一次用户提问
        stack.callback(close_rag)
        init_rag()

        try:
            # 1.业务库：探活，确认连得上再对外服务
            await check_database()
            stack.push_async_callback(close_database)

            # 2.Checkpointer：LangGraph 会话记忆的快照存储（独立连接池）
            checkpointer = await init_checkpointer()
            stack.push_async_callback(close_checkpointer)

            # 3.Agent：全局单例，挂到 app.state 上供所有请求共享
            app.state.agent = await init_insurance_agent(checkpointer)
            app.state.checkpointer = checkpointer
        except Exception:
            # 启动失败：已打开的资源由 AsyncExitStack 逆序回收，这里只负责把原因说清楚
            logger.exception("应用启动失败")
            raise

        logger.info("应用启动完成", agent_ready=True)

        try:
            yield

        finally:
            # 收到关闭信号后先打日志，随后栈退出时按逆序释放资源
            logger.info("应用关闭中")
