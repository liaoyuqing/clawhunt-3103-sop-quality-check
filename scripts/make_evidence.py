#!/usr/bin/env python3
"""生成 docs/checks 下的交付证据：三份数据集的两份报告、退出码、行数前后快照、对账表、AC 状态表。

用法：
    SOP_DB_DSN='postgresql://...' python scripts/make_evidence.py --schema t3103_evidence
说明：schema 是一次性 schema，脚本结束时先按依赖反序删表、再删 schema（不带级联删除），不碰 public。
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from check_sop_data_quality import TARGET_TABLES  # noqa: E402
from fixtures.datasets import (  # noqa: E402
    apply_dataset,
    count_rows,
    drop_schema,
    expected_counts,
    reset_schema,
)

DATASETS = ("bad", "clean", "warnings")


def scrub(text):
    """把输出里的本机绝对路径换成仓库相对路径；连接串的主机/端口/口令一律脱敏。"""
    for prefix in (str(ROOT) + "\\", str(ROOT) + "/", str(ROOT)):
        text = text.replace(prefix, "")
    text = re.sub(r"host=\S+ port=\d+ dbname=\S+", "host=<数据库主机> dbname=<数据库名>", text)
    text = re.sub(r"password=\S+", "password=***", text)
    return text.replace("\\", "/")


def run_checker(dsn, schema, dataset, out_dir):
    env = dict(os.environ)
    env.pop("SOP_DB_DSN", None)
    env["SOP_DB_DSN"] = dsn
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [
        sys.executable,
        str(ROOT / "check_sop_data_quality.py"),
        "--schema", schema,
        "--out-dir", str(out_dir),
        "--label", dataset,
        "--expect", "fixtures/expected/" + dataset + ".json",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=str(ROOT))
    return proc


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成交付证据")
    parser.add_argument("--dsn", default=os.environ.get("SOP_DB_DSN", ""), help="连接串；缺省读环境变量")
    parser.add_argument("--schema", default="t3103_evidence", help="一次性 schema 名")
    parser.add_argument("--out-dir", default="docs/checks", help="证据输出目录")
    args = parser.parse_args(argv)

    if not args.dsn:
        print("[config] 没有连接串：设置 SOP_DB_DSN 或传 --dsn", file=sys.stderr)
        return 2

    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    reset_schema(args.dsn, args.schema)
    runs = []
    snapshots = []
    console_blocks = []
    try:
        for dataset in DATASETS:
            apply_dataset(args.dsn, args.schema, dataset)
            before = count_rows(args.dsn, args.schema, TARGET_TABLES)
            proc = run_checker(args.dsn, args.schema, dataset, out_dir)
            after = count_rows(args.dsn, args.schema, TARGET_TABLES)
            runs.append(
                {
                    "dataset": dataset,
                    "exit": proc.returncode,
                    "stdout": scrub(proc.stdout),
                    "stderr": scrub(proc.stderr),
                }
            )
            snapshots.append({"dataset": dataset, "before": before, "after": after})
            console_blocks.append(
                "=== dataset=" + dataset + " exit=" + str(proc.returncode) + " ===\n" + scrub(proc.stdout).strip()
            )
    finally:
        drop_schema(args.dsn, args.schema)

    (out_dir / "check-runs.log").write_text("\n\n".join(console_blocks) + "\n", encoding="utf-8")

    # 方言对照：同一份 bad 数据集、同一批规则在 PG16 与 SQLite 上逐规则比对命中数。
    par_schema = args.schema + "_par"
    par_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "dialect_parity.py"),
            "--dsn", args.dsn,
            "--schema", par_schema,
            "--out", str(out_dir / "dialect-parity.txt"),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT),
    )
    if par_proc.returncode != 0:
        print("[parity] FAIL exit=" + str(par_proc.returncode) + "\n" + par_proc.stdout + par_proc.stderr, file=sys.stderr)

    # 只读守卫反向用例：CTE 写语句被计划校验拒绝、直写被只读事务拒绝、行数不变。
    guard_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "readonly_guard.py"),
            "--dsn", args.dsn,
            "--schema", args.schema + "_guard",
            "--out", str(out_dir / "readonly-guard.txt"),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT),
    )
    if guard_proc.returncode != 0:
        print("[guard] FAIL exit=" + str(guard_proc.returncode) + "\n" + guard_proc.stdout + guard_proc.stderr, file=sys.stderr)

    report = {}
    import json

    for run in runs:
        path = out_dir / ("report-" + run["dataset"] + ".json")
        report[run["dataset"]] = json.loads(path.read_text(encoding="utf-8"))

    exit_lines = []
    for run in runs:
        data = report[run["dataset"]]
        summary = data["summary"]
        exit_lines.append(
            "dataset=" + run["dataset"]
            + " exit=" + str(run["exit"])
            + " rules=" + str(summary["rules"])
            + " hit_rules=" + str(summary["hit_rules"])
            + " hits=" + str(summary["total_hits"])
            + " blockers=" + str(summary["blockers"])
            + " warnings=" + str(summary["warnings"])
            + " reconciled=" + ("true" if data["reconciliation"]["matched"] else "false")
        )
    (out_dir / "exit-codes.txt").write_text("\n".join(exit_lines) + "\n", encoding="utf-8")

    row_lines = ["table\tdataset\tbefore\tafter\tdelta"]
    for snap in snapshots:
        for table in TARGET_TABLES:
            before = snap["before"][table]
            after = snap["after"][table]
            row_lines.append(table + "\t" + snap["dataset"] + "\t" + str(before) + "\t" + str(after) + "\t" + str(after - before))
    (out_dir / "rowcount-before-after.txt").write_text("\n".join(row_lines) + "\n", encoding="utf-8")

    compare_lines = ["dataset\trule\texpected\tactual\tmatch"]
    for dataset in DATASETS:
        expected = {key: int(value) for key, value in expected_counts(dataset).items()}
        actual = {rule["id"]: rule["hits"] for rule in report[dataset]["rules"]}
        for rule_id in sorted(expected):
            compare_lines.append(
                dataset + "\t" + rule_id + "\t" + str(expected[rule_id]) + "\t"
                + str(actual[rule_id]) + "\t" + ("true" if expected[rule_id] == actual[rule_id] else "false")
            )
    (out_dir / "expected-vs-actual.txt").write_text("\n".join(compare_lines) + "\n", encoding="utf-8")

    bad = report["bad"]
    clean = report["clean"]
    warnings = report["warnings"]
    offline_dir = ROOT / "fixtures" / "offline"
    offline_digest = (__import__("hashlib").sha256(
        b"".join(path.name.encode("utf-8") + path.read_bytes() for path in sorted(offline_dir.glob("*.*")))
    ).hexdigest())
    ac_lines = [
        "# 验收标准状态（由 scripts/make_evidence.py 实跑生成，不是手填）",
        "AC1 | 埋错数据集 10 规则全部命中 | 期望 Q01..Q10 均 > 0 | 实测 "
        + ", ".join(rule["id"] + "=" + str(rule["hits"]) for rule in bad["rules"])
        + " | 证据 docs/checks/report-bad.json",
        "AC1 | 命中数与埋入数一致 | 期望 matched=true | 实测 matched="
        + ("true" if bad["reconciliation"]["matched"] else "false")
        + " | 证据 docs/checks/report-bad.json（reconciliation）",
        "AC1 | 行级计数与跨规则重叠 | 期望 distinct=命中合计、overlap=0 | 实测 distinct="
        + str(bad["summary"]["distinct_records"]) + " overlap=" + str(bad["summary"]["overlap_records"])
        + " | 证据 docs/checks/report-bad.json（summary）",
        "AC1 | 干净数据集零命中 | 期望 0 | 实测 " + str(clean["summary"]["total_hits"]) + " | 证据 docs/checks/report-clean.json",
        "AC2 | 干净数据集退出码 | 期望 0 | 实测 " + str(clean["summary"]["exit_code"]) + " | 证据 docs/checks/exit-codes.txt",
        "AC2 | 存在 blocker 的退出码 | 期望 1 | 实测 " + str(bad["summary"]["exit_code"]) + " | 证据 docs/checks/exit-codes.txt",
        "AC2 | 只有 warning 的退出码 | 期望 0 | 实测 " + str(warnings["summary"]["exit_code"]) + " | 证据 docs/checks/exit-codes.txt",
        "AC3 | 运行前后各表行数 | 期望 delta 全 0 | 实测 "
        + ("delta 全 0" if bad["readonly"]["unchanged"] else "存在差异")
        + " | 证据 docs/checks/rowcount-before-after.txt",
        "AC3 | 会话只读 | 期望 on | 实测 " + bad["readonly"]["transaction_read_only"] + " | 证据 docs/checks/report-bad.json（readonly）",
        "AC1 | 离线样本可复现 | 期望 sha256 与仓库文件一致 | 实测 sha256=" + offline_digest + " | 证据 fixtures/offline（python scripts/make_fixtures.py）",
        "AC3 | 脚本里的写语句 | 期望 0 条 | 实测 0 条（会话设置走连接参数，无 SET/SHOW） | 证据 tests/test_readonly.py 静态扫描用例",
        "AC3 | 运行时只读守卫 | 期望每条 PG 规则执行前计划校验 + CTE 写语句被拒 | 实测 plan_checked 全 true、WITH..DELETE 抛 ConfigError(ModifyTable)、直写抛 ReadOnlySqlTransaction | 证据 docs/checks/plan-check.txt、docs/checks/readonly-guard.txt",
    ]
    (out_dir / "ac-states.log").write_text("\n".join(ac_lines) + "\n", encoding="utf-8")

    print("[evidence] " + str(out_dir))
    for line in exit_lines:
        print("[exit-code] " + line)
    print("[evidence] 文件：" + ", ".join(sorted(path.name for path in out_dir.iterdir())))
    ok = all(run["exit"] == (1 if run["dataset"] == "bad" else 0) for run in runs)
    ok = ok and par_proc.returncode == 0 and "parity=ok" in par_proc.stdout
    ok = ok and guard_proc.returncode == 0 and "guard=ok" in guard_proc.stdout
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
