#!/usr/bin/env python3
"""加载仅警告数据集：只有 Q03 两条，没有 blocker，用于验收退出码 0。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fixtures.populate import run  # noqa: E402


if __name__ == "__main__":
    sys.exit(run("warnings"))

