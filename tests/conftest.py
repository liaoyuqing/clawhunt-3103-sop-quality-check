"""pytest 公共夹具：一次性 schema、数据集加载、检查脚本子进程调用（stdout/stderr 走临时文件，不用管道）。"""

import json
import os
import subprocess
import sys
import time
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

    def _run(label="run", dataset=None, extra=(), schema_arg=True, dsn_mode="env", dsn_override=None, expect_report=True):
        if dataset:
            apply_dataset(dsn, schema, dataset)
        cmd = [sys.executable, str(ROOT / "check_sop_data_quality.py"), "--out-dir", str(tmp_path), "--label", label]
        if schema_arg:
            cmd += ["--schema", schema]
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("SOP_DB_DSN", None)
        if dsn_mode == "env":
            env["SOP_DB_DSN"] = dsn if dsn_override is None else dsn_override
        elif dsn_mode == "cli":
            cmd += ["--dsn", dsn if dsn_override is None else dsn_override]
        cmd += list(extra)
        # 输出重定向到临时文件而不是管道：受限沙箱/被杀环境里管道缓冲区更容易出问题，
        # 文件重定向只依赖普通文件 IO，进程被外部终止时也能拿到已写入的部分输出。
        out_path = tmp_path / ("stdout-" + label + ".log")
        err_path = tmp_path / ("stderr-" + label + ".log")
        json_path = tmp_path / ("report-" + label + ".json")
        attempt = 0
        while True:
            with open(out_path, "w", encoding="utf-8", errors="replace") as out_f, \
                    open(err_path, "w", encoding="utf-8", errors="replace") as err_f:
                proc = subprocess.run(
                    cmd,
                    stdout=out_f,
                    stderr=err_f,
                    env=env,
                    cwd=str(ROOT),
                )
            proc.stdout = out_path.read_text(encoding="utf-8", errors="replace")
            proc.stderr = err_path.read_text(encoding="utf-8", errors="replace")
            # 远端数据库偶发连接失败：退出码 2 且 stderr 有 [connect] 时重试，避免用例被瞬时抖动带崩
            if proc.returncode == 2 and "[connect]" in proc.stderr and attempt < 2:
                attempt += 1
                time.sleep(1.5)
                continue
            break
        report = None
        if json_path.exists():
            report = json.loads(json_path.read_text(encoding="utf-8"))
        if report is None and expect_report and proc.returncode == 0:
            raise AssertionError(
                "检查脚本退出码 0 但没有写出 JSON 报告：rc=0"
                + " stderr=" + (proc.stderr or "").strip()[:600]
                + " stdout=" + (proc.stdout or "").strip()[:400]
            )
        return proc, report

    return _run


@pytest.fixture
def run_sql(dsn, schema):
    def _run(statement, params=()):
        with connect(dsn) as conn:
            conn.execute("SELECT set_config('search_path', %s, false)", (quote_ident(schema),))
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
