from pydantic import Field

from app.common.schemas import BaseSchema


class ChatRequest(BaseSchema):
    """基础对话请求

    **为什么 thread_id 用 str 而不是 UUID：**
    非法格式的会话 ID 必须按"会话不存在"处理（业务异常 404），
    而不是被参数校验拦成 422 —— 会话管理的其它三个入口
    （历史查询 / 历史删除 / 重命名）都是 404，四个入口必须一致。
    格式校验因此交给业务层：那里本来就要把 ID 归一成规范形式，
    顺手就能判"解析不了 = 查不到"，不必在校验层与业务层各写一套规则。
    """

    thread_id: str = Field(
        description=(
            "会话 ID，规范形式为小写带连字符的 UUID 字符串"
            "（如 991aec9b-91db-45bc-8a0d-91ed6243a278）；"
            "非法格式按“会话不存在”处理"
        )
    )
    message: str = Field(min_length=1)