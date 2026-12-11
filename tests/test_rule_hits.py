"""AC1：埋错数据集上 10 条规则全部命中，且命中数与埋入数逐一相等。"""

import pytest

import json

from fixtures.datasets import base_instances, expected_counts, insert_step, mk_step, ts, uid

def test_all_ten_rules_hit_exactly_the_buried_counts(run_case):
    proc, report = run_case("bad", dataset="bad", extra=["--expect", "fixtures/expected/bad.json"])
    expected = {key: int(value) for key, value in expected_counts("bad").items()}
    actual = {rule["id"]: rule["hits"] for rule in report["rules"]}

    assert sorted(actual) == ["Q01", "Q02", "Q03", "Q04", "Q05", "Q06", "Q07", "Q08", "Q09", "Q10"]
    assert actual == expected
    assert all(value > 0 for value in actual.values()), actual
    assert sum(expected.values()) == 23
    assert report["summary"]["total_hits"] == 23
    assert report["summary"]["hit_rules"] == 10
    assert report["summary"]["blockers"] == 11
    assert report["summary"]["warnings"] == 12
    assert report["summary"]["distinct_records"] == 23
    assert report["summary"]["overlap_records"] == 0
    assert report["reconciliation"]["matched"] is True
    assert report["reconciliation"]["mismatches"] == []
    assert proc.returncode == 1

def test_join_duplicates_collapse_to_one_record(run_case, dsn, schema):
    """规则 SQL 因 JOIN 出现重复行时：命中数与样例都按 DISTINCT record_id 去重，不重复计数。"""
    import psycopg

    import check_sop_data_quality as checker
    from fixtures.datasets import quote_ident

    run_case("dup-load", dataset="bad")
    rule = {
        "id": "Q99",
        "name": "用例：JOIN 放大行数",
        "level": "blocker",
        "target": "sop_step_run",
        "fix": "用例假规则",
        # 同实例的每条步骤都会与同实例的其他步骤配对：单条记录被放大成多行。
        "sql": (
            "SELECT CAST(s.id AS text) AS record_id FROM sop_step_run AS s "
            "JOIN sop_step_run AS peer ON peer.instance_id = s.instance_id"
        ),
        "sql_file": "rules/selftest",
    }
    options = "-c search_path=" + quote_ident(schema) + " -c default_transaction_read_only=on"
    with psycopg.connect(dsn, autocommit=True, connect_timeout=20, options=options) as conn:
        checker.enter_readonly(conn)          # 与主流程一致：只断言只读，不发 SET
        raw = conn.execute("SELECT count(*) FROM sop_step_run").fetchone()[0]
        hits, samples = checker.execute_rule(conn, rule, 20)
        amplified = conn.execute(
            "SELECT count(*) FROM sop_step_run AS s JOIN sop_step_run AS peer ON peer.instance_id = s.instance_id"
        ).fetchone()[0]
    assert amplified > raw, (amplified, raw)
    assert hits == raw                       # 去重后等于记录数，而不是 JOIN 放大的行数
    assert len(samples) == 20 and len(set(samples)) == 20
    assert len(set(samples)) <= hits


def test_level_totals_match_the_rule_levels(run_case):
    proc, report = run_case("levels", dataset="bad")
    levels = {rule["id"]: rule["level"] for rule in report["rules"]}
    assert set(levels.values()) == {"blocker", "warning"}
    assert {rule_id for rule_id, level in levels.items() if level == "blocker"} == {
        "Q01", "Q02", "Q04", "Q05", "Q07",
    }
    blocker_hits = sum(rule["hits"] for rule in report["rules"] if rule["level"] == "blocker")
    warning_hits = sum(rule["hits"] for rule in report["rules"] if rule["level"] == "warning")
    assert blocker_hits == report["summary"]["blockers"] == 11
    assert warning_hits == report["summary"]["warnings"] == 12
    assert blocker_hits + warning_hits == report["summary"]["total_hits"]

def test_samples_are_the_buried_records(run_case):
    proc, report = run_case("samples", dataset="bad")
    samples = {rule["id"]: set(rule["samples"]) for rule in report["rules"]}

    assert samples["Q01"] == {uid("q01-s1"), uid("q01-s2"), uid("q01-s3")}
    assert samples["Q02"] == {uid("q02-i1"), uid("q02-i2")}
    assert samples["Q03"] == {uid("q03-s1"), uid("q03-s2"), uid("q03-s3"), uid("q03-s4")}
    assert samples["Q04"] == {uid("q04-s1"), uid("q04-s2")}
    assert samples["Q05"] == {uid("q05-i1")}
    assert samples["Q06"] == {uid("q06-s1"), uid("q06-s2")}
    assert samples["Q07"] == {uid("q07-s1"), uid("q07-s2"), uid("q07-s3")}
    assert samples["Q08"] == {uid("q08-s1"), uid("q08-s2"), uid("q08-s3")}
    assert samples["Q09"] == {uid("q09-i1")}
    assert samples["Q10"] == {uid("q10-i1"), uid("q10-i2")}

def test_excluded_rows_stay_out_of_the_samples(run_case):
    proc, report = run_case("samples-excluded", dataset="bad")
    samples = {rule["id"]: set(rule["samples"]) for rule in report["rules"]}
    assert uid("q04-s3") not in samples["Q04"]
    assert uid("soft-s2") not in samples["Q04"]
    assert uid("soft-i1") not in samples["Q02"]
    assert uid("q02-i3") not in samples["Q02"]
    assert uid("base-s1") not in samples["Q01"]

def test_clean_dataset_has_zero_hits(run_case):
    proc, report = run_case("clean", dataset="clean", extra=["--expect", "fixtures/expected/clean.json"])
    assert [rule["hits"] for rule in report["rules"]] == [0] * 10
    assert report["summary"]["total_hits"] == 0
    assert report["summary"]["hit_rules"] == 0
    assert report["reconciliation"]["matched"] is True
    assert proc.returncode == 0

def test_warning_only_dataset_hits_only_q03(run_case):
    proc, report = run_case("warnings", dataset="warnings", extra=["--expect", "fixtures/expected/warnings.json"])
    assert [rule["hits"] for rule in report["rules"]] == [0, 0, 2, 0, 0, 0, 0, 0, 0, 0]
    assert report["summary"]["total_hits"] == 2
    assert report["summary"]["blockers"] == 0
    assert report["summary"]["warnings"] == 2
    assert report["reconciliation"]["matched"] is True
    assert proc.returncode == 0

def test_samples_are_capped_at_20(run_case, dsn, schema):
    run_case("cap-load", dataset="clean")
    inst = base_instances()[uid("base-i3")]
    for index in range(25):
        insert_step(
            dsn,
            schema,
            mk_step(
                inst,
                "cap-%02d" % index,
                "completed",
                "cap_%02d" % index,
                uid("staff-1"),
                ts(2026, 10, 21, 12),
                ts(2026, 10, 21, 11),
            ),
        )
    proc, report = run_case("cap", extra=["--rules", "Q01"])
    rule = report["rules"][0]
    assert rule["hits"] == 25
    assert len(rule["samples"]) == 20
    assert rule["samples_truncated"] is True
    assert len(set(rule["samples"])) == 20
    assert proc.returncode == 1

def test_samples_not_truncated_below_the_cap(run_case):
    proc, report = run_case("bad-cap", dataset="bad")
    assert all(rule["samples_truncated"] is False for rule in report["rules"])
    assert all(len(rule["samples"]) == rule["hits"] for rule in report["rules"])

def test_reconciliation_reports_the_mismatching_rule(run_case, tmp_path):
    expect = tmp_path / "expect-wrong.json"
    expect.write_text(json.dumps({"rules": {"Q05": 5}}), encoding="utf-8")
    proc, report = run_case("mismatch", dataset="bad", extra=["--expect", str(expect)])
    assert report["reconciliation"]["matched"] is False
    assert report["reconciliation"]["mismatches"] == ["Q05"]
    rows = {row["id"]: row for row in report["reconciliation"]["rows"]}
    assert rows["Q05"] == {"id": "Q05", "expected": 5, "actual": 1, "matched": False}
    assert proc.returncode == 1

def test_markdown_matches_json(run_case, tmp_path):
    proc, report = run_case("md", dataset="bad")
    markdown = (tmp_path / "report-md.md").read_text(encoding="utf-8")
    for rule in report["rules"]:
        assert "| " + rule["id"] + " |" in markdown
        assert str(rule["hits"]) in markdown
    assert "| 命中合计 | 23（blocker 11 / warning 12） |" in markdown

def test_json_report_schema(run_case):
    proc, report = run_case("fields", dataset="bad")
    for key in ("report_version", "label", "generated_at", "database", "readonly", "summary", "rules", "reconciliation"):
        assert key in report, key
    assert report["database"]["server_version"]
    for rule in report["rules"]:
        for key in ("id", "name", "level", "target", "fix", "sql_file", "hits", "samples", "samples_truncated", "error"):
            assert key in rule, (rule["id"], key)
        assert rule["fix"].strip()
        assert rule["error"] is None
        assert rule["name"].strip()
        assert rule["target"] in ("sop_instance", "sop_step_run")

pytestmark = pytest.mark.db
