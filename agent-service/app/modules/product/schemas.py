from decimal import Decimal
from pydantic import BaseModel, field_validator


class ProductResponse(BaseModel):
    """保险产品响应结果"""

    # 产品 ID
    id: int

    # 产品名称
    name: str

    # 主条款文件名
    clause_name: str

    # 产品分类
    category: str

    # 保险公司
    insurer: str

    # 产品图片地址
    image_url: str

    # 产品简介
    description: str

    # 最低年缴保费参考，可为空
    min_premium: Decimal | None

    # 最高年缴保费参考，可为空
    max_premium: Decimal | None

    # 适用人群，可为空
    target_group: str | None

    # 产品亮点
    highlights: list[str]

    # 产品状态
    status: str
