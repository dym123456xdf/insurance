"""数据库基础设施：引擎、会话工厂、健康检查与资源释放。"""

from collections.abc import AsyncGenerator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.core.exceptions import SystemException
from app.core.logging import get_logger

logger = get_logger(__name__)

# 1. 数据库连接地址：缺失时直接失败，避免启动后才报错
if not settings.db or not settings.db.url:
    raise RuntimeError("db.url未配置，初始化数据库失败！")
DATABASE_URL = settings.db.url

# 2. 创建异步数据库引擎（连接池在此生效）
engine: AsyncEngine = create_async_engine(
    DATABASE_URL,
    echo=settings.db.echo,                  # 是否打印SQL语句
    pool_size=settings.db.pool_size,        # 连接池中长期保留的连接数
    max_overflow=settings.db.max_overflow,  # 连接池满后，允许临时创建的额外连接数
    pool_recycle=settings.db.pool_recycle,  # 连接存活超过该时间后，在下次取出时重新创建
    pool_pre_ping=True,                     # 取出连接时先探活，避免拿到已断开的连接
)

# 3. 创建异步 Session 工厂对象
AsyncSessionFactory = async_sessionmaker(
    bind=engine,
    autoflush=False,        # 执行查询前不自动 flush
    expire_on_commit=False, # commit 后保留 ORM 对象中的属性值
)

# 4. 获取session的工具
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """ 为每个 FastAPI 请求创建独立的 AsyncSession，适用于依赖注入。

    这里顺带做一层"数据库异常 → 系统异常"的收敛：
    FastAPI 的依赖注入在 yield 之后，路由函数里抛出的异常会被抛回这个生成器，
    所以在 yield 外包一层 try/except，就能把本次请求里所有数据库层面的失败
    （查询报错、提交失败、连接池耗尽、DB 宕机……）统一收敛成 SystemException。
    对前端来说它们是同一件事：服务暂时不可用，不是用户的错。

    只捕获 SQLAlchemyError——它代表"数据库出错了"。
    业务异常(BusinessException)、系统异常(SystemException) 本身就不是数据库错误；
    代码 bug(TypeError 之类)也不该被翻译成"服务暂时不可用"，
    它们各自有各自的处理路径，交给上层的兜底 handler。
    """
    async with AsyncSessionFactory() as session:
        try:
            yield session  # 请求结束自动关闭 session 并归还连接
        except SQLAlchemyError as e:
            logger.exception("数据库操作失败")
            raise SystemException(cause=e) from e

# 5. 释放数据库连接池
async def close_database() -> None:
    """ 关闭数据库引擎并释放连接池中的连接。应在应用关闭时调用。"""
    await engine.dispose()
    logger.info("数据库连接池已关闭~")

# 6. 数据库健康检查
async def check_database() -> None:
    """ 执行 SELECT 1 探活，确认数据库可正常连接。"""
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
    logger.info("数据库连接池初始化成功~✅️")
