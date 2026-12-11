"""AC2：干净数据集退出码 0，存在 blocker 退出码 1；配置错误退出码 2。"""

import pytest

def test_clean_dataset_exits_zero(run_case):
    proc, report = run_case("exit-clean", dataset="clean")
    assert proc.returncode == 0
    assert report["summary"]["exit_code"] == 0
    assert report["summary"]["blockers"] == 0

def test_blocker_dataset_exits_one(run_case):
    proc, report = run_case("exit-bad", dataset="bad")
    assert proc.returncode == 1
    assert report["summary"]["exit_code"] == 1
    assert report["summary"]["blockers"] > 0
    assert "[exit] 1" in proc.stdout

def test_warning_only_dataset_exits_zero(run_case):
    proc, report = run_case("exit-warn", dataset="warnings")
    assert proc.returncode == 0
    assert report["summary"]["warnings"] == 2
    assert report["summary"]["blockers"] == 0
    assert report["summary"]["exit_code"] == 0

def test_strict_mode_promotes_warnings_to_failure(run_case):
    proc, report = run_case("exit-strict", dataset="warnings", extra=["--strict"])
    assert proc.returncode == 1
    assert report["summary"]["exit_code"] == 1
    assert report["summary"]["blockers"] == 0
    assert report["summary"]["warnings"] == 2

def test_restricting_rules_restricts_the_exit_code(run_case):
    proc, report = run_case("exit-only-warning", dataset="bad", extra=["--rules", "Q03"])
    assert [rule["id"] for rule in report["rules"]] == ["Q03"]
    assert report["summary"]["total_hits"] == 4
    assert report["summary"]["blockers"] == 0
    assert proc.returncode == 0

def test_restricting_to_a_blocker_rule_exits_one(run_case):
    proc, report = run_case("exit-only-blocker", dataset="bad", extra=["--rules", "Q01"])
    assert [rule["id"] for rule in report["rules"]] == ["Q01"]
    assert report["summary"]["total_hits"] == 3
    assert report["summary"]["blockers"] == 3
    assert proc.returncode == 1

def test_multiple_rule_ids_are_selected_in_file_order(run_case):
    proc, report = run_case("exit-multi", dataset="bad", extra=["--rules", "Q08,Q01,Q05"])
    assert [rule["id"] for rule in report["rules"]] == ["Q01", "Q05", "Q08"]
    assert report["summary"]["total_hits"] == 3 + 1 + 3
    assert proc.returncode == 1

def test_missing_dsn_exits_two_with_config_message(run_case):
    proc, report = run_case("exit-no-dsn", dataset="clean", dsn_mode="none")
    assert proc.returncode == 2
    assert "[config]" in proc.stderr
    assert "SOP_DB_DSN" in proc.stderr
    assert report is None

def test_unreachable_database_exits_two(run_case):
    proc, report = run_case(
        "exit-bad-dsn",
        dataset=None,
        dsn_mode="cli",
        dsn_override="host=no-such-db.invalid port=5432 user=u dbname=d",
    )
    assert proc.returncode == 2
    assert "[connect]" in proc.stderr
    assert report is None

def test_unknown_rule_id_exits_two(run_case):
    proc, report = run_case("exit-unknown-rule", dataset="clean", extra=["--rules", "Q99"])
    assert proc.returncode == 2
    assert "Q99" in proc.stderr
    assert report is None

def test_invalid_schema_name_exits_two(run_case):
    proc, report = run_case(
        "exit-bad-schema",
        dataset=None,
        schema_arg=False,
        extra=["--schema", "bad-schema; DROP"],
    )
    assert proc.returncode == 2
    assert "[config]" in proc.stderr
    assert report is None

def test_privilege_failure_exits_three_inside_readonly(run_case):
    """空 schema 缺目标表：会话已是只读事务，权限自检在事务内失败 → 退 3，且一条规则都没跑。

    只读优先：enter_readonly() 在 check_privileges() 之前，权限查询本身也跑在
    transaction_read_only=on 的事务里，因此自检不可能产生副作用。

    回归：Windows 下 stderr 重定向到文件时默认按 cp936 编码写字节；conftest 固定
    PYTHONIOENCODING=utf-8 后，这里的“目标表不存在”中文断言才能稳定读到。
    """
    proc, report = run_case("exit-privilege", dataset=None)
    assert proc.returncode == 3
    assert "[readonly] transaction_read_only=on" in proc.stdout
    assert "[privilege]" in proc.stdout
    assert "目标表不存在" in proc.stderr
    assert "[Q01]" not in proc.stdout
    assert "[summary]" not in proc.stdout
    assert report is None

def test_format_json_writes_only_the_json_report(run_case, tmp_path):
    proc, report = run_case("fmt-json", dataset="clean", extra=["--format", "json"])
    assert (tmp_path / "report-fmt-json.json").exists()
    assert not (tmp_path / "report-fmt-json.md").exists()
    assert report is not None
    assert proc.returncode == 0

def test_format_md_writes_only_the_markdown_report(run_case, tmp_path):
    proc, report = run_case("fmt-md", dataset="clean", extra=["--format", "md"], expect_report=False)
    assert (tmp_path / "report-fmt-md.md").exists()
    assert not (tmp_path / "report-fmt-md.json").exists()
    assert report is None
    assert proc.returncode == 0

def test_report_exit_code_matches_the_process_exit_code(run_case):
    for label, dataset in (("ec-clean", "clean"), ("ec-bad", "bad"), ("ec-warn", "warnings")):
        proc, report = run_case(label, dataset=dataset)
        assert report["summary"]["exit_code"] == proc.returncode, label

pytestmark = pytest.mark.db
