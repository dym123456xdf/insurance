"""Schema 基类统一的回归测试。

背景：项目统一使用 `app.common.schemas.BaseSchema` 作为业务 Schema 基类
（见该类的 docstring）。本文件锁死三件事：

1. `app/modules/` 与 `app/agents/` 下的 Schema 都继承 `BaseSchema`，没有漏网的；
2. 改基类**没有改变任何对外契约**——请求体 JSON Schema 与下发给模型的
   function calling 定义，必须与改前基线 `fixtures/schema_baseline.json` 逐字段相等；
3. 已经合规的模块（product / chat_thread）没有被误伤。

第 2 条是本文件的核心：本次改动是纯重构，"行为不变"是一个可断言的事实，
而不是口头承诺。基线快照由「改动前」的一次性脚本生成并随代码提交。
"""

import ast
import json
from pathlib import Path

from langchain_core.utils.function_calling import convert_to_openai_function

from app.agents.schemas import RouteResult
from app.common.schemas import BaseSchema
from app.modules.chat.schema import ChatRequest
from app.modules.chat_thread.schemas import (
    ChatHistoryResponse,
    ChatMessageResponse,
    ChatThreadCreate,
    ChatThreadResponse,
)
from app.modules.product.schemas import ProductResponse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = PROJECT_ROOT / "app"
BASELINE_FILE = Path(__file__).resolve().parent / "fixtures" / "schema_baseline.json"


def _normalize(payload: object) -> str:
    """把任意可 JSON 序列化的结构归一化成排序后的字符串，便于逐字段比对。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


class TestBaseClassOwnership:
    """基类归属：Schema 必须继承 BaseSchema，而不是 pydantic.BaseModel。"""

    def test_chat_request_inherits_base_schema(self):
        assert ChatRequest.__bases__ == (BaseSchema,)

    def test_route_result_inherits_base_schema(self):
        assert RouteResult.__bases__ == (BaseSchema,)

    def test_no_class_directly_inherits_pydantic_base_model(self):
        """app/modules 与 app/agents 下不允许有类直接继承 BaseModel。

        用 AST 扫源码，而不是 grep——grep 会被注释和字符串里的 'BaseModel' 干扰。
        """
        offenders: list[str] = []
        for package in ("modules", "agents"):
            for path in sorted((APP_ROOT / package).rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.ClassDef):
                        continue
                    for base in node.bases:
                        name = base.id if isinstance(base, ast.Name) else None
                        if name is None and isinstance(base, ast.Attribute):
                            name = base.attr
                        if name == "BaseModel":
                            offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} {node.name}")
        assert offenders == [], "以下类仍直接继承 pydantic.BaseModel：" + "; ".join(offenders)


class TestContractUnchanged:
    """契约未变：基类切换不得改变对外契约与下发给模型的 schema。"""

    def test_baseline_file_exists(self):
        assert BASELINE_FILE.exists(), f"缺少基线快照：{BASELINE_FILE}"

    def test_chat_request_json_schema_matches_baseline(self):
        """ChatRequest 的 JSON Schema 与改前逐字段相等。"""
        baseline = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
        assert _normalize(ChatRequest.model_json_schema()) == _normalize(
            baseline["chat_request_json_schema"]
        )

    def test_route_result_function_calling_matches_baseline(self):
        """RouteResult 下发给模型的 function calling 定义与改前逐字段相等。

        这是本次改动的核心风险点：BaseSchema 多带一个 from_attributes=True，
        必须确认它不会改变 function_calling 的入参定义。
        """
        baseline = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
        assert _normalize(convert_to_openai_function(RouteResult)) == _normalize(
            baseline["route_result_openai_function"]
        )

    def test_route_result_tool_definition_matches_baseline(self):
        """tool 定义与 function 定义同源，一并锁死。"""
        baseline = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
        expected = baseline["route_result_openai_function"]
        actual = convert_to_openai_function(RouteResult)
        assert _normalize(actual["parameters"]) == _normalize(expected["parameters"])
        assert actual["name"] == expected["name"] == "RouteResult"


class TestExistingModulesUnaffected:
    """既有合规模块不能被误伤。"""

    def test_product_response_inherits_base_schema(self):
        assert ProductResponse.__bases__ == (BaseSchema,)

    def test_chat_thread_schemas_inherit_base_schema(self):
        for schema in (
            ChatThreadCreate,
            ChatThreadResponse,
            ChatMessageResponse,
            ChatHistoryResponse,
        ):
            assert schema.__bases__ == (BaseSchema,), f"{schema.__name__} 的基类被改动了"
