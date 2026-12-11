"""AC1/AC3 方言对照：同一份 bad 数据集、同一批规则，PG16 与 SQLite 命中数必须一致（Q08 单位显式归一到整数秒）。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.db
def test_pg_and_sqlite_agree_on_every_rule(dsn, schema):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "dialect_parity.py"), "--dsn", dsn, "--schema", schema],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=str(ROOT),
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "parity=ok rules=10" in proc.stdout
    assert proc.stdout.count("FAIL") == 0
