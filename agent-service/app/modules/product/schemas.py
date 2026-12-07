from decimal import Decimal
from app.common.schemas import BaseSchema


class ProductResponse(BaseSchema):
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


class ProductCandidate(BaseSchema):
    """候选保险产品响应结果（供 Agent 的工具返回给模型使用）

    与 ProductResponse 的区别：
    1.只保留"给用户看的产品信息"，不含 clause_name / image_url / status / 时间戳等内部字段；
    2.所有可空字段都显式允许 None——ProductResponse 把 image_url / description / highlights
      声明为必填非空，与 ORM 的可空定义不一致，这里不复用它。
    """

    # 产品 ID
    id: int

    # 产品名称
    name: str

    # 产品分类
    category: str

    # 保险公司
    insurer: str

    # 产品简介，可为空
    description: str | None

    # 最低年缴保费参考，可为空
    min_premium: Decimal | None

    # 最高年缴保费参考，可为空
    max_premium: Decimal | None

    # 适用人群，可为空
    target_group: str | None

    # 产品亮点，可为空
    highlights: list[str] | None
