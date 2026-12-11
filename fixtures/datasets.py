"""虚构 SOP 执行数据集：干净集、埋错集、仅警告集，供检查脚本与测试共用。

三份数据集结构相同（同一份 DDL），只有埋入的缺陷不同：
  clean    —— 零命中，用于证明检查不误报；
  bad      —— 10 条规则各埋入固定条数，用于验收「命中数 == 埋入数」；
  warnings —— 只有 warning 级缺陷、没有 blocker，用于验收退出码。

所有机构名、人名、站点名均为虚构；ID 由固定命名空间下的 uuid5 派生，便于对账与复现。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
import uuid
from pathlib import Path

import psycopg

BASE_DIR = Path(__file__).resolve().parent
SCHEMA_FILE = BASE_DIR / "schema.sql"
EXPECTED_DIR = BASE_DIR / "expected"
TZ = dt.timezone(dt.timedelta(hours=8))
NS = uuid.UUID("2f1c9f43-8c1e-4d5a-9d1a-1f6b0c7d2e33")
TEMPLATE_KEY = "member-onboarding"
DATASETS = ("clean", "bad", "warnings")
# 反向依赖顺序：先删引用方，再删被引用方，最后删 schema（不使用级联删除）。
DROP_ORDER = ("sop_step_run", "sop_instance", "sop_template_version", "staff_account", "site", "org")


def uid(label):
    return str(uuid.uuid5(NS, "clawhunt-3103/" + label))


def ts(year, month, day, hour=9, minute=0):
    return dt.datetime(year, month, day, hour, minute, tzinfo=TZ)


def ts_days_ago(days, hour=9, minute=0):
    """相对今天往前推若干天的时刻。

    Q08 的「未完成但已超期」分支由 Python 用 now - started_at 判定，样本时间必须相对
    当前日期，写死日历日期会随着时间推移变得不稳定。
    """
    today = dt.datetime.now(TZ).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return today - dt.timedelta(days=days)

CONNECT_ATTEMPTS = 4
CONNECT_TIMEOUT = 20


def connect_schema(dsn, schema, attempts=CONNECT_ATTEMPTS, timeout=CONNECT_TIMEOUT):
    """连接时用 options 直接设定 search_path：读写路径都不再发 SET 会话语句。"""
    last = None
    options = "-c search_path=" + quote_ident(schema)
    for _ in range(attempts):
        try:
            return psycopg.connect(dsn, autocommit=True, connect_timeout=timeout, options=options)
        except psycopg.OperationalError as exc:
            last = exc
            time.sleep(1.5)
    raise last


def connect(dsn, attempts=CONNECT_ATTEMPTS, timeout=CONNECT_TIMEOUT):
    """连接数据库；网络抖动时重试几次，避免整条用例被一次超时带崩。"""
    last = None
    for _ in range(attempts):
        try:
            return psycopg.connect(dsn, autocommit=True, connect_timeout=timeout)
        except psycopg.OperationalError as exc:
            last = exc
            time.sleep(1.5)
    raise last


class ConfigError(ValueError):
    """装载参数不合法：schema 名、数据集名等（退出码 2）。"""


SCHEMA_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def checked_schema_name(name):
    """schema 名白名单校验：只允许 ^[A-Za-z_][A-Za-z0-9_]*$，否则 ConfigError。

    search_path 通过连接参数（libpq options）传入，不接受参数占位符；因此这里用白名单
    逐字符校验后再加双引号，杜绝把任意文本拼进连接参数。
    """
    if not isinstance(name, str) or not SCHEMA_NAME_RE.match(name) or len(name) > 63:
        raise ConfigError("schema 名不合法：" + str(name))
    return name


def quote_ident(name):
    checked = checked_schema_name(name)
    return chr(34) + checked + chr(34)


def mk_instance(label, org, site, status, created, started=None, finished=None, version=2, deleted=None):
    return {
        "id": uid(label),
        "org_id": org,
        "site_id": site,
        "template_key": TEMPLATE_KEY,
        "version_no": version,
        "status": status,
        "created_at": created,
        "started_at": started,
        "finished_at": finished,
        "deleted_at": deleted,
    }


def mk_step(inst, label, status, key, assignee=None, started=None, finished=None, due=None, code=None, text=None, deleted=None):
    return {
        "id": uid(label),
        "instance_id": inst["id"],
        "org_id": inst["org_id"],
        "site_id": inst["site_id"],
        "step_key": key,
        "status": status,
        "assignee_id": assignee,
        "started_at": started,
        "finished_at": finished,
        "due_at": due,
        "skip_reason_code": code,
        "skip_reason_text": text,
        "created_at": inst["created_at"],
        "deleted_at": deleted,
    }


def _base():
    """干净底座：4 个实例、9 个步骤，10 条规则零命中。"""
    o1, o2 = uid("org-1"), uid("org-2")
    s1, s1b, s2 = uid("site-1a"), uid("site-1b"), uid("site-2a")
    a1, a2, a3, a4 = uid("staff-1"), uid("staff-2"), uid("staff-3"), uid("staff-4")
    rows = {
        "org": [(o1, "虚构示例空间一"), (o2, "虚构示例空间二")],
        "site": [(s1, o1, "示例站点一甲"), (s1b, o1, "示例站点一乙"), (s2, o2, "示例站点二甲")],
        "staff_account": [
            (a1, o1, "示例员工甲", "active", None),
            (a2, o1, "示例员工乙", "active", None),
            (a3, o1, "示例员工丙", "disabled", ts(2026, 9, 30, 18)),
            (a4, o2, "示例员工丁", "active", None),
        ],
        "sop_template_version": [
            (uid("tv-1"), o1, TEMPLATE_KEY, 1, ts(2026, 8, 1), None),
            (uid("tv-2"), o1, TEMPLATE_KEY, 2, ts(2026, 9, 15), None),
            (uid("tv-3"), o2, TEMPLATE_KEY, 1, ts(2026, 8, 1), None),
        ],
        "sop_instance": [],
        "sop_step_run": [],
    }
    i1 = mk_instance("base-i1", o1, s1, "completed", ts(2026, 10, 6), ts(2026, 10, 6, 10), ts(2026, 10, 9, 17))
    i2 = mk_instance("base-i2", o1, s1b, "completed", ts(2026, 10, 12), ts(2026, 10, 12, 10), ts(2026, 10, 14, 17))
    i3 = mk_instance("base-i3", o1, s1, "in_progress", ts(2026, 10, 20), ts(2026, 10, 20, 10))
    i4 = mk_instance("base-i4", o2, s2, "completed", ts(2026, 11, 2), ts(2026, 11, 2, 10), ts(2026, 11, 3, 17), version=1)
    for inst in (i1, i2, i3, i4):
        rows["sop_instance"].append(inst)
    rows["sop_step_run"].extend([
        mk_step(i1, "base-s1", "completed", "checkin", a1, ts(2026, 10, 6, 10), ts(2026, 10, 6, 11), ts(2026, 10, 7)),
        mk_step(i1, "base-s2", "completed", "matchmaking", a2, ts(2026, 10, 6, 13), ts(2026, 10, 7, 10), ts(2026, 10, 8)),
        mk_step(i1, "base-s3", "completed", "review", a1, ts(2026, 10, 8, 9), ts(2026, 10, 9, 16), ts(2026, 10, 10)),
        mk_step(i2, "base-s4", "completed", "checkin", a2, ts(2026, 10, 12, 10), ts(2026, 10, 12, 11), ts(2026, 10, 13)),
        mk_step(i2, "base-s5", "completed", "matchmaking", a1, ts(2026, 10, 12, 14), ts(2026, 10, 14, 16), ts(2026, 10, 15)),
        mk_step(i3, "base-s6", "completed", "checkin", a1, ts(2026, 10, 20, 10), ts(2026, 10, 20, 11), ts(2026, 10, 22)),
        mk_step(i3, "base-s7", "pending", "review", a2, None, None, ts(2026, 10, 25)),
        mk_step(i3, "base-s8", "skipped", "matchmaking", a2, None, None, ts(2026, 10, 24), "not_required", "本次会员不参加撮合环节"),
        mk_step(i4, "base-s9", "completed", "checkin", a4, ts(2026, 11, 2, 10), ts(2026, 11, 2, 12), ts(2026, 11, 3)),
    ])
    return rows, o1, o2, s1, s1b, s2, a1, a2, a3, a4


def build_clean():
    rows, *_ = _base()
    return rows


def build_bad():
    rows, o1, o2, s1, s1b, s2, a1, a2, a3, a4 = _base()
    instances = rows["sop_instance"]
    steps = rows["sop_step_run"]

    # Q01 x3：结束时间早于开始时间（同为 completed，避免触发 Q02/Q05）。
    i5 = mk_instance("q01-i1", o1, s1, "completed", ts(2026, 11, 9), ts(2026, 11, 9, 10), ts(2026, 11, 12, 10))
    instances.append(i5)
    steps.extend([
        mk_step(i5, "q01-s1", "completed", "checkin", a1, ts(2026, 11, 10, 10), ts(2026, 11, 10, 9), ts(2026, 11, 12)),
        mk_step(i5, "q01-s2", "completed", "matchmaking", a2, ts(2026, 11, 10, 15), ts(2026, 11, 10, 14), ts(2026, 11, 12)),
        mk_step(i5, "q01-s3", "completed", "review", a1, ts(2026, 11, 11, 9), ts(2026, 11, 11, 8), ts(2026, 11, 12)),
    ])

    # Q02 x2：completed 但 finished_at 为空。
    i6 = mk_instance("q02-i1", o1, s1, "completed", ts(2026, 11, 5), ts(2026, 11, 5, 10))
    i7 = mk_instance("q02-i2", o1, s1b, "completed", ts(2026, 11, 5), ts(2026, 11, 5, 11))
    instances.extend([i6, i7])
    steps.extend([
        mk_step(i6, "q02-s1", "completed", "checkin", a1, ts(2026, 11, 5, 10), ts(2026, 11, 5, 11), ts(2026, 11, 6)),
        mk_step(i7, "q02-s2", "completed", "checkin", a2, ts(2026, 11, 5, 11), ts(2026, 11, 5, 12), ts(2026, 11, 6)),
    ])

    # Q03 x4：skipped 且 code 与 text 同时为空（NULL / 空串 / 全空格混合）。
    i8 = mk_instance("q03-i1", o1, s1, "in_progress", ts(2026, 11, 15), ts(2026, 11, 15, 10))
    instances.append(i8)
    steps.extend([
        mk_step(i8, "q03-s1", "skipped", "checkin", a1, None, None, ts(2026, 11, 20), None, None),
        mk_step(i8, "q03-s2", "skipped", "matchmaking", a1, None, None, ts(2026, 11, 20), "", None),
        mk_step(i8, "q03-s3", "skipped", "review", a2, None, None, ts(2026, 11, 21), "   ", ""),
        mk_step(i8, "q03-s4", "skipped", "follow_up", a2, None, None, ts(2026, 11, 21), "", ""),
    ])

    # Q04 x2：同一实例同一 step_key 两条未取消记录；第三条 cancelled 必须被排除。
    i9 = mk_instance("q04-i1", o1, s1, "completed", ts(2026, 11, 18), ts(2026, 11, 18, 10), ts(2026, 11, 19, 17))
    instances.append(i9)
    steps.extend([
        mk_step(i9, "q04-s1", "completed", "site_visit", a1, ts(2026, 11, 18, 10), ts(2026, 11, 18, 11), ts(2026, 11, 20)),
        mk_step(i9, "q04-s2", "completed", "site_visit", a2, ts(2026, 11, 18, 11), ts(2026, 11, 18, 12), ts(2026, 11, 20)),
        mk_step(i9, "q04-s3", "cancelled", "site_visit", a2, None, None, None),
    ])

    # Q05 x2：completed 实例仍有 pending 步骤；同一实例两个待办步骤算两行命中。
    i10 = mk_instance("q05-i1", o1, s1, "completed", ts(2026, 11, 20), ts(2026, 11, 20, 10), ts(2026, 11, 22, 17))
    instances.append(i10)
    steps.extend([
        mk_step(i10, "q05-s1", "completed", "checkin", a1, ts(2026, 11, 20, 10), ts(2026, 11, 20, 11), ts(2026, 11, 21)),
        mk_step(i10, "q05-s2", "pending", "review", a2, None, None, ts(2026, 11, 25)),
        mk_step(i10, "q05-s3", "pending", "follow_up", a2, None, None, ts(2026, 11, 26)),
    ])

    # Q06 x2：due_at 早于实例 created_at。
    i11 = mk_instance("q06-i1", o1, s1, "in_progress", ts(2026, 11, 24), ts(2026, 11, 24, 10))
    instances.append(i11)
    steps.extend([
        mk_step(i11, "q06-s1", "pending", "prep", a1, None, None, ts(2026, 11, 20)),
        mk_step(i11, "q06-s2", "pending", "confirm", a2, None, None, ts(2026, 11, 22)),
    ])

    # Q07 x2：负责人是已停用账号（第三条改派在职账号，不再算违规）。
    i12 = mk_instance("q07-i1", o1, s1, "completed", ts(2026, 11, 25), ts(2026, 11, 25, 10), ts(2026, 11, 26, 17))
    instances.append(i12)
    steps.extend([
        mk_step(i12, "q07-s1", "completed", "checkin", a3, ts(2026, 11, 25, 10), ts(2026, 11, 25, 11), ts(2026, 11, 28)),
        mk_step(i12, "q07-s2", "completed", "matchmaking", a3, ts(2026, 11, 25, 13), ts(2026, 11, 26, 10), ts(2026, 11, 28)),
        mk_step(i12, "q07-s3", "completed", "review", a1, ts(2026, 11, 26, 10), ts(2026, 11, 26, 16), ts(2026, 11, 28)),
    ])

    # Q08 x3：两条已完成但耗时超 30 天（74 / 75 天），外加一条未完成却已超期 30 天以上的在办步骤。
    i13 = mk_instance("q08-i1", o1, s1, "completed", ts(2026, 9, 1), ts(2026, 9, 1, 9), ts(2026, 11, 16, 17))
    instances.append(i13)
    steps.extend([
        mk_step(i13, "q08-s1", "completed", "matchmaking", a1, ts(2026, 9, 1, 10), ts(2026, 11, 15, 10), ts(2026, 9, 10)),
        mk_step(i13, "q08-s2", "completed", "review", a2, ts(2026, 9, 2, 10), ts(2026, 11, 15, 11), ts(2026, 9, 12)),
    ])
    # 第三条：步骤还没点完成，但 started_at 是 40 天前（相对检查日已超 30 天），
    # 只按 finished_at - started_at 判定时会漏掉在办步骤；Q08 的 post 判定用 now - started_at 兜住。
    overdue_started = ts_days_ago(40)
    i18 = mk_instance("q08-i2", o1, s1, "in_progress", overdue_started - dt.timedelta(days=1), overdue_started)
    instances.append(i18)
    steps.append(mk_step(i18, "q08-s3", "pending", "long_running", a1, overdue_started, None))

    # Q09 x1：version_no 在 sop_template_version 中不存在（组织一只发布到 2）。
    i14 = mk_instance("q09-i1", o1, s1, "completed", ts(2026, 11, 28), ts(2026, 11, 28, 10), ts(2026, 11, 29, 17), version=7)
    instances.append(i14)
    steps.append(mk_step(i14, "q09-s1", "completed", "checkin", a1, ts(2026, 11, 28, 10), ts(2026, 11, 28, 11), ts(2026, 12, 1)))

    # Q10 x2：实例站点属于另一个组织（s2 属于组织二，实例挂在组织一）。
    i15 = mk_instance("q10-i1", o1, s2, "completed", ts(2026, 12, 1), ts(2026, 12, 1, 10), ts(2026, 12, 2, 17))
    i16 = mk_instance("q10-i2", o1, s2, "completed", ts(2026, 12, 1), ts(2026, 12, 1, 13), ts(2026, 12, 2, 18))
    instances.extend([i15, i16])
    steps.extend([
        mk_step(i15, "q10-s1", "completed", "checkin", a1, ts(2026, 12, 1, 10), ts(2026, 12, 1, 11), ts(2026, 12, 5)),
        mk_step(i16, "q10-s2", "completed", "checkin", a2, ts(2026, 12, 1, 13), ts(2026, 12, 2, 12), ts(2026, 12, 5)),
    ])

    # 软删除对照：已删除的 completed 实例与已删除的重复步骤都不应被统计。
    i17 = mk_instance("soft-i1", o1, s1, "completed", ts(2026, 12, 5), ts(2026, 12, 5, 10), None, deleted=ts(2026, 12, 6))
    instances.append(i17)
    steps.extend([
        mk_step(i17, "soft-s1", "completed", "checkin", a1, ts(2026, 12, 5, 10), ts(2026, 12, 5, 11), ts(2026, 12, 6)),
        mk_step(instances[0], "soft-s2", "completed", "checkin", a1, ts(2026, 10, 6, 10), ts(2026, 10, 6, 12), ts(2026, 10, 7), deleted=ts(2026, 10, 7)),
    ])
    return rows


def build_warnings():
    """只有 warning 级缺陷（Q03 x2），没有 blocker：用于验收退出码 0。"""
    rows, o1, o2, s1, s1b, s2, a1, a2, a3, a4 = _base()
    iw = mk_instance("warn-i1", o1, s1, "in_progress", ts(2026, 11, 15), ts(2026, 11, 15, 10))
    rows["sop_instance"].append(iw)
    rows["sop_step_run"].extend([
        mk_step(iw, "warn-s1", "skipped", "checkin", a1, None, None, ts(2026, 11, 20), None, None),
        mk_step(iw, "warn-s2", "skipped", "review", a2, None, None, ts(2026, 11, 20), "", "  "),
    ])
    return rows


BUILDERS = {
    "clean": build_clean,
    "bad": build_bad,
    "warnings": build_warnings,
}


def expected_counts(name):
    path = EXPECTED_DIR / (name + ".json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw.get("rules", raw)


def create_schema(dsn, schema):
    with connect(dsn) as conn:
        conn.execute("CREATE SCHEMA IF NOT EXISTS " + quote_ident(schema))


def drop_schema(dsn, schema):
    """先按依赖反序删表，再删 schema；不使用级联删除，避免误删 schema 外的对象。"""
    qualified = quote_ident(schema)
    with connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
            if cur.fetchone() is None:
                return
        for table in DROP_ORDER:
            conn.execute("DROP TABLE IF EXISTS " + qualified + "." + quote_ident(table))
        conn.execute("DROP SCHEMA IF EXISTS " + qualified)


def reset_schema(dsn, schema):
    drop_schema(dsn, schema)
    create_schema(dsn, schema)


def apply_dataset(dsn, schema, name):
    if name not in BUILDERS:
        raise ValueError("未知数据集：" + str(name))
    rows = BUILDERS[name]()
    ddl = SCHEMA_FILE.read_text(encoding="utf-8")
    with connect_schema(dsn, schema) as conn:
        conn.execute(ddl)
        conn.execute("TRUNCATE sop_step_run, sop_instance, sop_template_version, staff_account, site, org")
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO org (id, name) VALUES (%s, %s)", rows["org"])
            cur.executemany("INSERT INTO site (id, org_id, name) VALUES (%s, %s, %s)", rows["site"])
            cur.executemany(
                "INSERT INTO staff_account (id, org_id, display_name, status, disabled_at) VALUES (%s, %s, %s, %s, %s)",
                rows["staff_account"],
            )
            cur.executemany(
                "INSERT INTO sop_template_version (id, org_id, template_key, version_no, published_at, deleted_at) VALUES (%s, %s, %s, %s, %s, %s)",
                rows["sop_template_version"],
            )
            cur.executemany(
                "INSERT INTO sop_instance (id, org_id, site_id, template_key, version_no, status, created_at, started_at, finished_at, deleted_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        row["id"], row["org_id"], row["site_id"], row["template_key"], row["version_no"],
                        row["status"], row["created_at"], row["started_at"], row["finished_at"], row["deleted_at"],
                    )
                    for row in rows["sop_instance"]
                ],
            )
            cur.executemany(
                "INSERT INTO sop_step_run (id, instance_id, org_id, site_id, step_key, status, assignee_id, started_at, finished_at, due_at, skip_reason_code, skip_reason_text, created_at, deleted_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        row["id"], row["instance_id"], row["org_id"], row["site_id"], row["step_key"],
                        row["status"], row["assignee_id"], row["started_at"], row["finished_at"], row["due_at"],
                        row["skip_reason_code"], row["skip_reason_text"], row["created_at"], row["deleted_at"],
                    )
                    for row in rows["sop_step_run"]
                ],
            )
    return rows


def instance_tuple(row):
    return (
        row["id"], row["org_id"], row["site_id"], row["template_key"], row["version_no"],
        row["status"], row["created_at"], row["started_at"], row["finished_at"], row["deleted_at"],
    )


def step_tuple(row):
    return (
        row["id"], row["instance_id"], row["org_id"], row["site_id"], row["step_key"],
        row["status"], row["assignee_id"], row["started_at"], row["finished_at"], row["due_at"],
        row["skip_reason_code"], row["skip_reason_text"], row["created_at"], row["deleted_at"],
    )


INSTANCE_SQL = (
    "INSERT INTO sop_instance (id, org_id, site_id, template_key, version_no, status, "
    "created_at, started_at, finished_at, deleted_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)

STEP_SQL = (
    "INSERT INTO sop_step_run (id, instance_id, org_id, site_id, step_key, status, assignee_id, "
    "started_at, finished_at, due_at, skip_reason_code, skip_reason_text, created_at, deleted_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def base_instances():
    """按 ID 返回干净底座的 4 个实例，供测试在既有实例上追加行。"""
    rows = build_clean()
    return {row["id"]: row for row in rows["sop_instance"]}


def base_ids():
    """干净底座里的组织 / 站点 / 账号 ID，供测试构造额外行。"""
    return {
        "org": uid("org-1"),
        "org_other": uid("org-2"),
        "site": uid("site-1a"),
        "site_b": uid("site-1b"),
        "site_other": uid("site-2a"),
        "staff": uid("staff-1"),
        "staff2": uid("staff-2"),
        "staff_disabled": uid("staff-3"),
        "staff_other": uid("staff-4"),
    }


def insert_instance(dsn, schema, inst):
    with connect_schema(dsn, schema) as conn:
        conn.execute(INSTANCE_SQL, instance_tuple(inst))


def insert_step(dsn, schema, step):
    with connect_schema(dsn, schema) as conn:
        conn.execute(STEP_SQL, step_tuple(step))


def count_rows(dsn, schema, tables):
    counts = {}
    with connect_schema(dsn, schema) as conn:
        for table in tables:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM " + table)
                counts[table] = cur.fetchone()[0]
    return counts
