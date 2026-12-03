from pathlib import Path
from urllib.parse import quote

from pydantic import Field, computed_field
from pydantic.networks import PostgresDsn
from pydantic_settings import BaseSettings, SettingsConfigDict

# 以当前文件为基准，找向上2级的父目录，也就是项目的根目录
APP_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = APP_ROOT / ".env"


class EnvSettings(BaseSettings):
    """公共settings，配置.env文件位置"""

    model_config = SettingsConfigDict(
        env_file=(ENV_FILE,),
        env_file_encoding="utf-8",
        extra="ignore",  # settings中未定义的字段被忽略
        populate_by_name=True,  # 允许用字段名（name=xxx）初始化，alias 只用于读环境变量
        case_sensitive=False,  # 环境变量名不区分大小写
    )


class AppSettings(EnvSettings):
    """应用相关设置"""

    name: str = Field(alias="APP_NAME", default="insurance-agent")
    host: str = Field(alias="APP_HOST", default="127.0.0.1")
    port: int = Field(alias="APP_PORT", default=8001)
    debug: bool = Field(alias="APP_DEBUG", default=True, description="是否开启FastAPI的DEBUG模式")


class DatabaseSettings(EnvSettings):
    """数据库相关设置"""

    host: str = Field(alias="DB_HOST", default="localhost")
    port: int = Field(alias="DB_PORT", default=5432)
    name: str = Field(alias="DB_NAME", default="insurance")
    user: str = Field(alias="DB_USER", default="insurance")
    password: str = Field(alias="DB_PASSWORD", default="insurance123")

    @computed_field
    @property
    def url(self) -> str:
        """SQLAlchemy asyncpg 连接串。

        注意两点：
        1. 必须带库名（path），否则 DB_USER 与 DB_NAME 不同时会连到错误的库；
        2. 用户名/密码必须做 percent-encoding，否则密码里出现 @ : / & 等字符时
           URL 会被解析错（PostgresDsn.build 对 ':' '/' 直接抛 ValidationError）。
        """
        raw = (
            f"postgresql+asyncpg://"
            f"{quote(self.user, safe='')}:{quote(self.password, safe='')}"
            f"@{self.host}:{self.port}/{quote(self.name, safe='')}"
        )
        # 用 pydantic 做一次校验，保证拼出来的串一定是合法 DSN
        return PostgresDsn(raw).encoded_string()


class LLMSettings(EnvSettings):
    """模型相关配置"""

    api_key: str = Field(alias="DEEPSEEK_API_KEY", default="")
    chat_model: str = Field(alias="CHAT_MODEL", default="deepseek-chat")


class LoggingSettings(EnvSettings):
    """日志相关设置"""

    level: str = Field(alias="LOGGING_LEVEL", default="INFO")  # 可选值：DEBUG、INFO、WARNING、ERROR、CRITICAL


class Settings(EnvSettings):
    """应用总配置，按分组聚合"""

    app: AppSettings = Field(default_factory=AppSettings)
    db: DatabaseSettings = Field(default_factory=DatabaseSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)


# 项目启动直接初始化
settings = Settings()
