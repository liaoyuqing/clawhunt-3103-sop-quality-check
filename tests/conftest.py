"""pytest 公共夹具：一次性 schema、数据集加载、检查脚本子进程调用。"""

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fixtures.datasets import apply_dataset, connect, count_rows, drop_schema, quote_ident, reset_schema  # noqa: E402

DSN = os.environ.get("SOP_DB_DSN", "").strip()
SKIP_REASON = "未设置 SOP_DB_DSN：这些用例需要一个 PostgreSQL 16 实例（测试会建一次性 schema 并在结束时删除）"


@pytest.fixture(scope="session")
def dsn():
    if not DSN:
        pytest.skip(SKIP_REASON)
    return DSN


@pytest.fixture
def schema(dsn):
    name = "t3103_t_" + uuid.uuid4().hex[:10]
    reset_schema(dsn, name)
    try:
        yield name
    finally:
        drop_schema(dsn, name)


@pytest.fixture
def run_case(dsn, schema, tmp_path):
    """跑一次检查脚本：dsn_mode=env 走环境变量，cli 走 --dsn，none 两者都不给。"""

    def _run(label="run", dataset=None, extra=(), schema_arg=True, dsn_mode="env", dsn_override=None):
        if dataset:
            apply_dataset(dsn, schema, dataset)
        cmd = [sys.executable, str(ROOT / "check_sop_data_quality.py"), "--out-dir", str(tmp_path), "--label", label]
        if schema_arg:
            cmd += ["--schema", schema]
        env = dict(os.environ)
        env.pop("SOP_DB_DSN", None)
        if dsn_mode == "env":
            env["SOP_DB_DSN"] = dsn if dsn_override is None else dsn_override
        elif dsn_mode == "cli":
            cmd += ["--dsn", dsn if dsn_override is None else dsn_override]
        cmd += list(extra)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(ROOT),
        )
        report = None
        json_path = tmp_path / ("report-" + label + ".json")
        if json_path.exists():
            report = json.loads(json_path.read_text(encoding="utf-8"))
        return proc, report

    return _run


@pytest.fixture
def run_sql(dsn, schema):
    def _run(statement, params=()):
        with connect(dsn) as conn:
            conn.execute("SET search_path TO " + quote_ident(schema))
            with conn.cursor() as cur:
                cur.execute(statement, params)
                if cur.description:
                    return cur.fetchall()
                return None

    return _run


@pytest.fixture
def counts(dsn, schema):
    def _counts(tables):
        return count_rows(dsn, schema, tables)

    return _counts
