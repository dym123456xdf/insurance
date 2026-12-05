"""
公共 Schema 定义（跨模块复用的基础数据结构）

Schema = 数据结构契约，对应 Java 的 DTO/VO。
Pydantic 自带三件套：自动校验（脏数据直接 422 返回）、自动类型转换、自动生成接口文档。
"""

from typing import TypeVar, Generic

from pydantic import BaseModel, ConfigDict


class BaseSchema(BaseModel):
    """业务 Schema 基类，统一存放公共配置。

    项目约定：所有业务 Schema（app/modules/ 与 app/agents/ 下的 Pydantic 模型）
    MUST 继承本类，MUST NOT 直接继承 pydantic.BaseModel。
    这样公共配置只需在本类维护一处，新增 Schema 不会漏继承。
    """

    # from_attributes=True：允许直接用 ORM 对象（如 SQLAlchemy 的 Product）构造 Schema，
    # 类似 Java 的 BeanUtils.copyProperties；FastAPI 生成响应时会自动开启
    model_config = ConfigDict(from_attributes=True)


# 泛型类型占位符，类似 Java 的 <T>
# bound=BaseSchema：约束只能传入 BaseSchema 的子类，传入其它类型时类型检查器直接报错
T = TypeVar("T", bound=BaseSchema)


class PageResult(BaseModel, Generic[T]):
    """通用分页结果（泛型包装器），对应 Java 的 PageResult<T>。

    用法：PageResult[ProductResponse](items=[...], page=1, page_size=20, total=137)

    用泛型而非 list[Any]：这样 FastAPI 生成的 OpenAPI 文档中 items 会展开为完整字段，
    前端能拿到类型提示，而 list[Any] 只是一个黑盒数组。

    注意：PageResult 目前有意未继承 BaseSchema——它是分页包装器而非业务 Schema，
    继承后 from_attributes 等配置会外溢到所有分页响应上，需单独评估后另起变更。
    """

    # 当前页数据，元素类型由泛型 T 决定
    items: list[T]

    # 当前页码，从 1 开始
    page: int

    # 每页条数
    page_size: int

    # 满足条件的总记录数（总页数 = ceil(total / page_size)）
    total: int
