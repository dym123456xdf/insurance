"""FastAPI 应用入口：**只做组装**。

这个文件不写任何业务逻辑，只负责把各层拼起来：

| 想改什么 | 去哪个文件 |
| --- | --- |
| 异常类（业务异常、系统异常）与依赖故障清单 | `app/core/exceptions.py`、`app/infra/exceptions.py` |
| 对客文案（用户会看到的那句话） | `app/core/messages.py` |
| 对外错误契约（错误码、响应体字段集合） | `app/common/error_contract.py` |
| 全局异常处理器（异常 → 统一响应） | `app/common/exception_handlers.py` |
| 资源生命周期（业务库 / Checkpointer / Agent 的开与关） | `app/lifecycle.py` |
| 业务接口 | `app/modules/<模块>/router.py` |
| 新增业务模块（路由汇总表） | `app/modules/routers.py` |
| 进程启动参数 | `app/cli.py` |
| 最底层能力（配置 / 日志 / 异常基类 / 模型客户端） | `app/core/` |
| 公共契约与基类（ORM Base、Schema Base、错误契约） | `app/common/` |

三个设计原则：

1. **轻依赖在顶层，重依赖在启动期。**
   `app.agents` 会建模型客户端，`app.rag` 的 Milvus 客户端是懒加载的，
   所以它们统一放到 lifespan 里导入——单纯 `import app.main`（跑单测、写脚本）
   不会误连外部服务。

2. **资源的开与关用 AsyncExitStack 配对。**
   谁后打开谁先关闭；中途初始化失败时，已经打开的资源也会按逆序自动回收，
   不会出现"池没开就去关"的脏操作，也不会让某个关闭异常掩盖真正的启动失败原因。

3. **路由注册统一收口。**
   所有 router 都在 `create_app()` 里注册，模块自身不依赖外部传入的 app 实例。
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.common.exception_handlers import register_exception_handlers
from app.core.config import settings
from app.core.logging import configure_logging
from app.lifecycle import lifespan
from app.modules.routers import ROUTERS


def create_app() -> FastAPI:
    """组装应用：中间件、异常处理、路由注册。

    抽成工厂函数的原因：测试里可以多次调用，拿到互相隔离的 app 实例，
    不会共享全局状态。
    """
    # 日志要先于任何日志输出完成配置，所以放在组装的第一步
    configure_logging(settings.logging.level)

    app = FastAPI(
        title=settings.app.name,
        # 固定关闭 Starlette 的 debug 模式：它会把完整 traceback 直接回给浏览器。
        # FastAPI 的 debug 开关只有这一个作用，所以关掉它不影响别的行为。
        # 要看堆栈请看服务端日志（common/exception_handlers.py 里的兜底 handler 会打 logger.exception）。
        debug=False,
        lifespan=lifespan,
    )

    # CORS 配置，解决前后端分离部署的跨域问题
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.app.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 全局异常处理器：业务异常 / 系统异常 / HTTP 异常 / 参数校验失败统一出口
    register_exception_handlers(app)

    # 路由注册：放在 app 创建之后，且统一在这里收口
    for router in ROUTERS:
        app.include_router(router)

    return app


app = create_app()


if __name__ == "__main__":
    from app.cli import run

    run()
