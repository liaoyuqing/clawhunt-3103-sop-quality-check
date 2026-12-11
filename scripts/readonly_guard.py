#!/usr/bin/env python3
"""只读守卫证据：静态首词检查拦不住的 CTE 写语句，在运行时被计划校验与只读事务两层拒绝。

输出 docs/checks/readonly-guard.txt：
  1) 静态层：WITH ... DELETE 的首词是 WITH，is_read_only_sql() 会放行（说明只靠静态检查不够）；
  2) 计划层：EXPLAIN (FORMAT JSON) 的 Node Type 里出现 ModifyTable，execute_rule() 在执行前抛 ConfigError；
  3) 事务层：即使绕过计划校验直接执行该语句，服务端只读事务抛 ReadOnlySqlTransaction；
  4) 行数层：上述全过程前后，schema 下每张表的行数完全一致。

用法：
    SOP_DB_DSN="postgresql://..." python scripts/readonly_guard.py --schema t3103_guard
"""

import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

import check_sop_data_quality as checker  # noqa: E402
from fixtures.datasets import apply_dataset, drop_schema, reset_schema  # noqa: E402

CTE_WRITE_SQL = "WITH d AS (DELETE FROM sop_step_run RETURNING id) SELECT id FROM d"


def scrub(text):
    """把本机绝对路径换成仓库相对路径；连接串里的主机/库名/口令一律脱敏。"""
    for prefix in (str(ROOT) + "\\", str(ROOT) + "/", str(ROOT)):
        text = text.replace(prefix, "")
    text = re.sub(r"host=\S+ port=\d+ dbname=\S+", "host=<数据库主机> dbname=<数据库名>", text)
    text = re.sub(r"password=\S+", "password=***", text)
    return text.replace("\\", "/")


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读守卫反向用例证据")
    parser.add_argument("--dsn", default=os.environ.get("SOP_DB_DSN", ""), help="连接串；缺省读环境变量")
    parser.add_argument("--schema", default="t3103_guard", help="一次性 schema 名")
    parser.add_argument("--out", default="docs/checks/readonly-guard.txt", help="证据输出文件")
    args = parser.parse_args(argv)
    if not args.dsn:
        print("[config] 没有连接串：设置 SOP_DB_DSN 或传 --dsn", file=sys.stderr)
        return 2

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    rules = {rule["id"]: rule for rule in checker.load_rules(None)}
    sq = sqlite3.connect(":memory:")
    try:
        q08_sqlite = checker.rule_sql(sq, rules["Q08"])
        q08_params = checker.rule_params(sq)
    finally:
        sq.close()

    lines = [
        "# 只读守卫反向用例（由 scripts/readonly_guard.py 实跑生成）",
        "# 规则由运行时从 rules/*.sql 加载；静态检查只认首词 SELECT/WITH，下面的 CTE 写语句能绕过它。",
        "",
        "[1] 静态层：首词检查单独会放行",
        "sql=" + CTE_WRITE_SQL,
        "first_keyword=" + checker.first_keyword(CTE_WRITE_SQL)
        + " is_read_only_sql=" + str(checker.is_read_only_sql(CTE_WRITE_SQL)).lower(),
        "",
        "[2] 单位归一：Q08 两方言同义",
        "pg_sql=" + " ".join(rules["Q08"]["sql"].split()),
        "sqlite_sql=" + " ".join(q08_sqlite.split()),
        "sqlite_params=" + json.dumps(q08_params, sort_keys=True),
        "",
    ]

    reset_schema(args.dsn, args.schema)
    ok = True
    try:
        apply_dataset(args.dsn, args.schema, "bad")
        with checker.connect_session(checker.parse_dsn(args.dsn), args.schema) as conn:
            checker.enter_readonly(conn)
            tables = checker.schema_tables(conn)
            before = checker.table_counts(conn, tables)

            plan_rows = checker.execute(
                "EXPLAIN (FORMAT JSON) " + CTE_WRITE_SQL, conn, check_readonly=True
            )
            raw = plan_rows[0][0]
            plan = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            nodes = []
            checker.plan_node_types(plan, nodes)
            lines.append("[3] 计划层：EXPLAIN (FORMAT JSON) 的 Node Type")
            lines.append("nodes=" + ", ".join(nodes))
            lines.append("contains_ModifyTable=" + str("ModifyTable" in nodes).lower())
            ok = ok and "ModifyTable" in nodes

            rule = {
                "id": "Q99", "name": "CTE 写语句反例", "level": "warning", "target": "sop_step_run",
                "fix": "仅证据用例", "params": [], "sql": CTE_WRITE_SQL, "sql_file": "rules/Q99_test.sql",
            }
            rejected = None
            try:
                checker.execute_rule(conn, rule, 20, check_readonly=True)
            except checker.ConfigError as exc:
                rejected = str(exc).splitlines()[0]
            lines.append("[4] 产品路径：execute_rule() 在执行前拒绝")
            lines.append("rejected=" + str(rejected is not None).lower() + " message=" + str(rejected))
            ok = ok and rejected is not None and "ModifyTable" in str(rejected)

            tx_error = None
            try:
                checker.execute(CTE_WRITE_SQL, conn, check_readonly=True)
            except psycopg.errors.ReadOnlySqlTransaction as exc:
                tx_error = str(exc).strip().splitlines()[0]
            lines.append("[5] 事务层：绕过计划校验直写被服务端只读事务拒绝")
            lines.append("ReadOnlySqlTransaction=" + str(tx_error is not None).lower() + " message=" + str(tx_error))
            ok = ok and tx_error is not None

            after = checker.table_counts(conn, tables)
            deltas = {table: after[table] - before[table] for table in tables}
            lines.append("[6] 行数层：全过程前后逐表行数")
            for table in tables:
                lines.append(table + " before=" + str(before[table]) + " after=" + str(after[table]) + " delta=" + str(deltas[table]))
            unchanged = all(delta == 0 for delta in deltas.values())
            lines.append("unchanged=" + str(unchanged).lower())
            ok = ok and unchanged
    finally:
        drop_schema(args.dsn, args.schema)

    lines.append("")
    lines.append("guard=" + ("ok" if ok else "fail"))
    out_path.write_text(scrub("\n".join(lines)) + "\n", encoding="utf-8")
    print("[readonly-guard] " + str(out_path))
    print("[readonly-guard] guard=" + ("ok" if ok else "fail"))
    return checker.EXIT_OK if ok else checker.EXIT_BLOCKER


if __name__ == "__main__":
    sys.exit(main())