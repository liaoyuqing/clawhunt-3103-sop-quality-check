#!/usr/bin/env python
"""方言对照证据：同一份 bad 数据集、同一批规则，在 PG16 与 SQLite 上逐条比对命中数。

时间减法在规则 SQL 内显式归一：Q08 用 EXTRACT(EPOCH FROM (finished_at - started_at)) > :window，
两方言都得到"整数秒 vs 整数秒"的比较；PG 侧把 :window 绑成整数秒、:cutoff 绑成 timestamptz，
SQLite 侧同样绑整数秒/epoch。SQLite 只有 Q08 一处已声明改写（SQLITE_SQL_REWRITES）：
SQLite 没有 EXTRACT，去掉 EXTRACT(EPOCH FROM ...) 包装后减法结果本身就是秒数差，
单位与判定与 PG 完全同义；改写片段缺失会直接报错而不是静默换语义。

用法：
  python scripts/dialect_parity.py --dsn postgresql://... [--schema t3103_par18] [--out docs/checks/dialect-parity.txt]
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import check_sop_data_quality as checker  # noqa: E402
import fixtures.datasets as datasets  # noqa: E402

RULE_IDS = ("Q01", "Q02", "Q03", "Q04", "Q05", "Q06", "Q07", "Q08", "Q09", "Q10")


def _cell(value):
    """SQLite 没有 timestamptz：时间列写成 Unix 秒整数，与 PG 侧 EXTRACT(EPOCH ...) 的秒数同义。"""
    if isinstance(value, datetime.datetime):
        return int(value.timestamp())
    return value


def sqlite_conn():
    """把与 PG 完全相同的 build_bad() 行灌进 SQLite 内存库：同一数据集、同一批规则。"""
    rows = datasets.build_bad()
    schema_sql = (ROOT / "fixtures" / "offline" / "bad.sql").read_text(encoding="utf-8")
    schema_only = schema_sql[: schema_sql.index("INSERT INTO")]
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema_only)
    plan = (
        ("org", ("id", "name")),
        ("site", ("id", "org_id", "name")),
        ("staff_account", ("id", "org_id", "display_name", "status", "disabled_at")),
        ("sop_template_version", ("id", "org_id", "template_key", "version_no", "published_at", "deleted_at")),
        ("sop_instance", ("id", "org_id", "site_id", "template_key", "version_no", "status",
                          "created_at", "started_at", "finished_at", "deleted_at")),
        ("sop_step_run", ("id", "instance_id", "org_id", "site_id", "step_key", "status", "assignee_id",
                          "started_at", "finished_at", "due_at", "skip_reason_code", "skip_reason_text",
                          "created_at", "deleted_at")),
    )
    for table, columns in plan:
        values = []
        for row in rows[table]:
            if isinstance(row, dict):
                values.append(tuple(_cell(row[column]) for column in columns))
            else:
                assert len(row) == len(columns), (table, len(row), len(columns))
                values.append(tuple(_cell(value) for value in row))
        if values:
            conn.executemany(
                "INSERT INTO " + table + " (" + ", ".join(columns) + ") VALUES ("
                + ", ".join("?" for _ in columns) + ")",
                values,
            )
    return conn

def run_rules(conn, rules, check_readonly, now):
    counts, samples = {}, {}
    for rule in rules:
        hits, ids = checker.execute_rule(conn, rule, checker.SAMPLE_LIMIT_MAX, check_readonly=check_readonly, now=now)
        counts[rule["id"]] = hits
        samples[rule["id"]] = sorted(str(value) for value in ids)
    return counts, samples


def main(argv=None):
    parser = argparse.ArgumentParser(description="PG16 与 SQLite 逐规则命中数对照")
    parser.add_argument("--dsn", default=os.environ.get("SOP_DB_DSN"), help="PG16 连接串，默认读 SOP_DB_DSN")
    parser.add_argument("--schema", default="t3103_par18", help="临时 schema 名，脚本自行建/清")
    parser.add_argument("--out", default=None, help="把对照表写进文件（同时打印）")
    args = parser.parse_args(argv)
    if not args.dsn:
        print("缺少 --dsn 或 SOP_DB_DSN", file=sys.stderr)
        return checker.EXIT_CONFIG

    rules = [rule for rule in checker.load_rules(None) if rule["id"] in RULE_IDS]
    if [rule["id"] for rule in rules] != list(RULE_IDS):
        print("规则文件缺失 Q01–Q10", file=sys.stderr)
        return checker.EXIT_CONFIG

    datasets.reset_schema(args.dsn, args.schema)
    datasets.apply_dataset(args.dsn, args.schema, "bad")
    params = checker.parse_dsn(args.dsn)
    lines = [
        "# 方言对照：同一份 bad 数据集、同一批规则，PG16 与 SQLite 逐规则比对",
        "# Q08 在 SQL 内用 EXTRACT(EPOCH ...) 归一成整数秒；SQLite 仅此一处声明式改写，单位与判定同义",
    ]
    ok = True
    now = datetime.datetime.now(datetime.timezone.utc)
    with checker.connect_session(params, args.schema) as pg:
        checker.enter_readonly(pg)
        pg_counts, pg_samples = run_rules(pg, rules, True, now)
    sq = sqlite_conn()
    try:
        sq_counts, sq_samples = run_rules(sq, rules, False, now)
    finally:
        sq.close()
    for rule_id in RULE_IDS:
        same_count = pg_counts[rule_id] == sq_counts[rule_id]
        same_samples = pg_samples[rule_id] == sq_samples[rule_id]
        ok = ok and same_count and same_samples
        lines.append(
            rule_id + " pg=" + str(pg_counts[rule_id]) + " sqlite=" + str(sq_counts[rule_id])
            + " samples_match=" + ("true" if same_samples else "false")
            + " " + ("PASS" if same_count and same_samples else "FAIL")
        )
    total_pg, total_sq = sum(pg_counts.values()), sum(sq_counts.values())
    lines.append("total pg=" + str(total_pg) + " sqlite=" + str(total_sq) + " " + ("PASS" if total_pg == total_sq else "FAIL"))
    lines.append("parity=" + ("ok" if ok else "mismatch") + " rules=" + str(len(RULE_IDS)))
    text = "\n".join(lines) + "\n"
    print(text, end="")
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    datasets.drop_schema(args.dsn, args.schema)
    return checker.EXIT_OK if ok else checker.EXIT_BLOCKER


if __name__ == "__main__":
    sys.exit(main())