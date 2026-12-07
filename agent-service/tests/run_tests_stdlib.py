"""标准库版测试运行器——pytest 不可用时的等价替代。

背景：当前 `.venv` 装不上 pytest（镜像源 403），而测试文件是按 pytest 风格写的
（`TestXxx` 类 + `test_xxx` 方法）。本运行器加载同一批测试文件、逐个执行断言方法，
输出 `N passed, M failed`，断言内容与 pytest 跑的是同一套。

用法：
    .venv/bin/python -m tests.run_tests_stdlib                      # 跑 tests/ 下全部
    .venv/bin/python -m tests.run_tests_stdlib test_history_repair  # 只跑指定文件

约定：测试文件里不使用 pytest 专有 fixture / pytest.raises，
只写纯 assert，这样两套运行器的行为完全一致。
"""

import asyncio
import importlib.util
import inspect
import sys
import traceback
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = TESTS_DIR.parent


def _load_module(path: Path):
    """按文件路径加载测试模块。"""
    module_name = f"tests.{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _collect_cases(module):
    """收集模块里的测试用例：(标识, 可调用对象)。"""
    cases = []
    for name, obj in vars(module).items():
        if name.startswith("test_") and inspect.isfunction(obj):
            cases.append((name, obj))
        elif name.startswith("Test") and inspect.isclass(obj):
            # 测试类实例化一次即可（用例之间不共享状态）
            instance = obj()
            for method_name, method in vars(obj).items():
                if method_name.startswith("test_") and inspect.isfunction(method):
                    cases.append(
                        (f"{name}::{method_name}", getattr(instance, method_name))
                    )
    return cases


def _run_case(func) -> None:
    """执行一个用例；async 用例用 asyncio.run 跑。"""
    outcome = func()
    if inspect.isawaitable(outcome):
        asyncio.run(_await(outcome))


async def _await(awaitable):
    return await awaitable


def _resolve_targets(targets: list[str]) -> list[Path]:
    if not targets:
        return sorted(TESTS_DIR.glob("test_*.py"))
    resolved = []
    for target in targets:
        path = Path(target)
        if not path.is_absolute():
            if path.suffix == "":
                path = path.with_suffix(".py")
            path = TESTS_DIR / path
        if not path.exists():
            path = PROJECT_ROOT / target
        if not path.exists() and path.suffix == "":
            path = path.with_suffix(".py")
        if not path.exists():
            raise FileNotFoundError(f"找不到测试文件：{target}")
        resolved.append(path)
    return resolved


def main(argv: list[str]) -> int:
    # 保证 app / tests 包都能被导入
    for path in (str(PROJECT_ROOT), str(TESTS_DIR.parent)):
        if path not in sys.path:
            sys.path.insert(0, path)

    targets = _resolve_targets(argv)
    passed = 0
    failures: list[tuple[str, str]] = []

    for path in targets:
        print(f"\n=== {path.name} ===")
        module = _load_module(path)
        for case_name, func in _collect_cases(module):
            try:
                _run_case(func)
            except Exception:  # noqa: BLE001 - 收集失败详情
                failures.append((f"{path.name}::{case_name}", traceback.format_exc()))
                print(f"FAIL {case_name}")
            else:
                passed += 1
                print(f"PASS {case_name}")

    print(f"\n{passed} passed, {len(failures)} failed")
    for case_name, detail in failures:
        print(f"\n--- FAILED {case_name} ---\n{detail}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
