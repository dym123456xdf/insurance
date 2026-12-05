"""本地启动入口：起一个 uvicorn 服务。

与 `app.main`（组装根）分开：`main.py` 只负责"把应用组装好"，
"用什么参数把服务跑起来"是进程级的事，单独放在这里。

用法：
    python -m app.cli          # 等价于 python -m app.main
    uvicorn app.main:app       # 生产/容器里的标准用法（走 app.main:app）
"""

import sys

import uvicorn

from app.core.config import settings


def run() -> None:
    """本地启动入口：uvicorn 跑 app.main:app。"""
    uvicorn.run(
        "app.main:app",
        host=settings.app.host,
        port=settings.app.port,
        reload=False,
        # Windows 下 asyncio 默认的 ProactorEventLoop 与 psycopg 不兼容，改用 Selector
        loop="asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto",
    )


if __name__ == "__main__":
    run()
