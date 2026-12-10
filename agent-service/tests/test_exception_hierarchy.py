"""异常体系的单元测试：三类异常的语义边界与默认值。

不连数据库、不连模型、不连 Milvus——这里只验证异常类本身的契约。

运行方式：
    pytest 可用： .venv/bin/python -m pytest tests/test_exception_hierarchy.py -v
    pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_exception_hierarchy.py
"""

from app.core import messages
from app.core.exceptions import BusinessException, SystemException
from app.modules.chat_thread.exceptions import ChatThreadNotFoundException
from app.modules.insurance_plan.exceptions import InsurancePlanNotFoundException


class TestBusinessExceptionDefaults:
    """业务异常的默认值必须与"责任在用户"的语义一致。"""

    def test_default_status_code_is_4xx(self):
        """默认状态码是 4xx —— 业务异常是用户的错，不是服务端故障。"""
        assert BusinessException().status_code == 400

    def test_default_status_code_is_not_5xx(self):
        """默认状态码绝不能是 5xx。"""
        assert BusinessException().status_code < 500

    def test_default_message_is_not_server_side_wording(self):
        """默认文案不得把用户的错说成服务器的错。"""
        default = BusinessException().message
        assert default != "服务器内部错误"
        assert "服务器内部错误" not in default
        assert default == messages.BUSINESS_FALLBACK_MESSAGE

    def test_default_message_is_readable_chinese(self):
        assert BusinessException().message.isascii() is False

    def test_default_code_is_generic_business_code(self):
        assert BusinessException().code == "BUSINESS_EXCEPTION"

    def test_message_can_still_be_overridden(self):
        """位置参数用法保持不变。"""
        assert BusinessException("产品已下架").message == "产品已下架"

    def test_str_carries_the_message(self):
        """str(exc) 仍然是有意义的那句话（父类拿到了 message）。"""
        assert str(BusinessException("产品已下架")) == "产品已下架"


class TestBusinessExceptionCode:
    """code 关键字参数：实例级覆盖，子类覆盖依然生效。"""

    def test_code_defaults_to_class_attribute(self):
        assert BusinessException("x").code == "BUSINESS_EXCEPTION"

    def test_code_can_be_overridden_per_instance(self):
        assert BusinessException("x", code="PLAN_NOT_FOUND").code == "PLAN_NOT_FOUND"

    def test_code_override_does_not_leak_to_other_instances(self):
        """实例级覆盖不得污染类属性。"""
        BusinessException("x", code="PLAN_NOT_FOUND")
        assert BusinessException("y").code == "BUSINESS_EXCEPTION"

    def test_subclass_code_still_wins_when_code_not_passed(self):
        """子类覆盖了类属性：不传 code 时沿用子类的值。"""
        assert InsurancePlanNotFoundException().code == "PLAN_NOT_FOUND"

    def test_subclass_code_can_still_be_overridden_per_instance(self):
        assert (
            InsurancePlanNotFoundException(code="OTHER").code == "OTHER"
        )

    def test_subclass_message_still_wins_when_message_not_passed(self):
        assert (
            InsurancePlanNotFoundException().message
            == "保险方案不存在 或 不属于当前用户"
        )


class TestSystemException:
    """系统异常：对外文案固定，取自对客文案的唯一事实来源。"""

    def test_status_code_is_503(self):
        assert SystemException().status_code == 503

    def test_code_is_system_error(self):
        assert SystemException().code == "SYSTEM_ERROR"

    def test_message_comes_from_messages_module(self):
        assert SystemException().message == messages.SYSTEM_ERROR_MESSAGE

    def test_message_cannot_be_overridden(self):
        """对外文案固定：构造函数不提供 message 入参。"""
        try:
            SystemException("我自己写的文案")  # type: ignore[call-arg]
        except TypeError:
            pass
        else:
            raise AssertionError("SystemException 不允许自定义对外文案")

    def test_cause_is_kept(self):
        cause = RuntimeError("db down")
        assert SystemException(cause=cause).cause is cause

    def test_cause_defaults_to_none(self):
        assert SystemException().cause is None


class TestNotFoundExceptions:
    """同语义（资源不存在 / 对当前用户不可见）的异常状态码必须一致。"""

    def test_plan_not_found_is_404(self):
        assert InsurancePlanNotFoundException().status_code == 404

    def test_chat_thread_not_found_is_404(self):
        """会话不存在与方案不存在同语义，状态码统一为 404。"""
        assert ChatThreadNotFoundException().status_code == 404

    def test_chat_thread_message_does_not_distinguish_cause(self):
        """不区分"不存在"与"不属于你"，避免探测他人会话是否存在。"""
        message = ChatThreadNotFoundException().message
        assert message == "当前会话不存在 或者 不属于当前用户"

    def test_both_use_module_specific_codes(self):
        assert InsurancePlanNotFoundException().code == "PLAN_NOT_FOUND"
        assert ChatThreadNotFoundException().code == "CHAT_THREAD_NOT_FOUND"
