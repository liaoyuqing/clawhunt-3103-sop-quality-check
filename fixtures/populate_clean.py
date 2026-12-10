#!/usr/bin/env python3
"""加载干净数据集：10 条规则零命中，用于验收退出码 0 与不误报。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fixtures.populate import run  # noqa: E402


if __name__ == "__main__":
    sys.exit(run("clean"))

