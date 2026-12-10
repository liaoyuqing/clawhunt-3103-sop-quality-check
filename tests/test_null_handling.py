"""边界：NULL 与空串、软删除、取消态不能被规则误判为命中。"""

import pytest

from fixtures.datasets import (
    base_ids,
    base_instances,
    insert_instance,
    insert_step,
    mk_instance,
    mk_step,
    ts,
    uid,
)

def _only_rule(report):
    assert report is not None, "检查脚本没有产出 JSON 报告（多为连接失败或进程被中止）"
    assert len(report["rules"]) == 1
    return report["rules"][0]

def test_q01_null_finished_is_not_a_reversed_step(run_case, dsn, schema):
    run_case("null-q01-load", dataset="clean")
    inst = base_instances()[uid("base-i3")]
    insert_step(dsn, schema, mk_step(inst, "null-q01-a", "completed", "null_a", uid("staff-1"), ts(2026, 10, 21, 10), None))
    insert_step(dsn, schema, mk_step(inst, "null-q01-b", "completed", "null_b", uid("staff-1"), ts(2026, 10, 21, 12), ts(2026, 10, 21, 11)))
    rule = _only_rule(run_case("null-q01", extra=["--rules", "Q01"])[1])
    assert rule["hits"] == 1
    assert rule["samples"] == [uid("null-q01-b")]

def test_q02_only_counts_completed_instances(run_case, dsn, schema):
    run_case("null-q02-load", dataset="clean")
    ids = base_ids()
    insert_instance(dsn, schema, mk_instance("null-q02-open", ids["org"], ids["site"], "in_progress", ts(2026, 10, 30), ts(2026, 10, 30, 10)))
    rule = _only_rule(run_case("null-q02-a", extra=["--rules", "Q02"])[1])
    assert rule["hits"] == 0
    insert_instance(dsn, schema, mk_instance("null-q02-done", ids["org"], ids["site"], "completed", ts(2026, 10, 30), ts(2026, 10, 30, 10)))
    rule = _only_rule(run_case("null-q02-b", extra=["--rules", "Q02"])[1])
    assert rule["hits"] == 1
    assert rule["samples"] == [uid("null-q02-done")]

def test_q03_counts_null_and_blank_reasons_but_not_a_real_one(run_case, dsn, schema):
    run_case("null-q03-load", dataset="clean")
    inst = base_instances()[uid("base-i3")]
    due = ts(2026, 10, 24)
    insert_step(dsn, schema, mk_step(inst, "null-q03-a", "skipped", "null_a", None, None, None, due, None, None))
    insert_step(dsn, schema, mk_step(inst, "null-q03-b", "skipped", "null_b", None, None, None, due, "", None))
    insert_step(dsn, schema, mk_step(inst, "null-q03-c", "skipped", "null_c", None, None, None, due, None, "   "))
    insert_step(dsn, schema, mk_step(inst, "null-q03-d", "skipped", "null_d", None, None, None, due, "OUT_OF_SCOPE", "门店装修"))
    insert_step(dsn, schema, mk_step(inst, "null-q03-e", "completed", "null_e", uid("staff-1"), ts(2026, 10, 21, 10), ts(2026, 10, 21, 11)))
    rule = _only_rule(run_case("null-q03", extra=["--rules", "Q03"])[1])
    assert rule["hits"] == 3
    assert set(rule["samples"]) == {uid("null-q03-a"), uid("null-q03-b"), uid("null-q03-c")}

def test_q04_ignores_cancelled_and_soft_deleted_rows(run_case, dsn, schema):
    run_case("null-q04-load", dataset="clean")
    inst = base_instances()[uid("base-i1")]
    staff = uid("staff-1")
    insert_step(dsn, schema, mk_step(inst, "null-q04-a", "completed", "checkin", staff, ts(2026, 10, 6, 10), ts(2026, 10, 6, 12)))
    insert_step(dsn, schema, mk_step(inst, "null-q04-b", "cancelled", "checkin", staff, None, None, None, None, None))
    insert_step(dsn, schema, mk_step(inst, "null-q04-c", "completed", "checkin", staff, ts(2026, 10, 6, 10), ts(2026, 10, 6, 12), None, None, None, ts(2026, 11, 1)))
    rule = _only_rule(run_case("null-q04", extra=["--rules", "Q04"])[1])
    assert rule["hits"] == 2
    assert set(rule["samples"]) == {uid("base-s1"), uid("null-q04-a")}

def test_q05_ignores_soft_deleted_pending_rows(run_case, dsn, schema):
    run_case("null-q05-load", dataset="clean")
    inst = base_instances()[uid("base-i2")]
    insert_step(dsn, schema, mk_step(inst, "null-q05-soft", "pending", "null_soft", uid("staff-1"), None, None, ts(2026, 10, 16), None, None, ts(2026, 11, 1)))
    rule = _only_rule(run_case("null-q05-a", extra=["--rules", "Q05"])[1])
    assert rule["hits"] == 0
    insert_step(dsn, schema, mk_step(inst, "null-q05-live", "pending", "null_live", uid("staff-1"), None, None, ts(2026, 10, 16)))
    rule = _only_rule(run_case("null-q05-b", extra=["--rules", "Q05"])[1])
    assert rule["hits"] == 1
    assert rule["samples"] == [inst["id"]]

def test_q06_null_due_at_is_not_before_instance_creation(run_case, dsn, schema):
    run_case("null-q06-load", dataset="clean")
    inst = base_instances()[uid("base-i3")]
    insert_step(dsn, schema, mk_step(inst, "null-q06-a", "pending", "null_a", uid("staff-1"), None, None, None))
    insert_step(dsn, schema, mk_step(inst, "null-q06-b", "pending", "null_b", uid("staff-1"), None, None, ts(2026, 10, 1)))
    rule = _only_rule(run_case("null-q06", extra=["--rules", "Q06"])[1])
    assert rule["hits"] == 1
    assert rule["samples"] == [uid("null-q06-b")]

def test_q08_open_step_is_not_a_30_day_step(run_case, dsn, schema):
    run_case("null-q08-load", dataset="clean")
    inst = base_instances()[uid("base-i3")]
    insert_step(dsn, schema, mk_step(inst, "null-q08-a", "completed", "null_a", uid("staff-1"), ts(2026, 9, 1, 9), None))
    insert_step(dsn, schema, mk_step(inst, "null-q08-b", "completed", "null_b", uid("staff-1"), ts(2026, 9, 1, 9), ts(2026, 11, 15, 9)))
    rule = _only_rule(run_case("null-q08", extra=["--rules", "Q08"])[1])
    assert rule["hits"] == 1
    assert rule["samples"] == [uid("null-q08-b")]

def test_q09_null_version_is_not_a_valid_version(run_case, dsn, schema):
    run_case("null-q09-load", dataset="clean")
    ids = base_ids()
    insert_instance(dsn, schema, mk_instance("null-q09-a", ids["org"], ids["site"], "completed", ts(2026, 10, 28), ts(2026, 10, 28, 10), ts(2026, 10, 29, 17), None))
    rule = _only_rule(run_case("null-q09", extra=["--rules", "Q09"])[1])
    assert rule["hits"] == 1
    assert rule["samples"] == [uid("null-q09-a")]

def test_q10_null_site_is_flagged_and_matching_site_is_not(run_case, dsn, schema):
    run_case("null-q10-load", dataset="clean")
    ids = base_ids()
    insert_instance(
        dsn,
        schema,
        mk_instance("null-q10-a", ids["org"], ids["site_other"], "completed", ts(2026, 10, 28), ts(2026, 10, 28, 10), ts(2026, 10, 29, 17)),
    )
    rule = _only_rule(run_case("null-q10", extra=["--rules", "Q10"])[1])
    assert rule["hits"] == 1
    assert rule["samples"] == [uid("null-q10-a")]

pytestmark = pytest.mark.db
