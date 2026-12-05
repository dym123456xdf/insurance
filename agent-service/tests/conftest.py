"""pytest 全局配置。

把 `agent-service/` 目录加进 sys.path，保证测试里能 `import app.xxx`。
（项目根目录下没有 pyproject 的 pythonpath 配置时，pytest 只能发现
tests/ 同级的东西，找不到上一层的 app 包。）
"""

import sys
from pathlib import Path

# conftest.py 所在目录是 tests/，它的上一级就是 agent-service/（app 包的父目录）
PROJECT_ROOT = Path(__file__).resolve().parents[1]

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
