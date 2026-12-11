"""离线自测：不读 SOP_DB_DSN、不连数据库，只验证纯逻辑与 --selftest 全链路。"""

import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import check_sop_data_quality as checker  # noqa: E402


def _selftest_args(**overrides):
    base = dict(
        label="selftest",
        schema=None,
        expect=None,
        out_dir="out",
        format="both",
        sample_limit=checker.SAMPLE_LIMIT,
        strict=False,
        quiet=True,
    )
    base.update(overrides)
    return types.SimpleNamespace(**base)


def _run_cli(extra, env=None, tmp_path=None):
    # 与 conftest 的 _run 保持一致：Windows 文件重定向默认 cp936，显式固定 UTF-8。
    env = dict(os.environ) if env is None else dict(env)
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [sys.executable, str(ROOT / "check_sop_data_quality.py")] + list(extra)
    if tmp_path is None:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(ROOT))
    out_path = Path(tmp_path) / "stdout.log"
    err_path = Path(tmp_path) / "stderr.log"
    with open(out_path, "w", encoding="utf-8", errors="replace") as out_f, \
            open(err_path, "w", encoding="utf-8", errors="replace") as err_f:
        proc = subprocess.run(cmd, stdout=out_f, stderr=err_f, env=env, cwd=str(ROOT))
    proc.stdout = out_path.read_text(encoding="utf-8", errors="replace")
    proc.stderr = err_path.read_text(encoding="utf-8", errors="replace")
    return proc


def test_every_violation_row_counts_as_one_hit():
    """命中口径：一行命中 = 一条违规记录行；脚本用 count(*) 逐行统计，不再按 record_id 去重。"""
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE t (id text, flag text);\n"
        "CREATE TABLE u (id text, tid text);\n"
        "INSERT INTO t VALUES ('r1', 'x'), ('r2', 'x'), ('r3', 'y');\n"
        "INSERT INTO u VALUES ('u1', 'r1'), ('u2', 'r1'), ('u3', 'r2');\n"
    )
    # r1 被 JOIN 出 2 行：行级口径数 3 条命中；规则本身必须只投影违规行、不产生多余 JOIN 行。
    rule = {
        "id": "Q99",
        "name": "自测：JOIN 产生重复行",
        "level": "blocker",
        "target": "sop_step_run",
        "fix": "自测假数据",
        "sql": "SELECT CAST(t.id AS text) AS record_id FROM t JOIN u ON u.tid = t.id",
        "sql_file": "rules/selftest",
    }
    hits, samples = checker.execute_rule(conn, rule, 20, check_readonly=False)
    assert hits == 3, hits
    assert samples == ["r1", "r1", "r2"], samples
    conn.close()


def test_overlap_and_distinct_records_are_summarized():
    """同一记录被多条规则命中时：命中合计仍按规则累加，另报去重条数与重叠条数。"""
    results = [
        {"level": "blocker", "hits": 2, "record_ids": ["r1", "r2"]},
        {"level": "warning", "hits": 2, "record_ids": ["r2", "r3"]},
        {"level": "warning", "hits": 0, "record_ids": []},
    ]
    summary = checker.summarize(results)
    assert summary["total_hits"] == 4
    assert summary["distinct_records"] == 3
    assert summary["overlap_records"] == 1
    # 有规则命中数超出扫描上限时只报总数，不给出失真的去重值。
    capped = checker.summarize([{"level": "blocker", "hits": 9000, "record_ids": None}])
    assert capped["total_hits"] == 9000
    assert capped["distinct_records"] is None and capped["overlap_records"] is None

def test_parse_uri_password_with_special_characters():
    params = checker.parse_dsn(
        "postgresql://" + "sop_ro:" + "p%40ss%3A%2F%25%20word" + "@db.example.internal:5432/member_space"
    )
    assert params["user"] == "sop_ro"
    assert params["password"] == "p@ss:/% word"
    assert params["host"] == "db.example.internal"
    assert params["port"] == "5432"
    assert params["dbname"] == "member_space"


def test_parse_keyword_password_with_special_characters():
    params = checker.parse_dsn(
        "host=db.example.internal port=5432 user=sop_ro dbname=member_space password='p@ss:/% word'"
    )
    assert params["password"] == "p@ss:/% word"
    assert params["dbname"] == "member_space"


def test_invalid_dsn_raises_config_error_without_echoing_input():
    with pytest.raises(checker.ConfigError) as info:
        checker.parse_dsn("postgresql://sop_ro@db.example.invalid:5432")
    assert "db.example.invalid" not in str(info.value)
    assert "password" not in str(info.value).lower()


def test_logs_and_errors_redact_password():
    params = checker.parse_dsn(
        "host=db.example.internal port=5432 user=sop_ro dbname=member_space password='p@ss:/% word'"
    )
    assert "p@ss" not in checker.describe_target(params)
    message = checker.redact("connection failed: password='p@ss:/% word' host=db.example.internal", params)
    assert "p@ss" not in message
    assert "***" in message


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "  -- 说明\n SELECT count(*) FROM sop_instance",
        "WITH x AS (SELECT 1 AS id) SELECT * FROM x",
        "  -- c\nWITH x AS (SELECT 1) SELECT * FROM x",
    ],
)
def test_readonly_scan_accepts_select_and_with(sql):
    assert checker.is_read_only_sql(sql) is True


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO sop_instance (id) VALUES ('x')",
        "UPDATE sop_instance SET status = 'completed'",
        "DELETE FROM sop_instance",
        "TRUNCATE sop_instance",
        "DROP TABLE sop_instance",
        "CREATE TABLE x (id int)",
        "GRANT SELECT ON sop_instance TO sop_ro",
    ],
)
def test_readonly_scan_rejects_writes(sql):
    assert checker.is_read_only_sql(sql) is False


def test_selftest_counts_samples_and_severity():
    results, errors = checker.run_all_rules(checker._SelftestConnection(), checker.SELFTEST_RULES, 20)
    assert errors == []
    assert len(results) == 3
    assert results[0]["hits"] == 25
    assert len(results[0]["samples"]) == 20
    assert results[0]["samples_truncated"] is True
    assert results[1]["hits"] == 3 and len(results[1]["samples"]) == 3
    summary = checker.summarize(results)
    assert {key: summary[key] for key in ("rules", "hit_rules", "total_hits", "blockers", "warnings")} == {
        "rules": 3,
        "hit_rules": 2,
        "total_hits": 28,
        "blockers": 25,
        "warnings": 3,
    }
    # 三条规则命中互不相同：去重后仍是 28 条，重叠 0。
    assert summary["distinct_records"] == 28
    assert summary["overlap_records"] == 0


def test_readonly_assertion_rejects_non_readonly_session():
    conn = checker._SelftestConnection(readonly_flag="off")
    with pytest.raises(checker.ConfigError):
        with conn.cursor() as cur:
            checker.assert_readonly(cur)


def test_report_fields_and_exit_code_are_complete():
    results, errors = checker.run_all_rules(checker._SelftestConnection(), checker.SELFTEST_RULES, 20)
    summary = checker.summarize(results)
    report = checker.build_report(
        _selftest_args(),
        "selftest",
        "selftest-stub",
        "on",
        {table: 0 for table in checker.TARGET_TABLES},
        {table: 0 for table in checker.TARGET_TABLES},
        results,
        errors,
        summary,
        1,
    )
    assert report["summary"]["total_hits"] == 28
    assert report["readonly"]["unchanged"] is True
    for field in ("id", "name", "level", "target", "fix", "hits", "samples", "samples_truncated", "error"):
        assert field in report["rules"][0]
    markdown = checker.render_markdown(report)
    assert "| 命中合计 | 28（blocker 25 / warning 3） |" in markdown
    assert "| 退出码 | 1 |" in markdown
    assert "Q01" in markdown


def test_exit_code_mapping():
    assert checker.decide_exit_code({"blockers": 1, "warnings": 0, "total_hits": 1}, [], False) == 1
    assert checker.decide_exit_code({"blockers": 0, "warnings": 2, "total_hits": 2}, [], False) == 0
    assert checker.decide_exit_code({"blockers": 0, "warnings": 2, "total_hits": 2}, [], True) == 1
    assert checker.decide_exit_code({"blockers": 0, "warnings": 0, "total_hits": 0}, [], False) == 0
    assert checker.decide_exit_code({"blockers": 5, "warnings": 0, "total_hits": 5}, [{"rule": "Q01", "error": "x"}], False) == 2


def test_cli_selftest_passes_without_dsn(tmp_path):
    env = {key: value for key, value in os.environ.items() if key != "SOP_DB_DSN"}
    env["PYTHONIOENCODING"] = "utf-8"
    proc = _run_cli(["--selftest"], env=env, tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "[selftest] PASS 13 checks, exit 0" in proc.stdout
    assert "[selftest] FAIL" not in proc.stdout + proc.stderr


def test_cli_selftest_ignores_unreachable_dsn(tmp_path):
    env = {key: value for key, value in os.environ.items() if key != "SOP_DB_DSN"}
    env["SOP_DB_DSN"] = "postgresql://" + "sop_ro:" + "p%40ss" + "@db.example.invalid:5432/member_space"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = _run_cli(["--selftest"], env=env, tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "[selftest] PASS" in proc.stdout


def test_password_file_reads_first_line_only(tmp_path):
    path = tmp_path / "pw.txt"
    path.write_text("p@ss:/% word\nsecond-line\n", encoding="utf-8")
    assert checker.read_password_file(str(path)) == "p@ss:/% word"


def test_empty_password_file_is_config_error(tmp_path):
    path = tmp_path / "empty.txt"
    path.write_text("\n", encoding="utf-8")
    with pytest.raises(checker.ConfigError):
        checker.read_password_file(str(path))


def test_password_in_cli_dsn_is_rejected():
    raw = "postgresql://" + "sop_ro:" + "p%40ss" + "@db.example.internal:5432/member_space"
    args = types.SimpleNamespace(dsn=raw)
    with pytest.raises(checker.ConfigError) as info:
        checker.reject_cli_password(args, checker.parse_dsn(raw), [])
    assert "--dsn" in str(info.value)


def test_password_equals_token_is_rejected():
    args = types.SimpleNamespace(dsn=None)
    with pytest.raises(checker.ConfigError):
        checker.reject_cli_password(args, {}, ["--dsn", "host=h password=x user=u dbname=d"])


def test_pgpassword_read_once_then_removed(monkeypatch):
    monkeypatch.setenv("PGPASSWORD", "env-secret")
    args = types.SimpleNamespace(dsn=None, password_file=None)
    params = {}
    checker.apply_password(args, params)
    assert params["password"] == "env-secret"
    assert "PGPASSWORD" not in os.environ


def test_cli_selftest_rules_passes_without_dsn(tmp_path):
    env = {key: value for key, value in os.environ.items() if key != "SOP_DB_DSN"}
    env["PYTHONIOENCODING"] = "utf-8"
    proc = _run_cli(["--selftest-rules"], env=env, tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "bad Q01=3 Q02=2 Q03=4 Q04=2 Q05=2 Q06=2 Q07=2 Q08=3 Q09=1 Q10=2 exit=1" in proc.stdout
    assert "[selftest-rules] PASS 6 datasets, exit 0" in proc.stdout


def test_privilege_missing_select_fails():
    info = checker.evaluate_privileges("sop_ro", "public", False, [("org", True, True), ("sop_instance", True, False)])
    assert info["ok"] is False
    assert info["missing_select"] == ["sop_instance"]


def test_privilege_missing_table_fails():
    info = checker.evaluate_privileges("sop_ro", "public", False, [("org", False, False)])
    assert info["ok"] is False
    assert info["missing_tables"] == ["org"]


def test_readonly_role_without_create_is_ok():
    info = checker.evaluate_privileges(
        "sop_ro", "public", False, [("org", True, True), ("sop_step_run", True, True)]
    )
    assert info["ok"] is True and info["can_create_schema"] is False


def test_cli_dsn_with_password_exits_2(tmp_path):
    # 回归：Windows 把子进程 stdout/stderr 重定向到文件时，Python 默认用系统 locale（cp936）写字节；
    # 入口固定 UTF-8、测试端也设 PYTHONIOENCODING，避免中文断言读到乱码。
    env = {key: value for key, value in os.environ.items() if key != "SOP_DB_DSN"}
    env["PYTHONIOENCODING"] = "utf-8"
    raw = "postgresql://" + "sop_ro:" + "p%40ss" + "@db.example.invalid:5432/member_space"
    proc = _run_cli(["--dsn", raw], env=env, tmp_path=tmp_path)
    assert proc.returncode == 2, proc.stderr
    assert "不要把口令写进命令行" in proc.stderr


def _plan_stub(monkeypatch, plan_doc):
    """把 checker.execute 换成只回一行 EXPLAIN (FORMAT JSON) 的桩，验证计划校验本身。"""
    calls = []

    def fake_execute(sql, conn, params=None, check_readonly=False):
        calls.append(sql)
        return [(json.dumps(plan_doc) if isinstance(plan_doc, (list, dict)) else plan_doc,)]

    monkeypatch.setattr(checker, "execute", fake_execute)
    return calls


def test_plan_json_write_node_is_rejected(monkeypatch):
    # EXPLAIN (FORMAT JSON) 的结构化计划里出现写节点 -> 拒绝；判定按 Node Type 精确比对，
    # 不再依赖 Plan 文本里的 'Insert on' 之类子串，表名带 insert 字样也不会误伤。
    calls = _plan_stub(monkeypatch, [{"Plan": {"Node Type": "ModifyTable", "Operation": "Insert",
                                      "Plans": [{"Node Type": "Seq Scan", "Relation Name": "sop_step_run__insert_log"}]}}])
    with pytest.raises(checker.ConfigError) as info:
        checker.verify_plan(None, "WITH x AS (SELECT 1) SELECT * FROM x")
    assert "ModifyTable" in str(info.value)
    assert calls and calls[0].startswith("EXPLAIN (FORMAT JSON) ")
    assert "ANALYZE" not in calls[0].upper()


def test_plan_json_read_only_plan_passes(monkeypatch):
    _plan_stub(monkeypatch, [{"Plan": {"Node Type": "Aggregate", "Plans": [{"Node Type": "Index Scan",
                               "Relation Name": "sop_step_run"}]}}])
    assert checker.verify_plan(None, "SELECT 1 AS record_id") is True


def test_plan_without_nodes_is_rejected(monkeypatch):
    _plan_stub(monkeypatch, [{"Plan": {}}])
    with pytest.raises(checker.ConfigError) as info:
        checker.verify_plan(None, "SELECT 1 AS record_id")
    assert "计划为空" in str(info.value)


def test_sample_limit_must_be_int_in_range():
    assert checker.checked_sample_limit(1) == 1
    assert checker.checked_sample_limit(1000) == 1000
    for bad in (0, 1001, -1, True, "20", "20; DROP TABLE x", 20.0):
        with pytest.raises(checker.ConfigError):
            checker.checked_sample_limit(bad)


def test_rule_sql_comes_only_from_rules_dir(tmp_path, monkeypatch):
    # 规则来自目录扫描（不是硬编码白名单）：真实仓库 rules/ 下 10 条全部被读到。
    loaded = checker.load_rules(None)
    assert [rule["id"] for rule in loaded] == ["Q%02d" % index for index in range(1, 11)]
    assert all(checker.is_read_only_sql(rule["sql"]) for rule in loaded)
    assert checker.is_read_only_sql("DELETE FROM x") is False

    # 指向仓库 rules/ 之外的目录时，父目录校验必须拒绝，避免外部 SQL 混入。
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "Q98_stray.sql").write_text(
        "-- id: Q98\n-- name: 外部规则\n-- level: warning\n-- target: sop_step_run\n-- fix: 仅测试\n"
        "SELECT 1 AS record_id\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(checker, "RULES_DIR", outside)
    with pytest.raises(checker.ConfigError) as info:
        checker.load_rules(None)
    assert "不在 rules/ 目录内" in str(info.value)

def test_rules_have_no_implicit_interval_or_dialect_time_functions():
    # 阈值只作为命名参数绑定；时间减法在 SQL 内显式用 EXTRACT(EPOCH ...) 归一成整数秒，
    # 不使用 interval 字面量、now() 或 julianday 这类依赖方言的时间函数。
    for path in sorted(checker.RULES_DIR.glob("Q*.sql")):
        body = "\n".join(
            line for line in path.read_text(encoding="utf-8").splitlines()
            if not line.strip().startswith("--")
        ).lower()
        assert "interval" not in body, path.name
        assert "now(" not in body, path.name
        assert "julianday" not in body, path.name
    q08 = (checker.RULES_DIR / "Q08_step_duration_over_30d.sql").read_text(encoding="utf-8")
    assert ":window" in q08 and ":cutoff" in q08
    assert "EXTRACT(EPOCH FROM (s.finished_at - s.started_at)) > :window" in q08


def test_offline_dialect_rewrite_is_declared_minimal_and_guarded():
    """SQLite 只有 Q08 一处已声明改写；片段缺失必须报错，不允许静默按另一种语义执行。"""
    import sqlite3

    assert set(checker.SQLITE_SQL_REWRITES) == {"Q08"}
    assert len(checker.SQLITE_SQL_REWRITES["Q08"]) == 1
    old, new = checker.SQLITE_SQL_REWRITES["Q08"][0]
    rules = {rule["id"]: rule for rule in checker.load_rules(None)}
    q08 = rules["Q08"]
    sq = sqlite3.connect(":memory:")
    try:
        sqlite_sql = checker.rule_sql(sq, q08)
        assert old not in sqlite_sql and new in sqlite_sql
        assert checker.rule_sql(object(), q08) == q08["sql"], "PG 路径必须原样执行规则 SQL"
        assert checker.rule_sql(sq, rules["Q01"]) == rules["Q01"]["sql"], "其他规则不得被改写"
        with pytest.raises(checker.ConfigError):
            checker.rule_sql(sq, dict(q08, sql="SELECT 1"))
    finally:
        sq.close()
    source = (ROOT / "check_sop_data_quality.py").read_text(encoding="utf-8")
    assert "load_offline_fixture" in source and "def sqlite_cases" not in source


def test_committed_offline_fixtures_match_generator(tmp_path):
    import hashlib
    import subprocess

    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "make_fixtures.py"), "--out", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT),
    )
    assert proc.returncode == 0, proc.stderr
    committed = ROOT / "fixtures" / "offline"
    generated = {path.name: path.read_bytes() for path in tmp_path.glob("*.*")}
    assert set(generated) == {path.name for path in committed.glob("*.*")}
    for name, data in generated.items():
        assert data == (committed / name).read_bytes(), name
    digest = hashlib.sha256()
    for path in sorted(committed.glob("*.*")):
        digest.update(path.name.encode("utf-8"))
        digest.update(path.read_bytes())
    assert "sha256=" + digest.hexdigest() + " files=" + str(len(generated)) in proc.stdout


def test_q05_counts_each_pending_step_on_a_completed_instance():
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE sop_instance (id TEXT PRIMARY KEY, status TEXT, deleted_at TEXT);\n"
        "CREATE TABLE sop_step_run (id TEXT PRIMARY KEY, instance_id TEXT, status TEXT, deleted_at TEXT);\n"
        "INSERT INTO sop_instance VALUES ('i1', 'completed', NULL);\n"
        "INSERT INTO sop_step_run VALUES ('s1', 'i1', 'pending', NULL),\n"
        "       ('s2', 'i1', 'pending', NULL), ('s3', 'i1', 'completed', NULL);\n"
    )
    rule = [item for item in checker.load_rules(None) if item["id"] == "Q05"][0]
    hits, samples = checker.execute_rule(conn, rule, 20, check_readonly=False)
    assert hits == 2, hits
    assert samples == ["s1", "s2"], samples
    conn.close()


def test_q08_threshold_is_a_bound_parameter_in_sql():
    import datetime
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE sop_step_run (id TEXT PRIMARY KEY, status TEXT, started_at INTEGER,\n"
        "       finished_at INTEGER, deleted_at TEXT);\n"
    )
    now = datetime.datetime(2026, 12, 10, 0, 0, tzinfo=datetime.timezone.utc)
    ref = int(now.timestamp())
    day = 86400
    conn.executemany(
        "INSERT INTO sop_step_run VALUES (?, ?, ?, ?, NULL)",
        [
            ("s1", "completed", ref - 40 * day, None),        # 未完成、已等 40 天 → 命中
            ("s2", "completed", ref - 3 * day, None),         # 未完成、只等 3 天 → 不命中
            ("s3", "completed", ref - 80 * day, ref - 10 * day),  # 耗时 70 天 → 命中
            ("s4", "completed", ref - 20 * day, ref - 1 * day),   # 耗时 19 天 → 不命中
        ],
    )
    rule = [item for item in checker.load_rules(None) if item["id"] == "Q08"][0]
    hits, samples = checker.execute_rule(conn, rule, 20, check_readonly=False, now=now)
    assert hits == 2, hits
    assert samples == ["s1", "s3"], samples
    conn.close()
