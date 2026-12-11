#!/usr/bin/env python3
"""证据脚本：EXPLAIN 只出计划不执行语句，运行前后各表行数必须完全一致。

用法：
    SOP_DB_DSN='postgresql://...' python scripts/plan_check.py --schema t3103_plan

输出 docs/checks/plan-check.txt：对 10 条规则逐条 EXPLAIN (FORMAT JSON)，记录每张表在
EXPLAIN 之前与之后的行数；delta 必须全为 0。脚本结束时按依赖反序删表、再删 schema。
"""

import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

from check_sop_data_quality import (  # noqa: E402
    TARGET_TABLES,
    enter_readonly,
    load_rules,
    rule_params,
    schema_tables,
    table_counts,
    verify_plan,
)
from fixtures.datasets import (  # noqa: E402
    apply_dataset,
    checked_schema_name,
    drop_schema,
    quote_ident,
    reset_schema,
)


def scrub(text):
    """把本机绝对路径换成仓库相对路径；连接串里的主机/库名/口令一律脱敏。"""
    for prefix in (str(ROOT) + "\\", str(ROOT) + "/", str(ROOT)):
        text = text.replace(prefix, "")
    text = re.sub(r"host=\S+ port=\d+ dbname=\S+", "host=<数据库主机> dbname=<数据库名>", text)
    text = re.sub(r"password=\S+", "password=***", text)
    return text.replace("\\", "/")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="--verify-plan 诊断路径：EXPLAIN (FORMAT JSON) 计划校验的行数前后证据"
    )
    parser.add_argument("--dsn", default=os.environ.get("SOP_DB_DSN", ""), help="连接串；缺省读环境变量")
    parser.add_argument("--schema", default="t3103_plan", help="一次性 schema 名")
    parser.add_argument("--out", default="docs/checks/plan-check.txt", help="证据输出文件")
    args = parser.parse_args(argv)

    if not args.dsn:
        print("[config] 没有连接串：设置 SOP_DB_DSN 或传 --dsn", file=sys.stderr)
        return 2

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    rules = load_rules(None)
    # schema 名先过白名单（只允许 ^[A-Za-z_][A-Za-z0-9_]*$），再拼进连接参数 options。
    checked_schema_name(args.schema)
    reset_schema(args.dsn, args.schema)
    lines = [
        "# 诊断开关 --verify-plan 的独立证据：EXPLAIN (FORMAT JSON) 只生成查询计划、不执行语句，",
        "# 按 Node Type 校验无写节点，下面每张表在计划前后行数必须一致；默认规则路径不执行 EXPLAIN。",
        "# 生成方式：python scripts/plan_check.py --schema <一次性 schema>",
        "",
        "rule\ttable\tbefore\tafter\tdelta",
    ]
    deltas = []
    try:
        apply_dataset(args.dsn, args.schema, "bad")
        options = (
            "-c search_path=" + quote_ident(args.schema)
            + " -c default_transaction_read_only=on -c statement_timeout=60000"
        )
        with psycopg.connect(args.dsn, autocommit=True, connect_timeout=15, options=options) as conn:
            enter_readonly(conn)
            tables = schema_tables(conn)
            for rule in rules:
                before = table_counts(conn, tables)
                verify_plan(conn, rule["sql"], rule_params(conn) if rule.get("params") else None)
                after = table_counts(conn, tables)
                for table in tables:
                    delta = after[table] - before[table]
                    deltas.append(delta)
                    lines.append(
                        rule["id"] + "\t" + table + "\t" + str(before[table]) + "\t"
                        + str(after[table]) + "\t" + str(delta)
                    )
    finally:
        drop_schema(args.dsn, args.schema)

    lines.append("")
    lines.append("rules=" + str(len(rules)) + " tables=" + str(len(TARGET_TABLES)) + " deltas_all_zero="
                 + ("true" if all(delta == 0 for delta in deltas) else "false"))
    out_path.write_text(scrub("\n".join(lines)) + "\n", encoding="utf-8")
    print("[plan-check] " + str(out_path))
    print("[plan-check] deltas_all_zero=" + ("true" if all(delta == 0 for delta in deltas) else "false"))
    return 0 if all(delta == 0 for delta in deltas) else 1


if __name__ == "__main__":
    sys.exit(main())
