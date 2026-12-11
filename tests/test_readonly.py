"""AC3：脚本只执行 SELECT；断言运行前后各表行数不变。"""

import re
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest

from check_sop_data_quality import TARGET_TABLES
from fixtures.datasets import base_ids, base_instances, insert_instance, mk_instance, quote_ident, ts, uid

ROOT = Path(__file__).resolve().parents[1]
WRITE_KEYWORDS = ("INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE", "ALTER", "CREATE", "DROP", "GRANT", "COPY", "VACUUM")

def _stats(dsn, schema):
    last = None
    for _ in range(3):
        try:
            with psycopg.connect(dsn, autocommit=True, connect_timeout=20) as conn:
                conn.execute("SELECT pg_stat_clear_snapshot()")
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT coalesce(sum(n_tup_ins), 0), coalesce(sum(n_tup_upd), 0), "
                        "coalesce(sum(n_tup_del), 0) FROM pg_stat_user_tables WHERE schemaname = %s",
                        (schema,),
                    )
                    return tuple(cur.fetchone())
        except psycopg.OperationalError as exc:
            last = exc
            time.sleep(1)
    raise last

def test_row_counts_are_identical_before_and_after(run_case, counts):
    run_case("ro-load", dataset="bad")
    before = counts(TARGET_TABLES)
    proc, report = run_case("ro-run")
    after = counts(TARGET_TABLES)
    assert before == after
    assert all(value > 0 for value in before.values()), before
    for table in TARGET_TABLES:
        assert report["readonly"]["tables"][table]["before"] == before[table]
        assert report["readonly"]["tables"][table]["after"] == after[table]
        assert report["readonly"]["tables"][table]["unchanged"] is True
    assert report["readonly"]["unchanged"] is True
    assert proc.returncode == 1

def test_report_covers_every_target_table(run_case):
    proc, report = run_case("ro-tables", dataset="clean")
    assert set(report["readonly"]["tables"]) == set(TARGET_TABLES)
    assert set(TARGET_TABLES) == {
        "org", "site", "staff_account", "sop_template_version", "sop_instance", "sop_step_run",
    }

def test_session_transaction_is_read_only(run_case):
    proc, report = run_case("ro-flag", dataset="clean")
    assert report["readonly"]["transaction_read_only"] == "on"

def test_read_only_connection_options_reject_a_write(run_case, dsn, schema):
    """脚本用的连接参数（-c default_transaction_read_only=on）由服务端拒绝写入，无需发 SET。"""
    run_case("ro-write-load", dataset="clean")
    options = "-c default_transaction_read_only=on -c search_path=" + quote_ident(schema)
    with psycopg.connect(dsn, autocommit=True, options=options) as conn:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction) as info:
            conn.execute("INSERT INTO sop_instance DEFAULT VALUES")
        assert info.value.sqlstate in ("25006", "42501"), info.value.sqlstate

def test_pg_stat_write_counters_do_not_move(run_case, dsn, schema):
    run_case("stat-load", dataset="bad")
    time.sleep(0.5)
    before = _stats(dsn, schema)
    run_case("stat-run")
    time.sleep(0.5)
    after = _stats(dsn, schema)
    assert before == after, before

def test_source_files_contain_no_write_statement():
    files = [ROOT / "check_sop_data_quality.py"] + sorted((ROOT / "rules").glob("*.sql"))
    assert len(files) == 11
    offenders = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".py":
            # 去掉三引号块（sqlite 自测的内建 DDL 是测试夹具，不是生产写路径），保留行号
            text = re.sub(r'""".*?"""', lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
        for number, line in enumerate(text.splitlines(), start=1):
            code = line.split("--", 1)[0]
            code = re.sub(r"'([^']|'')*'", "''", code)   # 去掉 SQL 字符串字面量
            code = re.sub(r'"([^"\\]|\\.)*"', '""', code)   # 去掉 Python 字符串字面量
            code = code.upper()
            for keyword in WRITE_KEYWORDS:
                if re.search(r"(?<![A-Z_])" + keyword + r"(?![A-Z_])", code):
                    offenders.append(path.name + ":" + str(number) + " " + keyword)
    assert offenders == []

def test_rules_only_start_with_select_or_with():
    for path in sorted((ROOT / "rules").glob("*.sql")):
        body = [line for line in path.read_text(encoding="utf-8").splitlines() if not line.strip().startswith("--")]
        sql = "\n".join(body).strip()
        assert sql.split(None, 1)[0].upper() in ("SELECT", "WITH"), path.name
        assert sql.count(";") <= 1, path.name

def test_script_can_run_twice_without_side_effects(run_case):
    keys = []
    for index in range(2):
        inst = mk_instance(
            "twice-" + str(index),
            base_ids()["org"],
            base_ids()["site"],
            "completed",
            ts(2026, 10, 30),
            ts(2026, 10, 30, 10),
            ts(2026, 10, 30, 18),
        )
        assert inst["id"] == uid("twice-" + str(index))
        keys.append(inst["id"])
    run_case("twice-load", dataset="clean")
    first = run_case("twice-a")
    second = run_case("twice-b")
    assert first[0].returncode == second[0].returncode == 0
    assert first[1]["summary"]["total_hits"] == second[1]["summary"]["total_hits"] == 0
    assert len(set(keys)) == 2

def test_schema_wide_row_counts_are_unchanged(run_case):
    """除 6 张目标表外，当前 schema 里所有普通表也必须在运行前后行数一致（report.readonly.schema_tables）。"""
    proc, report = run_case("ro-all", dataset="bad")
    schema_tables = report["readonly"]["schema_tables"]
    assert set(schema_tables) >= set(TARGET_TABLES)
    assert all(item["unchanged"] is True for item in schema_tables.values()), schema_tables
    assert report["readonly"]["unchanged_all"] is True


def test_plan_guard_runs_for_every_rule_by_default(run_case):
    """默认规则路径在每条规则执行前做 EXPLAIN (FORMAT JSON) 计划校验，report.plan_checked 全为 True。"""
    proc, report = run_case("ro-plan-default", dataset="clean")
    assert report["rules"]
    assert all(entry.get("plan_checked") is True for entry in report["rules"]), [
        entry["id"] for entry in report["rules"] if not entry.get("plan_checked")
    ]


def test_script_sends_no_session_statements():
    """静态证明：脚本只发 SELECT（含执行前的 EXPLAIN），会话设置全部走连接参数。"""
    text = (ROOT / "check_sop_data_quality.py").read_text(encoding="utf-8")
    assert not re.search(r"execute\(\s*[\"']\s*(SET|SHOW)\b", text, re.I), "脚本里不应有 SET/SHOW 语句"
    assert text.count('execute("EXPLAIN (FORMAT JSON) "') == 1, "EXPLAIN 只在 verify_plan() 里出现"
    assert "verify_plan(conn, body, params)" in text, "PG 规则执行前必须调用计划校验"
    assert "default_transaction_read_only=on" in text and "statement_timeout=60000" in text


CTE_WRITE_SQL = "WITH d AS (DELETE FROM sop_step_run RETURNING id) SELECT id FROM d"


def test_static_first_keyword_check_alone_passes_cte_write():
    """静态首词检查只认 SELECT/WITH：CTE 写语句首词是 WITH，会被放行——这正是运行时计划校验要补的洞。"""
    import check_sop_data_quality as checker

    assert checker.first_keyword(CTE_WRITE_SQL) == "WITH"
    assert checker.is_read_only_sql(CTE_WRITE_SQL) is True


def test_cte_write_rule_is_rejected_at_runtime_before_execution(run_case, dsn, schema, counts):
    """反向用例：把 WITH ... DELETE 做成规则，走产品 execute_rule() 路径，必须在执行前被计划校验拒绝。"""
    import check_sop_data_quality as checker

    run_case("ro-cte-load", dataset="clean")
    before = counts(TARGET_TABLES)
    rule = {
        "id": "Q99", "name": "CTE 写语句反例", "level": "warning", "target": "sop_step_run",
        "fix": "仅测试", "params": [], "sql": CTE_WRITE_SQL, "sql_file": "rules/Q99_test.sql",
    }
    with checker.connect_session(checker.parse_dsn(dsn), schema) as conn:
        checker.enter_readonly(conn)
        with pytest.raises(checker.ConfigError) as info:
            checker.execute_rule(conn, rule, 20, check_readonly=True)
        assert "ModifyTable" in str(info.value), str(info.value)
    assert counts(TARGET_TABLES) == before, "计划校验必须先于任何执行，行数不得变化"


def test_cte_write_is_also_blocked_by_the_readonly_transaction(run_case, dsn, schema, counts):
    """第二层兜底：即使绕过计划校验直接执行该语句，服务端只读事务也会拒绝（无行变化）。"""
    import check_sop_data_quality as checker

    run_case("ro-cte-tx-load", dataset="clean")
    before = counts(TARGET_TABLES)
    with checker.connect_session(checker.parse_dsn(dsn), schema) as conn:
        checker.enter_readonly(conn)
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            checker.execute(CTE_WRITE_SQL, conn, check_readonly=True)
    assert counts(TARGET_TABLES) == before


def test_non_select_rule_is_rejected_at_load_time(tmp_path, monkeypatch):
    """把一条规则改写成 INSERT：load_rules 必须以 ConfigError 拒绝，脚本非 0 退出且不执行任何规则。"""
    import check_sop_data_quality as checker

    bad_dir = tmp_path / "rules"
    bad_dir.mkdir()
    (bad_dir / "Q99_write.sql").write_text(
        "-- id: Q99\n-- name: 故意写入\n-- level: blocker\n-- target: sop_step_run\n-- fix: 仅测试\n"
        "INSERT INTO sop_step_run (id) VALUES ('x')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(checker, "RULES_DIR", bad_dir)
    monkeypatch.setattr(checker, "BASE_DIR", tmp_path)
    with pytest.raises(checker.ConfigError) as info:
        checker.load_rules(None)
    assert "不是只读查询" in str(info.value)

pytestmark = pytest.mark.db
