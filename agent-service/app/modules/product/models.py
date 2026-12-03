from decimal import Decimal

from sqlalchemy import ARRAY, BigInteger, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, CreateAtMixin, UpdateAtMixin


class Product(Base, CreateAtMixin, UpdateAtMixin):
    """保险产品"""

    __tablename__ = "products"

    # 产品 ID
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)

    # 产品名称
    name: Mapped[str] = mapped_column(String(200))

    # 主条款文件名
    clause_name: Mapped[str] = mapped_column(String(300))

    # 产品分类
    category: Mapped[str] = mapped_column(String(50))

    # 保险公司
    insurer: Mapped[str] = mapped_column(String(120))

    # 产品图片地址
    image_url: Mapped[str | None] = mapped_column(Text)

    # 产品简介
    description: Mapped[str | None] = mapped_column(Text)

    # 最低年缴保费参考，可为空
    min_premium: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    # 最高年缴保费参考，可为空
    max_premium: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    # 适用人群，可为空
    target_group: Mapped[str | None] = mapped_column(String(300))

    # 产品亮点
    highlights: Mapped[list[str] | None] = mapped_column(ARRAY(Text))

    # 产品状态，默认 active
    # 取值示例：active（在售）/ inactive（下架）/ draft（草稿）
    status: Mapped[str] = mapped_column(
        String(30),
        # default：Python 侧默认值，SQLAlchemy 在 INSERT 时未显式赋值才使用
        default="active",
        # server_default：数据库侧默认值，即使绕过 ORM 直接写库（如数据迁移）也能兜底
        server_default="active",
    )
