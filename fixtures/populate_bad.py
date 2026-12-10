#!/usr/bin/env python3
"""加载埋错数据集：10 条规则各埋入固定条数，用于验收命中数与退出码。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fixtures.populate import run  # noqa: E402


if __name__ == "__main__":
    sys.exit(run("bad"))

