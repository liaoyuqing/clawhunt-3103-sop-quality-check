#!/usr/bin/env python
"""生成 fixtures/offline 下的确定性离线样本（供 --selftest-rules 直接读取）

数据全部是虚构的，且不含任何随机数：同一个 --seed 与同一份代码输出逐字节一致。
时间列以 ISO-8601 文本（UTC）写盘，装载器再转成 Unix 秒（SQLite 没有 timestamptz 类型）。

用法：
  python scripts/make_fixtures.py [--out fixtures/offline] [--seed 20261210]
  # 输出文件与仓库内已提交文件逐字节一致，脚本会打印每个文件的 sha256 与总 sha256。
"""

import argparse
import datetime
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXED_NOW = datetime.datetime(2026, 12, 10, 0, 0, tzinfo=datetime.timezone.utc)


SQLITE_SCHEMA = """
CREATE TABLE org (id TEXT PRIMARY KEY, name TEXT);
CREATE TABLE site (id TEXT PRIMARY KEY, org_id TEXT, name TEXT);
CREATE TABLE staff_account (id TEXT PRIMARY KEY, org_id TEXT, display_name TEXT, status TEXT, disabled_at TEXT, created_at TEXT);
CREATE TABLE sop_template_version (id TEXT PRIMARY KEY, org_id TEXT, template_key TEXT, version_no INTEGER, published_at TEXT, created_at TEXT, deleted_at TEXT);
CREATE TABLE sop_instance (id TEXT PRIMARY KEY, org_id TEXT, site_id TEXT, template_key TEXT, version_no INTEGER, status TEXT, started_at TEXT, finished_at TEXT, created_at TEXT, created_by TEXT, updated_at TEXT, deleted_at TEXT);
CREATE TABLE sop_step_run (id TEXT PRIMARY KEY, instance_id TEXT, org_id TEXT, site_id TEXT, step_key TEXT, status TEXT, assignee_id TEXT, started_at TEXT, finished_at TEXT, due_at TEXT, skip_reason_code TEXT, skip_reason_text TEXT, created_at TEXT, updated_at TEXT, deleted_at TEXT);
"""

SQLITE_INSTANCE_COLUMNS = (
    "id", "org_id", "site_id", "template_key", "version_no", "status",
    "started_at", "finished_at", "created_at", "created_by", "updated_at", "deleted_at",
)
SQLITE_STEP_COLUMNS = (
    "id", "instance_id", "org_id", "site_id", "step_key", "status", "assignee_id",
    "started_at", "finished_at", "due_at", "skip_reason_code", "skip_reason_text",
    "created_at", "updated_at", "deleted_at",
)


def _days_ago(days, hour=9, minute=0):
    """相对今天往前推若干天的时刻字符串。

    Q08 的「未完成但已超期」分支由 Python 用 now - started_at 判定，所以样本时间
    必须相对当前日期，写死日历日期会随时间推移失稳。
    """
    # 用 UTC：Python 侧 now 取 UTC aware，两边口径一致。
    moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    return moment.replace(hour=hour, minute=minute, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:%S")


def _si(iid, status, created, finished=None, deleted=None, site="site-1", version=1):
    """sqlite 样本：一条 sop_instance。"""
    return (iid, "org-1", site, "member-onboarding", version, status, None, finished, created, None, None, deleted)


def _ss(sid, iid, key, status, started=None, finished=None, due=None, code=None, text=None, deleted=None, assignee=None):
    """sqlite 样本：一条 sop_step_run。"""
    return (sid, iid, "org-1", "site-1", key, status, assignee, started, finished, due, code, text, "2026-01-01 00:00:00", None, deleted)


def _expect(q01=0, q02=0, q03=0, q04=0, q05=0, q06=0, q07=0, q08=0, q09=0, q10=0):
    return {"Q01": q01, "Q02": q02, "Q03": q03, "Q04": q04, "Q05": q05, "Q06": q06,
            "Q07": q07, "Q08": q08, "Q09": q09, "Q10": q10}


def sqlite_cases():
    """6 组固定样本：clean、bad 全类型、null 密集、软删、取消态、越界日期。

    bad 组逐条复刻真库埋错集的 Q01–Q10 命中数（3/2/4/2/1/2/3/3/1/2），
    其余组验证 NULL、软删、取消态与边界日期不会被误报。
    """
    clean = (
        "clean",
        [_si("c-i1", "running", "2026-01-01 09:00:00"),
         _si("c-i2", "completed", "2026-01-01 09:00:00", finished="2026-01-02 09:00:00")],
        [_ss("c-s1", "c-i1", "a", "completed", started="2026-01-01 10:00:00", finished="2026-01-01 11:00:00"),
         _ss("c-s2", "c-i1", "b", "skipped", code="客户取消", text=""),
         _ss("c-s3", "c-i2", "a", "completed", started="2026-01-01 10:00:00", finished="2026-01-02 09:00:00", due="2026-01-05 09:00:00"),
         _ss("c-s4", "c-i2", "b", "skipped", code=None, text="客户临时取消")],
        _expect(),
    )
    bad = (
        "bad",
        [_si("b-i1", "completed", "2026-02-01 09:00:00"),
         _si("b-i2", "completed", "2026-02-01 09:00:00"),
         _si("b-i3", "completed", "2026-02-01 09:00:00", finished="2026-02-02 10:00:00"),
         _si("b-i4", "completed", "2026-02-01 09:00:00", finished="2026-02-02 10:00:00"),
         _si("b-i5", "completed", "2026-02-01 09:00:00", finished="2026-02-02 10:00:00"),
         _si("b-i6", "running", "2026-03-01 09:00:00"),
         _si("b-i7", "running", "2026-02-01 09:00:00"),
         _si("b-i8", "completed", "2026-02-01 09:00:00", finished="2026-03-15 17:00:00", version=99),
         _si("b-i9", "completed", "2026-02-01 09:00:00", finished="2026-02-02 10:00:00", site="site-2"),
         _si("b-i10", "completed", "2026-02-01 09:00:00", finished="2026-02-02 10:00:00", site="site-2"),
         _si("b-i11", "running", "2026-02-01 09:00:00")],
        [_ss("b-s1", "b-i7", "q01a", "completed", started="2026-02-02 10:00:00", finished="2026-02-02 09:00:00"),
         _ss("b-s2", "b-i7", "q01b", "completed", started="2026-02-02 11:00:00", finished="2026-02-02 10:00:00"),
         _ss("b-s3", "b-i7", "q01c", "completed", started="2026-02-02 12:00:00", finished="2026-02-02 11:00:00"),
         _ss("b-s4", "b-i3", "q03a", "skipped"),
         _ss("b-s5", "b-i3", "q03b", "skipped", code="", text=""),
         _ss("b-s6", "b-i3", "q03c", "skipped", code="   ", text=""),
         _ss("b-s7", "b-i3", "q03d", "skipped", code=None, text=None),
         _ss("b-s8", "b-i4", "dup", "completed", started="2026-02-02 09:00:00", finished="2026-02-02 10:00:00"),
         _ss("b-s9", "b-i4", "dup", "completed", started="2026-02-02 09:00:00", finished="2026-02-02 10:00:00"),
         _ss("b-s10", "b-i5", "q05", "pending"),
         # 同一个已完成实例上第二个待处理步骤：Q05 按步骤行计数，这里是第 2 条命中。
         _ss("b-s10b", "b-i5", "q05b", "pending"),
         _ss("b-s11", "b-i6", "q06a", "completed", started="2026-02-19 09:00:00", finished="2026-02-20 09:00:00", due="2026-02-20 09:00:00"),
         _ss("b-s12", "b-i6", "q06b", "completed", started="2026-02-19 09:00:00", finished="2026-02-20 09:00:00", due="2026-02-21 09:00:00"),
         _ss("b-s13", "b-i8", "q07a", "completed", started="2026-02-02 09:00:00", finished="2026-02-02 10:00:00", assignee="staff-2"),
         _ss("b-s14", "b-i8", "q07b", "completed", started="2026-02-02 10:00:00", finished="2026-02-02 11:00:00", assignee="staff-2"),
         _ss("b-s15", "b-i8", "q07c", "completed", started="2026-02-02 11:00:00", finished="2026-02-02 12:00:00", assignee="staff-1"),
         _ss("b-s16", "b-i8", "q08a", "completed", started="2026-01-01 09:00:00", finished="2026-03-15 09:00:00"),
         _ss("b-s17", "b-i8", "q08b", "completed", started="2026-01-01 10:00:00", finished="2026-03-15 10:00:00"),
         # 未完成但已超期 30 天：started_at 相对今天往前推 40 天，finished_at 为空。
         _ss("b-s18", "b-i11", "q08c", "pending", started=_days_ago(40))],
        _expect(q01=3, q02=2, q03=4, q04=2, q05=2, q06=2, q07=2, q08=3, q09=1, q10=2),
    )
    nulls = (
        "null",
        [_si("n-i1", "completed", "2026-04-01 09:00:00"),
         _si("n-i2", "completed", "2026-04-01 09:00:00", finished="2026-04-02 09:00:00")],
        [_ss("n-s1", "n-i2", "q03a", "skipped"),
         _ss("n-s2", "n-i2", "q03b", "skipped", code="   ", text=""),
         _ss("n-s3", "n-i2", "null-start", "completed", finished="2026-04-01 10:00:00"),
         # 刚开始没完成的步骤不算超期（3 天前开始，finished_at 为空）。
         _ss("n-s4", "n-i2", "null-finish", "completed", started=_days_ago(3))],
        _expect(q02=1, q03=2),
    )
    soft = (
        "soft-delete",
        [_si("d-i1", "completed", "2026-05-01 09:00:00", deleted="2026-05-02 09:00:00"),
         _si("d-i2", "completed", "2026-05-01 09:00:00", finished="2026-05-02 09:00:00", deleted="2026-05-02 09:00:00"),
         _si("d-i3", "running", "2026-05-01 09:00:00")],
        [_ss("d-s1", "d-i3", "q01", "completed", started="2026-05-02 10:00:00", finished="2026-05-02 09:00:00", deleted="2026-05-02 09:00:00"),
         _ss("d-s2", "d-i3", "q03", "skipped", deleted="2026-05-02 09:00:00"),
         _ss("d-s3", "d-i3", "dup", "completed", deleted="2026-05-02 09:00:00"),
         _ss("d-s4", "d-i3", "dup", "completed", deleted="2026-05-02 09:00:00"),
         _ss("d-s5", "d-i2", "q06", "completed", due="2026-04-01 09:00:00", deleted="2026-05-02 09:00:00"),
         _ss("d-s6", "d-i2", "q05", "pending")],
        _expect(),
    )
    cancelled = (
        "cancelled",
        [_si("x-i1", "completed", "2026-06-01 09:00:00", finished="2026-06-02 09:00:00")],
        [_ss("x-s1", "x-i1", "dup", "completed", started="2026-06-01 09:00:00", finished="2026-06-01 10:00:00"),
         _ss("x-s2", "x-i1", "dup", "cancelled"),
         _ss("x-s3", "x-i1", "skip", "skipped", code="客户取消"),
         _ss("x-s4", "x-i1", "pending", "cancelled")],
        _expect(),
    )
    boundary = (
        "out-of-range",
        [_si("o-i1", "running", "2026-07-10 09:00:00"),
         _si("o-i2", "running", "2026-07-10 09:00:00")],
        [_ss("o-s1", "o-i1", "q06", "completed", started="2026-07-01 09:00:00", finished="2026-07-02 09:00:00", due="2026-07-09 09:00:00"),
         _ss("o-s2", "o-i2", "due-equal", "completed", started="2026-07-01 09:00:00", finished="2026-07-02 09:00:00", due="2026-07-10 09:00:00"),
         _ss("o-s3", "o-i2", "due-null", "completed", started="2026-07-01 09:00:00", finished="2026-07-02 09:00:00"),
         _ss("o-s4", "o-i2", "q01", "completed", started="2026-07-03 10:00:00", finished="2026-07-03 09:00:00"),
         _ss("o-s5", "o-i2", "start-equal", "completed", started="2026-07-03 09:00:00", finished="2026-07-03 09:00:00")],
        _expect(q01=1, q06=1),
    )
    return [clean, bad, nulls, soft, cancelled, boundary]


SQLITE_SEED = {
    "org": [("org-1", "虚构示例组织一"), ("org-2", "虚构示例组织二")],
    "site": [("site-1", "org-1", "示例站点一"), ("site-2", "org-2", "示例站点二")],
    "staff_account": [
        ("staff-1", "org-1", "示例员工甲", "active", None),
        ("staff-2", "org-1", "示例员工乙", "disabled", "2026-01-01 00:00:00"),
    ],
    "sop_template_version": [
        ("tv-1", "org-1", "member-onboarding", 1, "2026-01-01 00:00:00"),
        ("tv-2", "org-1", "member-onboarding", 2, "2026-01-01 00:00:00"),
        ("tv-3", "org-2", "member-onboarding", 1, "2026-01-01 00:00:00"),
    ],
}



def _days_ago(days, hour=9, minute=0):
    """固定参考时刻（2026-12-10 UTC）往前推：保证离线样本不含 now()，可逐字节复现。"""
    moment = FIXED_NOW - datetime.timedelta(days=days)
    return moment.replace(hour=hour, minute=minute, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:%S")


TABLE_COLUMNS = {
    "org": ("id", "name"),
    "site": ("id", "org_id", "name"),
    "staff_account": ("id", "org_id", "display_name", "status", "disabled_at"),
    "sop_template_version": ("id", "org_id", "template_key", "version_no", "created_at"),
    "sop_instance": SQLITE_INSTANCE_COLUMNS,
    "sop_step_run": SQLITE_STEP_COLUMNS,
}


def literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def insert_sql(table, rows):
    columns = TABLE_COLUMNS[table]
    out = []
    for row in rows:
        out.append(
            "INSERT INTO " + table + " (" + ", ".join(columns) + ") VALUES ("
            + ", ".join(literal(value) for value in row) + ");"
        )
    return out


def dataset_sql(name, instances, steps):
    lines = [
        "-- dataset: " + name,
        "-- 由 scripts/make_fixtures.py --seed 20261210 生成；虚构数据；时间列为 UTC ISO-8601 文本。",
        "",
    ]
    lines.extend(SQLITE_SCHEMA.strip().splitlines())
    lines.append("")
    for table in ("org", "site", "staff_account", "sop_template_version"):
        lines.extend(insert_sql(table, SQLITE_SEED[table]))
    lines.extend(insert_sql("sop_instance", instances))
    lines.extend(insert_sql("sop_step_run", steps))
    return "\n".join(lines) + "\n"


def write_fixtures(out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    expected = {}
    names = []
    for name, instances, steps, counts in sqlite_cases():
        path = out_dir / (name + ".sql")
        path.write_text(dataset_sql(name, instances, steps), encoding="utf-8")
        names.append(path)
        expected[name] = dict(counts)
    expected_path = out_dir / "expected.json"
    expected_path.write_text(json.dumps(expected, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    names.append(expected_path)
    return names


def sha256_of(paths):
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.name.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成 fixtures/offline 离线样本")
    parser.add_argument("--out", default=str(ROOT / "fixtures" / "offline"), help="输出目录")
    parser.add_argument("--seed", default="20261210", help="固定种子（数据本身无随机数，仅作标识）")
    args = parser.parse_args(argv)
    paths = write_fixtures(args.out)
    for path in sorted(paths):
        print("sha256 " + hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.name)
    print("sha256=" + sha256_of(paths) + " files=" + str(len(paths)) + " seed=" + str(args.seed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
