#!/usr/bin/env python3
"""check_sop_data_quality.py

复盘取数前的 SOP 执行数据质量检查：10 条规则、Markdown + JSON 双报告、只读、退出码可接定时任务。

用法：
    python check_sop_data_quality.py --out-dir out --label bad
    python check_sop_data_quality.py --dsn "$SOP_DB_DSN" --format json --rules Q01,Q05

连接串由 --dsn 或环境变量 SOP_DB_DSN 提供（PostgreSQL DSN），口令另行通过 PGPASSWORD 或 .pgpass 提供。

数据库连接串只从环境变量 SOP_DB_DSN 或 --dsn 读取，不写进报告、日志与代码。
本脚本对数据库只发 SET（会话设置）与 SELECT，不写任何业务表。
"""

import argparse
import datetime
import json
import os
import sys
from pathlib import Path

import psycopg

BASE_DIR = Path(__file__).resolve().parent
RULES_DIR = BASE_DIR / "rules"
SAMPLE_LIMIT = 20
TARGET_TABLES = (
    "org",
    "site",
    "staff_account",
    "sop_template_version",
    "sop_instance",
    "sop_step_run",
)
LEVEL_ORDER = ("blocker", "warning")
EXIT_OK = 0
EXIT_BLOCKER = 1
EXIT_CONFIG = 2
REQUIRED_META = ("id", "name", "level", "target", "fix")


class ConfigError(Exception):
    """命令行、环境变量或规则文件不合法（退出码 2）。"""


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="SOP 执行数据质量检查（只读，输出 Markdown 与 JSON 报告）"
    )
    parser.add_argument("--dsn", default=None, help="数据库连接串；缺省读环境变量 SOP_DB_DSN")
    parser.add_argument("--schema", default=None, help="把检查限定在一个 schema（测试与演示用）")
    parser.add_argument("--out-dir", default="out", help="报告输出目录，默认 out")
    parser.add_argument("--label", default="run", help="报告文件名标签，默认产出 report-run.md 与 report-run.json")
    parser.add_argument("--rules", default=None, help="只跑指定规则，逗号分隔，例如 Q01,Q05")
    parser.add_argument("--format", default="both", choices=("md", "json", "both"), help="报告格式")
    parser.add_argument("--expect", default=None, help="期望命中数 JSON 文件，用于埋入数对账")
    parser.add_argument("--sample-limit", type=int, default=SAMPLE_LIMIT, help="每条规则输出的样例上限，默认 20")
    parser.add_argument("--strict", action="store_true", help="warning 也按失败处理（退出码 1）")
    parser.add_argument("--quiet", action="store_true", help="不打印逐条结果")
    return parser.parse_args(argv)


def parse_rule_file(path):
    """解析规则文件：开头的 -- key: value 是元数据，其余是 SELECT 语句。"""
    meta = {}
    body = []
    started = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not started and stripped.startswith("--"):
            text = stripped[2:].strip()
            if ":" in text:
                key, _, value = text.partition(":")
                meta[key.strip().lower()] = value.strip()
            continue
        if not stripped and not started:
            continue
        started = True
        body.append(raw)
    sql = chr(10).join(body).strip().rstrip(";").strip()
    return meta, sql


def load_rules(selected):
    rules = []
    wanted = None
    if selected:
        wanted = [item.strip().upper() for item in selected.split(",") if item.strip()]
    seen = set()
    for path in sorted(RULES_DIR.glob("*.sql")):
        meta, sql = parse_rule_file(path)
        missing = [key for key in REQUIRED_META if not meta.get(key)]
        if missing:
            raise ConfigError("规则文件 " + path.name + " 缺少元数据：" + ", ".join(missing))
        rule_id = meta["id"].upper()
        if rule_id != path.name.split("_", 1)[0].upper():
            raise ConfigError("规则 " + rule_id + " 与文件名前缀不一致：" + path.name)
        if meta["level"].lower() not in LEVEL_ORDER:
            raise ConfigError("规则 " + rule_id + " 的级别非法：" + meta["level"])
        if not sql:
            raise ConfigError("规则 " + rule_id + " 没有 SQL 主体")
        first_token = sql.split(None, 1)[0].upper()
        if first_token not in ("SELECT", "WITH"):
            raise ConfigError("规则 " + rule_id + " 不是只读查询，首词是 " + first_token)
        if rule_id in seen:
            raise ConfigError("规则编号重复：" + rule_id)
        seen.add(rule_id)
        if wanted is not None and rule_id not in wanted:
            continue
        rules.append(
            {
                "id": rule_id,
                "name": meta["name"],
                "level": meta["level"].lower(),
                "target": meta["target"],
                "fix": meta["fix"],
                "sql": sql,
                "sql_file": "rules/" + path.name,
            }
        )
    if wanted is not None:
        unknown = [item for item in wanted if item not in set(rule["id"] for rule in rules)]
        if unknown:
            raise ConfigError("未知规则编号：" + ", ".join(unknown))
    if not rules:
        raise ConfigError("没有可执行的规则文件：" + str(RULES_DIR))
    return rules


def quote_ident(name):
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
    if not name or len(name) > 63 or not name[0].isalpha() or name[0] == "_":
        raise ConfigError("schema 名不合法：" + str(name))
    for ch in name:
        if ch not in allowed:
            raise ConfigError("schema 名不合法：" + str(name))
    return chr(34) + name + chr(34)


def resolve_dsn(cli_dsn):
    if cli_dsn:
        return cli_dsn, "命令行 --dsn"
    env_dsn = os.environ.get("SOP_DB_DSN", "").strip()
    if env_dsn:
        return env_dsn, "环境变量 SOP_DB_DSN"
    raise ConfigError("没有数据库连接串：请设置环境变量 SOP_DB_DSN 或传 --dsn")


def connect_readonly(dsn, schema):
    conn = psycopg.connect(dsn, autocommit=True, connect_timeout=15)
    with conn.cursor() as cur:
        cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        cur.execute("SET statement_timeout = 60000")
        if schema:
            cur.execute("SET search_path TO " + quote_ident(schema))
        cur.execute("SHOW transaction_read_only")
        flag = cur.fetchone()[0]
    return conn, flag


def server_version(conn):
    with conn.cursor() as cur:
        cur.execute("SHOW server_version")
        return cur.fetchone()[0]


def table_counts(conn):
    counts = {}
    for table in TARGET_TABLES:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM " + table)
                counts[table] = cur.fetchone()[0]
        except Exception:
            counts[table] = None
    return counts


def execute_rule(conn, rule, sample_limit):
    counted = "SELECT count(*) FROM (" + rule["sql"] + ") AS hit_rows"
    sampled = (
        "SELECT record_id FROM (" + rule["sql"] + ") AS hit_rows "
        "ORDER BY record_id LIMIT " + str(int(sample_limit))
    )
    with conn.cursor() as cur:
        cur.execute(counted)
        total = cur.fetchone()[0]
        cur.execute(sampled)
        samples = [row[0] for row in cur.fetchall()]
    return total, samples


def run_all_rules(conn, rules, sample_limit):
    results = []
    errors = []
    conn.autocommit = False
    try:
        with conn.transaction():
            for rule in rules:
                entry = {
                    "id": rule["id"],
                    "name": rule["name"],
                    "level": rule["level"],
                    "target": rule["target"],
                    "fix": rule["fix"],
                    "sql_file": rule["sql_file"],
                    "hits": 0,
                    "samples": [],
                    "samples_truncated": False,
                    "error": None,
                }
                try:
                    with conn.transaction():
                        total, samples = execute_rule(conn, rule, sample_limit)
                    entry["hits"] = total
                    entry["samples"] = samples
                    entry["samples_truncated"] = total > len(samples)
                except Exception as exc:
                    entry["error"] = type(exc).__name__ + ": " + str(exc)
                    errors.append({"rule": rule["id"], "error": entry["error"]})
                results.append(entry)
    finally:
        conn.autocommit = True
    return results, errors


def summarize(results):
    blockers = sum(entry["hits"] for entry in results if entry["level"] == "blocker")
    warnings = sum(entry["hits"] for entry in results if entry["level"] == "warning")
    return {
        "rules": len(results),
        "hit_rules": sum(1 for entry in results if entry["hits"] > 0),
        "total_hits": blockers + warnings,
        "blockers": blockers,
        "warnings": warnings,
    }


def decide_exit_code(summary, errors, strict):
    if errors:
        return EXIT_CONFIG
    if summary["blockers"] > 0:
        return EXIT_BLOCKER
    if strict and summary["warnings"] > 0:
        return EXIT_BLOCKER
    return EXIT_OK


def reconcile(expect_path, results):
    if not expect_path:
        return None
    path = Path(expect_path)
    if not path.exists():
        raise ConfigError("期望命中数文件不存在：" + str(expect_path))
    raw = json.loads(path.read_text(encoding="utf-8"))
    expected = raw.get("rules", raw) if isinstance(raw, dict) else {}
    expected = {str(key).upper(): int(value) for key, value in expected.items()}
    rows = []
    mismatches = []
    for entry in results:
        want = expected.get(entry["id"])
        if want is None:
            continue
        ok = want == entry["hits"]
        rows.append({"id": entry["id"], "expected": want, "actual": entry["hits"], "matched": ok})
        if not ok:
            mismatches.append(entry["id"])
    return {
        "expected_file": str(expect_path).replace(chr(92), "/"),
        "rows": rows,
        "mismatches": mismatches,
        "matched": not mismatches,
    }


def render_markdown(context):
    summary = context["summary"]
    readonly = context["readonly"]
    lines = []
    lines.append("# SOP 执行数据质量检查报告")
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("| --- | --- |")
    lines.append("| 报告标签 | " + context["label"] + " |")
    lines.append("| 生成时间 | " + context["generated_at"] + " |")
    lines.append("| 数据库 | PostgreSQL " + context["database"]["server_version"] + " |")
    lines.append("| 模式 | " + (context["database"]["schema"] or "连接串默认") + " |")
    lines.append("| 只读事务 | " + readonly["transaction_read_only"] + " |")
    lines.append("| 规则数 / 命中规则数 | " + str(summary["rules"]) + " / " + str(summary["hit_rules"]) + " |")
    lines.append(
        "| 命中合计 | "
        + str(summary["total_hits"])
        + "（blocker "
        + str(summary["blockers"])
        + " / warning "
        + str(summary["warnings"])
        + "） |"
    )
    lines.append("| 退出码 | " + str(summary["exit_code"]) + " |")
    lines.append("| 连接串来源 | " + context["dsn_source"] + "（连接串不写入报告） |")
    lines.append("")
    lines.append("## 汇总")
    lines.append("")
    lines.append("| 规则 | 名称 | 级别 | 命中数 | 样例数 | 样例记录 ID（最多 3 条） |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for entry in context["rules"]:
        sample_text = "、".join(entry["samples"][:3]) if entry["samples"] else "—"
        lines.append(
            "| "
            + entry["id"]
            + " | "
            + entry["name"]
            + " | "
            + entry["level"]
            + " | "
            + str(entry["hits"])
            + " | "
            + str(len(entry["samples"]))
            + " | "
            + sample_text
            + " |"
        )
    lines.append("")
    lines.append("## 逐条明细")
    for entry in context["rules"]:
        lines.append("")
        lines.append("### " + entry["id"] + " · " + entry["name"])
        lines.append("")
        lines.append("- 级别：" + entry["level"])
        lines.append("- 命中数：" + str(entry["hits"]))
        lines.append("- 检查对象：" + entry["target"])
        lines.append("- 规则 SQL：`" + entry["sql_file"] + "`")
        lines.append("- 修复建议：" + entry["fix"])
        if entry["error"]:
            lines.append("- 执行错误：" + entry["error"])
        if entry["samples"]:
            lines.append("- 样例记录 ID（上限 20 条，按 ID 排序）：" + "、".join(entry["samples"]))
            if entry["samples_truncated"]:
                lines.append("- 说明：命中 " + str(entry["hits"]) + " 条，样例只保留前 20 条")
        else:
            lines.append("- 样例记录 ID：无")
    lines.append("")
    lines.append("## 只读核对（运行前后行数）")
    lines.append("")
    lines.append("| 表 | 运行前 | 运行后 | 是否一致 |")
    lines.append("| --- | --- | --- | --- |")
    for table, info in readonly["tables"].items():
        lines.append(
            "| "
            + table
            + " | "
            + ("—" if info["before"] is None else str(info["before"]))
            + " | "
            + ("—" if info["after"] is None else str(info["after"]))
            + " | "
            + ("是" if info["unchanged"] else "否")
            + " |"
        )
    lines.append("")
    lines.append("全部目标表行数一致：" + ("是" if readonly["unchanged"] else "否"))
    if context["reconciliation"]:
        rec = context["reconciliation"]
        lines.append("")
        lines.append("## 埋入数与命中数对账")
        lines.append("")
        lines.append("| 规则 | 期望命中 | 实测命中 | 结果 |")
        lines.append("| --- | --- | --- | --- |")
        for row in rec["rows"]:
            lines.append(
                "| "
                + row["id"]
                + " | "
                + str(row["expected"])
                + " | "
                + str(row["actual"])
                + " | "
                + ("一致" if row["matched"] else "不一致")
                + " |"
            )
        lines.append("")
        lines.append("结论：" + ("全部一致" if rec["matched"] else "不一致：" + "、".join(rec["mismatches"])))
    return chr(10).join(lines) + chr(10)


def build_report(args, dsn_source, version, txn_flag, before, after, results, errors, summary, exit_code):
    tables = {}
    for table in TARGET_TABLES:
        old = before.get(table)
        new = after.get(table)
        tables[table] = {"before": old, "after": new, "unchanged": old == new}
    unchanged = all(item["unchanged"] for item in tables.values())
    reconciliation = reconcile(args.expect, results) if args.expect else None
    return {
        "report_version": "1.0",
        "label": args.label,
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "database": {"server_version": version, "schema": args.schema},
        "dsn_source": dsn_source,
        "readonly": {
            "transaction_read_only": txn_flag,
            "tables": tables,
            "unchanged": unchanged,
        },
        "summary": dict(summary, exit_code=exit_code),
        "rules": results,
        "reconciliation": reconciliation,
        "errors": errors,
    }


def write_reports(args, report):
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    if args.format in ("md", "both"):
        path = out_dir / ("report-" + args.label + ".md")
        path.write_text(render_markdown(report), encoding="utf-8")
        written.append(str(path))
    if args.format in ("json", "both"):
        path = out_dir / ("report-" + args.label + ".json")
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + chr(10), encoding="utf-8")
        written.append(str(path))
    return written


def print_console(report, written, quiet):
    if not quiet:
        for entry in report["rules"]:
            flag = "ERR" if entry["error"] else ("HIT" if entry["hits"] else "ok ")
            print(
                "[" + entry["id"] + "] "
                + entry["level"].ljust(7)
                + " hits=" + str(entry["hits"]).ljust(4)
                + " samples=" + str(len(entry["samples"])).ljust(3)
                + " " + flag
            )
    summary = report["summary"]
    print(
        "[summary] rules=" + str(summary["rules"])
        + " hit_rules=" + str(summary["hit_rules"])
        + " hits=" + str(summary["total_hits"])
        + " blockers=" + str(summary["blockers"])
        + " warnings=" + str(summary["warnings"])
    )
    if report["reconciliation"] is not None:
        rec = report["reconciliation"]
        print("[reconcile] matched=" + ("true" if rec["matched"] else "false") + " file=" + rec["expected_file"])
    for path in written:
        print("[report] " + path)
    print("[exit] " + str(summary["exit_code"]))


def main(argv=None):
    args = parse_args(argv)
    try:
        rules = load_rules(args.rules)
        dsn, dsn_source = resolve_dsn(args.dsn)
        if args.schema:
            quote_ident(args.schema)
    except ConfigError as exc:
        print("[config] " + str(exc), file=sys.stderr)
        return EXIT_CONFIG
    try:
        conn, txn_flag = connect_readonly(dsn, args.schema)
    except Exception as exc:
        print("[connect] 数据库连接失败：" + type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        return EXIT_CONFIG
    try:
        version = server_version(conn)
        before = table_counts(conn)
        results, errors = run_all_rules(conn, rules, args.sample_limit)
        after = table_counts(conn)
    finally:
        conn.close()
    summary = summarize(results)
    exit_code = decide_exit_code(summary, errors, args.strict)
    report = build_report(args, dsn_source, version, txn_flag, before, after, results, errors, summary, exit_code)
    written = write_reports(args, report)
    print_console(report, written, args.quiet)
    if errors:
        for item in errors:
            print("[rule-error] " + item["rule"] + " " + item["error"], file=sys.stderr)
        return EXIT_CONFIG
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
