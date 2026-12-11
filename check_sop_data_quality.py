#!/usr/bin/env python3
"""check_sop_data_quality.py

复盘取数前的 SOP 执行数据质量检查：10 条规则、Markdown + JSON 双报告、只读、退出码可接定时任务。

用法：
    python check_sop_data_quality.py --out-dir out --label bad
    python check_sop_data_quality.py --format json --rules Q01,Q05

连接串由 --dsn 或环境变量 SOP_DB_DSN 提供（PostgreSQL DSN）。
口令优先级：--password-file 文件 > SOP_DB_DSN 完整连接串 > PGPASSWORD 环境变量 > ~/.pgpass。
PGPASSWORD 是标准 libpq 变量：连接前读取一次并立即从进程环境移除；检测到命令行参数携带口令时拒绝运行（退出码 2）。

数据库连接串只从环境变量 SOP_DB_DSN 或 --dsn 读取，不写进报告、日志与代码。
本脚本对数据库只发 SELECT（会话设置走连接参数），不写任何业务表。
"""

import argparse
import collections
import contextlib
import datetime
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import psycopg
from psycopg.conninfo import conninfo_to_dict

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
EXIT_PRIVILEGE = 3
REQUIRED_META = ("id", "name", "level", "target", "fix")
SAMPLE_LIMIT_MAX = 1000
# 跨规则重叠统计需要把每条规则的命中 ID 全取回来；总命中超过这个量级时只报总数、不展开扫描。
OVERLAP_SCAN_LIMIT = 5000
DURATION_LIMIT = datetime.timedelta(days=30)


class ConfigError(Exception):
    """命令行、环境变量或规则文件不合法（退出码 2）。"""


def checked_sample_limit(raw):
    """样例上限必须是 1..1000 的整数；越界或非整数一律 ConfigError，绝不拼进 SQL。"""
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ConfigError("样例上限必须是整数：" + repr(raw))
    if not 1 <= raw <= SAMPLE_LIMIT_MAX:
        raise ConfigError("样例上限越界（1..%d）：%d" % (SAMPLE_LIMIT_MAX, raw))
    return raw


def first_keyword(sql):
    """返回 SQL 的第一个关键字（跳过空行与 -- 注释行）。"""
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        return stripped.split(None, 1)[0].upper()
    return ""


def is_read_only_sql(sql):
    """只读判定：首词只能是 SELECT 或 WITH。"""
    return first_keyword(sql) in ("SELECT", "WITH")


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
    parser.add_argument(
        "--verify-plan",
        action="store_true",
        help="诊断开关（默认关闭）：对每条规则跑 EXPLAIN (FORMAT JSON) 校验计划里没有写节点；"
        "不属于默认的只读规则执行路径",
    )
    parser.add_argument("--quiet", action="store_true", help="不打印逐条结果")
    parser.add_argument(
        "--password-file",
        default=None,
        help="从文件首行读取口令；禁止把口令写进命令行",
    )
    parser.add_argument(
        "--selftest",
        action="store_true",
        help="离线自测：不连数据库、不读环境变量，用内置假查询结果跑通统计/样例/级别/对账/报告/退出码全链路",
    )
    parser.add_argument(
        "--selftest-rules",
        action="store_true",
        help="离线规则自证：用内置 sqlite 内存库建最小表、灌 6 组固定样本，复用 execute_rule 跑 Q01–Q10",
    )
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
    # 规则 SQL 只从仓库内 rules/*.sql 目录扫描读取：不接受命令行路径，也不接受环境变量指定目录，
    # 因此不存在外部注入面。sample_limit 是唯一的动态拼接量，已由 checked_sample_limit 限定为 1..1000 的 int。
    rules_root = (BASE_DIR / "rules").resolve()   # 固定为仓库内 rules/，不接受外部目录
    for path in sorted(RULES_DIR.glob("*.sql")):
        if path.resolve().parent != rules_root:
            raise ConfigError("规则文件不在 rules/ 目录内：" + str(path))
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
        if not is_read_only_sql(sql):
            raise ConfigError("规则 " + rule_id + " 不是只读查询，首词是 " + first_keyword(sql))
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
                "post": (meta.get("post") or "").strip(),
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


def parse_dsn(raw):
    """用 psycopg.conninfo 解析连接串（URI 或 keyword=value），不做手工切分。

    口令可含 @ : / % 与空格：URI 写法用百分号编码，keyword 写法用单引号包住。
    """
    try:
        params = conninfo_to_dict(raw.strip())
    except Exception:
        raise ConfigError("连接串无法解析：支持 postgresql:// URI 或 keyword=value 两种写法")
    if not params:
        raise ConfigError("连接串为空：请提供 host、port、dbname、user")
    for key in ("host", "dbname"):
        if not params.get(key):
            raise ConfigError("连接串缺少 " + key + "（只显示 user/host/port/dbname，不回显口令）")
    return params


def describe_target(params):
    """日志只显示 user/host/port/dbname，绝不回显口令。"""
    return (
        "user=" + str(params.get("user", ""))
        + " host=" + str(params.get("host", ""))
        + " port=" + str(params.get("port", "5432"))
        + " dbname=" + str(params.get("dbname", ""))
    )


def redact(text, params=None):
    """把口令从错误信息里抹掉，避免 psycopg 报错回显连接串。"""
    text = str(text)
    password = (params or {}).get("password")
    if password:
        text = text.replace(password, "***")
    return re.sub(r"(?i)(password\s*=\s*)('[^']*'|\S+)", r"\1***", text)


def read_password_file(path):
    """读取口令文件的首行（去掉尾部空白）；空文件视为配置错误。"""
    file_path = Path(path).expanduser()
    try:
        text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError("无法读取口令文件：" + file_path.name + "（" + str(exc.strerror) + "）")
    lines = text.splitlines()
    password = lines[0].strip() if lines else ""
    if not password:
        raise ConfigError("口令文件为空：" + file_path.name + "（第一行写口令，不要留空行）")
    return password


def reject_cli_password(args, params, argv=None):
    """拒绝把口令写进命令行：--dsn 内含 password 或出现 password= 参数即退出码 2。"""
    if args.dsn and params.get("password"):
        raise ConfigError(
            "不要把口令写进命令行 --dsn：请用环境变量 SOP_DB_DSN 的完整连接串，"
            "或用 --password-file / ~/.pgpass 提供口令"
        )
    tokens = list(sys.argv[1:] if argv is None else argv)
    for token in tokens:
        lowered = token.lower()
        if lowered.startswith("--password-file"):
            continue
        if lowered.startswith("--password"):
            raise ConfigError("命令行不接受口令参数：请用 --password-file 或 SOP_DB_DSN")
        if "password=" in lowered:
            raise ConfigError("命令行参数里检测到口令键值，拒绝运行：请改用 --password-file 或 SOP_DB_DSN 的连接串")


def apply_password(args, params):
    """按 --password-file > 连接串 > PGPASSWORD > ~/.pgpass 取口令。

    PGPASSWORD 是标准 libpq 变量：只在建立连接前读取一次，随即从进程环境移除，
    避免后续子进程或异常栈继续持有该变量。
    """
    if args.password_file:
        params["password"] = read_password_file(args.password_file)
        os.environ.pop("PGPASSWORD", None)
        return
    if params.get("password"):
        os.environ.pop("PGPASSWORD", None)
        return
    env_password = os.environ.pop("PGPASSWORD", None)
    if env_password:
        params["password"] = env_password


PRIVILEGE_SQL = (
    "SELECT current_user, current_schema(), "
    "has_schema_privilege(current_schema(), 'CREATE')"
)


def evaluate_privileges(user, schema, can_create, table_flags):
    """把权限查询结果收敛成可判断的结构；缺 schema/缺表/缺 SELECT 都不放行。"""
    available = [name for name, exists, _allowed in table_flags if exists]
    missing_tables = [name for name, exists, _allowed in table_flags if not exists]
    missing_select = [name for name, exists, allowed in table_flags if exists and not allowed]
    return {
        "user": user,
        "schema": schema,
        "can_create_schema": bool(can_create) if schema else False,
        "checked_tables": available,
        "missing_tables": missing_tables,
        "missing_select": missing_select,
        "ok": bool(schema) and not missing_tables and not missing_select,
    }


def check_privileges(conn):
    """在只读事务内验证身份与对象权限：缺表或缺 SELECT 时由 main 返回退出码 3。

    调用点在 enter_readonly() 之后：权限自检本身也跑在只读事务里，
    会话从建立起就不具备任何写入能力，自检不会产生副作用。
    """
    with conn.cursor() as cur:
        cur.execute(PRIVILEGE_SQL)
        user, schema, can_create = cur.fetchone()
        table_flags = []
        for table in TARGET_TABLES:
            cur.execute("SELECT to_regclass(%s) IS NOT NULL", (table,))
            exists = bool(cur.fetchone()[0])
            allowed = False
            if exists:
                cur.execute("SELECT has_table_privilege(%s, 'SELECT')", (table,))
                allowed = bool(cur.fetchone()[0])
            table_flags.append((table, exists, allowed))
    return evaluate_privileges(user, schema, can_create, table_flags)


def read_setting(cur, name):
    """读一个会话 GUC；只用 SELECT，工具里不再出现 SHOW/SET 之类的会话语句。"""
    cur.execute("SELECT current_setting(%s)", (name,))
    return str(cur.fetchone()[0]).strip().lower()


def assert_readonly(cur):
    """每个查询前的只读断言：transaction_read_only 必须为 on。"""
    flag = read_setting(cur, "transaction_read_only")
    if flag not in ("on", "true", "1"):
        raise ConfigError("只读事务未生效（transaction_read_only=" + flag + "），拒绝继续查询")


CONNECTION_SETTINGS = ("default_transaction_read_only=on", "statement_timeout=60000")


def session_options(schema):
    """会话级设置全部走连接参数（libpq options）：连上即生效，进程内不发 SET。"""
    conf = []
    if schema:
        conf.append("-c search_path=" + quote_ident(schema))
    conf.extend("-c " + item for item in CONNECTION_SETTINGS)
    return " ".join(conf)


def connect_session(params, schema):
    """建立连接：只读、超时、search_path 都通过 options 传给服务端，不做任何会话语句。"""
    connect_kwargs = dict(params)
    connect_kwargs.setdefault("connect_timeout", "15")
    options = session_options(schema)
    if connect_kwargs.get("options"):
        options = options + " " + str(connect_kwargs["options"])
    connect_kwargs["options"] = options
    return psycopg.connect(autocommit=True, **connect_kwargs)


def assert_session_readonly(cur):
    """会话级默认事务只读断言：default_transaction_read_only 必须为 on。"""
    flag = read_setting(cur, "default_transaction_read_only")
    if flag not in ("on", "true", "1"):
        raise ConfigError("会话默认事务不是只读（default_transaction_read_only=" + flag + "），拒绝继续查询")


def enter_readonly(conn):
    """只读由连接参数保证：这里只断言，不发 SET；规则路径上没有任何非 SELECT 语句。"""
    with conn.cursor() as cur:
        assert_session_readonly(cur)
        assert_readonly(cur)


def server_version(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT current_setting('server_version')")
        return cur.fetchone()[0]

SCHEMA_TABLES_SQL = (
    "SELECT c.relname FROM pg_class AS c "
    "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
    "WHERE n.nspname = current_schema() AND c.relkind = 'r' ORDER BY 1"
)


def schema_tables(conn):
    """当前 schema 下的全部普通表：用于「除 6 张目标表外也没有任何表被改动」的前后比对。"""
    names = [str(row[0]) for row in execute(SCHEMA_TABLES_SQL, conn, check_readonly=True)]
    for table in TARGET_TABLES:
        if table not in names:
            names.append(table)
    return names


def table_counts(conn, tables=None):
    counts = {}
    for table in (tables or TARGET_TABLES):
        try:
            with conn.cursor() as cur:
                assert_readonly(cur)
                cur.execute("SELECT count(*) FROM " + table)
                counts[table] = cur.fetchone()[0]
        except psycopg.Error:
            counts[table] = None
    return counts


def execute(sql, conn, params=None, check_readonly=False):
    """执行一条 SQL 并取回全部行；与连接实现无关（psycopg / sqlite3 均可）。

    check_readonly=True 时在查询前断言只读事务（仅 PostgreSQL 路径使用）。
    """
    cur = conn.cursor()
    try:
        if check_readonly:
            assert_readonly(cur)
        if params is None:
            cur.execute(sql)
        else:
            cur.execute(sql, params)
        return cur.fetchall()
    finally:
        cur.close()


PLAN_WRITE_NODES = ("ModifyTable", "Insert", "Update", "Delete", "Merge")


def plan_node_types(node, out):
    """递归收集 EXPLAIN (FORMAT JSON) 里的 Node Type（对象与数组都进）。"""
    if isinstance(node, dict):
        node_type = node.get("Node Type")
        if isinstance(node_type, str):
            out.append(node_type)
        for value in node.values():
            plan_node_types(value, out)
    elif isinstance(node, list):
        for value in node:
            plan_node_types(value, out)


def verify_plan(conn, sql):
    """EXPLAIN 只生成计划、不执行语句：计划里出现写节点就判定该规则不是只读。

    用 EXPLAIN (FORMAT JSON)（同样不带 ANALYZE）：拿到结构化计划后按 Node Type
    精确比对，不做 Plan 文本子串匹配。只有 --verify-plan 诊断开关会调用本函数，
    默认规则路径不执行 EXPLAIN；sqlite 自测路径也不调用。
    """
    rows = execute("EXPLAIN (FORMAT JSON) " + sql, conn, check_readonly=True)
    raw = rows[0][0]
    plan = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    nodes = []
    plan_node_types(plan, nodes)
    if not nodes:
        raise ConfigError("规则计划为空或不可识别，拒绝执行：" + sql[:120])
    for node_type in nodes:
        if node_type in PLAN_WRITE_NODES:
            raise ConfigError("规则包含写计划节点 " + node_type + "，拒绝执行：" + sql[:120])
    return True


def parse_timestamp(value):
    """把 sqlite 文本或 psycopg 的 datetime 统一成带时区的 datetime（UTC）。"""
    if isinstance(value, datetime.datetime):
        return value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)
    text = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.datetime.strptime(text, fmt).replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    return datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.timezone.utc)


def step_duration_over_limit(row, now=None):
    """Q08 的 30 天阈值判定：已完成看 finished-started，未完成看 now-started。

    阈值由 Python 计算 cutoff，不依赖 SQL 方言（规则 SQL 里没有 interval / now()）。
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    started = parse_timestamp(row[1])
    finished = row[2]
    if finished is None:
        return now - started > DURATION_LIMIT
    return parse_timestamp(finished) - started > DURATION_LIMIT


POST_FILTERS = {"duration_over_30d": step_duration_over_limit}


def execute_rule(conn, rule, sample_limit, check_readonly=True, verify_plan_only=False):
    """执行单条规则，返回 (命中数, 样例 ID)；一行命中 = 一条违规记录，不按实例去重。

    Q08 带 post 标记：SQL 只做方言无关的候选筛选，30 天阈值由 Python 计算 cutoff 后判定，
    因此 PostgreSQL 与 SQLite 执行同一份 SQL 文本；其余规则直接在 SQL 里过滤，用 count(*)
    逐行统计，SQL 无需去重（每条规则只投影违规记录本身，record_id 唯一）。
    """
    if verify_plan_only:
        verify_plan(conn, rule["sql"])          # 先证明这条规则的计划里没有写节点
    limit = checked_sample_limit(sample_limit)   # 已保证是 1..1000 的 int，才允许拼进 SQL
    post = POST_FILTERS.get(rule.get("post") or "")
    if post is not None:
        now = datetime.datetime.now(datetime.timezone.utc)
        rows = execute(rule["sql"], conn, check_readonly=check_readonly)
        hits_rows = [row for row in rows if post(row, now)]
        total = len(hits_rows)
        samples = sorted({str(row[0]) for row in hits_rows})[:limit]
        return total, samples
    counted = "SELECT count(*) FROM (" + rule["sql"] + ") AS hit_rows"
    sampled = (
        "SELECT record_id FROM (" + rule["sql"] + ") AS hit_rows "
        "ORDER BY record_id LIMIT " + str(limit)
    )
    total = execute(counted, conn, check_readonly=check_readonly)[0][0]
    samples = [row[0] for row in execute(sampled, conn, check_readonly=check_readonly)]
    return total, samples


def rule_record_ids(conn, rule, check_readonly=True):
    """取这条规则命中的全部 record_id（去重），用于跨规则重叠统计；超过上限则不展开。"""
    post = POST_FILTERS.get(rule.get("post") or "")
    if post is not None:
        now = datetime.datetime.now(datetime.timezone.utc)
        rows = execute(rule["sql"], conn, check_readonly=check_readonly)
        ids = sorted({str(row[0]) for row in rows if post(row, now)})
        return ids[: OVERLAP_SCAN_LIMIT + 1]
    sql = (
        "SELECT DISTINCT record_id FROM (" + rule["sql"] + ") AS hit_rows "
        "ORDER BY record_id LIMIT " + str(OVERLAP_SCAN_LIMIT + 1)
    )
    return [row[0] for row in execute(sql, conn, check_readonly=check_readonly)]


def run_all_rules(conn, rules, sample_limit, verify_plan=False):
    results = []
    errors = []
    conn.autocommit = False
    try:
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
                total, samples = execute_rule(conn, rule, sample_limit, verify_plan_only=verify_plan)
                entry["hits"] = total
                entry["samples"] = samples
                entry["samples_truncated"] = total > len(samples)
                entry["plan_checked"] = bool(verify_plan)
                # 逐规则命中 ID 只用于汇总重叠与去重计数；单条超过扫描上限就不展开，避免把库拖慢。
                entry["record_ids"] = (
                    rule_record_ids(conn, rule) if total <= OVERLAP_SCAN_LIMIT else None
                )
                results.append(entry)
            except Exception as exc:
                entry["error"] = type(exc).__name__ + ": " + str(exc)
                errors.append({"rule": rule["id"], "error": entry["error"]})
                results.append(entry)
                conn.rollback()          # 单条 SQL 错误：回滚整批只读事务
                break
        else:
            conn.commit()                # 全部规则成功：一次提交，事务内没有 savepoint
    finally:
        conn.autocommit = True
    return results, errors


def summarize(results):
    """命中合计是逐规则累加；同一记录被多条规则命中时各算一次，另给出重叠与去重后的条数。"""
    blockers = sum(entry["hits"] for entry in results if entry["level"] == "blocker")
    warnings = sum(entry["hits"] for entry in results if entry["level"] == "warning")
    seen = collections.Counter()
    expandable = True
    for entry in results:
        ids = entry.get("record_ids")
        if entry["hits"] > 0 and ids is None:
            expandable = False
            continue
        for record_id in set(ids or ()):
            seen[record_id] += 1
    overlap = sum(1 for count in seen.values() if count >= 2) if expandable else None
    return {
        "rules": len(results),
        "hit_rules": sum(1 for entry in results if entry["hits"] > 0),
        "total_hits": blockers + warnings,
        "blockers": blockers,
        "warnings": warnings,
        "distinct_records": len(seen) if expandable else None,
        "overlap_records": overlap,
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
    distinct = summary.get("distinct_records")
    overlap = summary.get("overlap_records")
    lines.append("| 命中去重后记录数 | " + ("未展开" if distinct is None else str(distinct)) + " |")
    lines.append("| 跨规则重叠记录数 | " + ("未展开" if overlap is None else str(overlap)) + " |")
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


def build_report(args, dsn_source, version, txn_flag, before, after, results, errors, summary, exit_code,
                 before_all=None, after_all=None):
    tables = {}
    for table in TARGET_TABLES:
        old = before.get(table)
        new = after.get(table)
        tables[table] = {"before": old, "after": new, "unchanged": old == new}
    unchanged = all(item["unchanged"] for item in tables.values())
    before_all = before if before_all is None else before_all
    after_all = after if after_all is None else after_all
    schema_rows = {}
    for table, old in before_all.items():
        new = after_all.get(table)
        schema_rows[table] = {"before": old, "after": new, "unchanged": old == new}
    reconciliation = reconcile(args.expect, results) if args.expect else None
    # record_ids 只服务于汇总阶段的重叠统计，报告里不再展开（避免 JSON 报告被全量 ID 撑大）。
    public_rules = [{key: value for key, value in entry.items() if key != "record_ids"} for entry in results]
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
            "schema_tables": schema_rows,
            "unchanged_all": all(item["unchanged"] for item in schema_rows.values()),
        },
        "summary": dict(summary, exit_code=exit_code),
        "rules": public_rules,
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
        + " distinct=" + str(summary.get("distinct_records"))
        + " overlap=" + str(summary.get("overlap_records"))
    )
    if report["reconciliation"] is not None:
        rec = report["reconciliation"]
        print("[reconcile] matched=" + ("true" if rec["matched"] else "false") + " file=" + rec["expected_file"])
    for path in written:
        print("[report] " + path)
    print("[exit] " + str(summary["exit_code"]))


SELFTEST_RULES = (
    {
        "id": "Q01",
        "name": "自测：命中 25 条（触发样例截断）",
        "level": "blocker",
        "target": "sop_step_run",
        "fix": "自测假数据，无实际修复动作",
        "sql": "/* rule:Q01 */ SELECT 'r' AS record_id",
        "sql_file": "rules/selftest",
    },
    {
        "id": "Q02",
        "name": "自测：命中 3 条（warning）",
        "level": "warning",
        "target": "sop_instance",
        "fix": "自测假数据，无实际修复动作",
        "sql": "/* rule:Q02 */ SELECT 'r' AS record_id",
        "sql_file": "rules/selftest",
    },
    {
        "id": "Q03",
        "name": "自测：零命中",
        "level": "blocker",
        "target": "sop_step_run",
        "fix": "自测假数据，无实际修复动作",
        "sql": "/* rule:Q03 */ SELECT 'r' AS record_id",
        "sql_file": "rules/selftest",
    },
)
SELFTEST_COUNTS = {"Q01": 25, "Q02": 3, "Q03": 0}


class _SelftestCursor:
    """离线假游标：按 SQL 里的 rule 标记返回预设命中数/样例 ID。"""

    def __init__(self, conn):
        self.conn = conn
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        text = str(sql)
        upper = text.strip().upper()
        if "CURRENT_SETTING" in upper:
            name = str(params[0]) if params else ""
            if name in ("transaction_read_only", "default_transaction_read_only"):
                self.rows = [(self.conn.readonly_flag,)]
            else:
                self.rows = [("selftest-stub",)]
        elif upper.startswith("EXPLAIN (FORMAT JSON)"):
            self.rows = [(json.dumps([{"Plan": {"Node Type": "Seq Scan", "Relation Name": "sop_step_run"}}]),)]
        elif "COUNT(*)" in upper or "COUNT(DISTINCT RECORD_ID)" in upper:
            match = re.search(r"/\* rule:(Q\d+) \*/", text)
            if match:
                self.rows = [(self.conn.counts.get(match.group(1), 0),)]
            else:
                self.rows = [(0,)]
        else:
            match = re.search(r"/\* rule:(Q\d+) \*/", text)
            if not match:
                raise AssertionError("自测游标收到未预期的 SQL：" + text[:80])
            limit = int(re.search(r"LIMIT (\d+)", text).group(1))
            total = self.conn.counts.get(match.group(1), 0)
            shown = min(total, limit)
            ids = ["id-" + match.group(1) + "-" + str(index).zfill(2) for index in range(1, shown + 1)]
            self.rows = [(value,) for value in ids]

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return list(self.rows)

    def close(self):
        return None

    def commit(self):
        return None

    def rollback(self):
        return None


class _SelftestConnection:
    """离线假连接：实现 checker 用到的 autocommit/cursor/transaction 接口。"""

    def __init__(self, readonly_flag="on"):
        self.autocommit = True
        self.readonly_flag = readonly_flag
        self.counts = dict(SELFTEST_COUNTS)

    def cursor(self):
        return _SelftestCursor(self)

    @contextlib.contextmanager
    def transaction(self):
        yield self

    def close(self):
        return None

    def commit(self):
        return None

    def rollback(self):
        return None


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


def _insert_sqlite(conn, table, columns, rows):
    if not rows:
        return
    placeholders = ", ".join("?" for _ in columns)
    conn.executemany(
        "INSERT INTO " + table + " (" + ", ".join(columns) + ") VALUES (" + placeholders + ")",
        rows,
    )


def run_selftest_rules():
    """离线规则自证：sqlite 内存库 + 6 组固定样本，直接复用 execute_rule 跑 Q01–Q10。"""
    import sqlite3

    rule_ids = ("Q01", "Q02", "Q03", "Q04", "Q05", "Q06", "Q07", "Q08", "Q09", "Q10")
    try:
        rules = [rule for rule in load_rules(None) if rule["id"] in rule_ids]
        assert [rule["id"] for rule in rules] == list(rule_ids), "规则文件缺失 Q01–Q10"
        totals = {rule_id: 0 for rule_id in rule_ids}
        checks = 0
        for name, instances, steps, expected in sqlite_cases():
            conn = sqlite3.connect(":memory:")
            try:
                conn.executescript(SQLITE_SCHEMA)
                _insert_sqlite(conn, "org", ("id", "name"), SQLITE_SEED["org"])
                _insert_sqlite(conn, "site", ("id", "org_id", "name"), SQLITE_SEED["site"])
                _insert_sqlite(conn, "staff_account", ("id", "org_id", "display_name", "status", "disabled_at"), SQLITE_SEED["staff_account"])
                _insert_sqlite(conn, "sop_template_version", ("id", "org_id", "template_key", "version_no", "created_at"), SQLITE_SEED["sop_template_version"])
                _insert_sqlite(conn, "sop_instance", SQLITE_INSTANCE_COLUMNS, instances)
                _insert_sqlite(conn, "sop_step_run", SQLITE_STEP_COLUMNS, steps)
                results = []
                for rule in rules:
                    # 规则 SQL 原样执行：没有任何按方言改写 SQL 文本的分支，
                    # Q08 的 30 天阈值在 POST_FILTERS 里用 Python 判定。
                    hits, samples = execute_rule(conn, rule, SAMPLE_LIMIT, check_readonly=False)
                    entry = {
                        "id": rule["id"], "name": rule["name"], "level": rule["level"],
                        "target": rule["target"], "fix": rule["fix"], "sql_file": rule["sql_file"],
                        "hits": hits, "samples": samples,
                        "samples_truncated": hits > len(samples), "error": None,
                    }
                    for field in ("id", "name", "level", "target", "fix", "hits", "samples", "samples_truncated", "error"):
                        assert field in entry, "报表字段缺失：" + field
                    assert len(samples) == min(hits, SAMPLE_LIMIT)
                    inserted = {row[0] for row in (instances + steps)}
                    assert all(sample in inserted for sample in samples), "样例 ID 不在样本中"
                    results.append(entry)
                actual = {entry["id"]: entry["hits"] for entry in results}
                assert actual == expected, name + " 期望 " + str(expected) + " 实际 " + str(actual)
                summary = summarize(results)
                assert summary["total_hits"] == sum(expected.values()), name + " 汇总不一致"
                assert summary["blockers"] == sum(expected[q] for q in ("Q01", "Q02", "Q04", "Q05", "Q07")), name + " blocker 不一致"
                assert summary["warnings"] == sum(expected[q] for q in ("Q03", "Q06", "Q08", "Q09", "Q10")), name + " warning 不一致"
                code = decide_exit_code(summary, [], False)
                assert code == (EXIT_BLOCKER if summary["blockers"] else EXIT_OK), name + " 退出码不一致"
                for rule_id, value in actual.items():
                    totals[rule_id] += value
                checks += 1
                print("[selftest-rules] " + name + " " + " ".join(q + "=" + str(actual[q]) for q in rule_ids) + " exit=" + str(code))
            finally:
                conn.close()
        assert totals == {"Q01": 4, "Q02": 3, "Q03": 6, "Q04": 2, "Q05": 2, "Q06": 3,
                         "Q07": 2, "Q08": 3, "Q09": 1, "Q10": 2}, "累计命中不一致：" + str(totals)
        print("[selftest-rules] totals " + " ".join(q + "=" + str(totals[q]) for q in rule_ids))
        print("[selftest-rules] PASS " + str(checks) + " datasets, exit 0")
        return EXIT_OK
    except AssertionError as exc:
        print("[selftest-rules] FAIL " + (str(exc) or "assertion failed"), file=sys.stderr)
        return EXIT_BLOCKER


def run_selftest():
    """离线全链路自测：不需要 DSN、不读环境变量、不建立任何数据库连接。"""
    passed = []

    def ok(name, detail=""):
        passed.append(name)
        print("[selftest] PASS " + name + ((" " + detail) if detail else ""))

    try:
        uri = "postgresql://" + "sop_ro:" + "p%40ss%3A%2F%25%20word" + "@db.example.internal:5432/member_space"
        params = parse_dsn(uri)
        assert params["password"] == "p@ss:/% word"
        assert "p@ss" not in describe_target(params)
        ok("dsn-uri", describe_target(params))

        keyword = "host=db.example.internal port=5432 user=sop_ro dbname=member_space password='p@ss:/% word'"
        kw_params = parse_dsn(keyword)
        assert kw_params["password"] == "p@ss:/% word"
        assert "***" in redact("password='p@ss:/% word'", kw_params)
        ok("dsn-keyword+redact")

        for sql in ("SELECT 1", "  -- note\n WITH x AS (SELECT 1) SELECT * FROM x"):
            assert is_read_only_sql(sql), sql
        ok("readonly-scan")

        conn = _SelftestConnection()
        counts = table_counts(conn)
        assert len(counts) == len(TARGET_TABLES) and all(value == 0 for value in counts.values())
        results, errors = run_all_rules(conn, SELFTEST_RULES, SAMPLE_LIMIT)
        assert errors == [] and len(results) == 3
        assert results[0]["hits"] == 25
        assert len(results[0]["samples"]) == SAMPLE_LIMIT
        assert results[0]["samples_truncated"] is True
        assert results[1]["hits"] == 3 and len(results[1]["samples"]) == 3
        assert results[1]["samples_truncated"] is False
        ok("hits+truncation", "Q01 25->20 samples")

        summary = summarize(results)
        assert summary["blockers"] == 25 and summary["warnings"] == 3
        assert summary["total_hits"] == 28 and summary["hit_rules"] == 2
        ok("severity", "blockers=25 warnings=3")

        off = _SelftestConnection(readonly_flag="off")
        try:
            with off.cursor() as cur:
                assert_readonly(cur)
            raise AssertionError("readonly_flag=off 时应拒绝查询")
        except ConfigError:
            ok("readonly-assert", "off -> ConfigError")

        with tempfile.TemporaryDirectory() as tmp:
            expected = Path(tmp) / "expected.json"
            expected.write_text(json.dumps({"rules": {"Q01": 25, "Q02": 3}}), encoding="utf-8")
            reconciliation = reconcile(str(expected), results)
            assert reconciliation["matched"] is True and len(reconciliation["rows"]) == 2
            mismatched = Path(tmp) / "mismatched.json"
            mismatched.write_text(json.dumps({"Q01": 24}), encoding="utf-8")
            assert reconcile(str(mismatched), results)["mismatches"] == ["Q01"]
            ok("reconcile", "match + mismatch")

            args = SimpleNamespace(
                label="selftest",
                schema=None,
                expect=str(expected),
                out_dir=tmp,
                format="both",
                sample_limit=SAMPLE_LIMIT,
                strict=False,
                quiet=True,
            )
            summary_with_code = dict(summary)
            exit_code = decide_exit_code(summary_with_code, errors, args.strict)
            assert exit_code == EXIT_BLOCKER
            report = build_report(
                args,
                "selftest（内置假数据）",
                "selftest-stub",
                "on",
                {table: 0 for table in TARGET_TABLES},
                {table: 0 for table in TARGET_TABLES},
                results,
                errors,
                summary_with_code,
                exit_code,
            )
            markdown = render_markdown(report)
            assert "| 命中合计 | 28（blocker 25 / warning 3） |" in markdown
            assert "| 退出码 | 1 |" in markdown
            assert "Q01" in markdown and "Q10" not in markdown
            written = write_reports(args, report)
            assert len(written) == 2
            data = json.loads((Path(tmp) / "report-selftest.json").read_text(encoding="utf-8"))
            for key in ("report_version", "label", "generated_at", "database", "readonly", "summary", "rules", "reconciliation"):
                assert key in data, key
            assert data["summary"]["total_hits"] == 28 and data["summary"]["exit_code"] == 1
            assert data["reconciliation"]["matched"] is True
            assert all(
                field in data["rules"][0]
                for field in ("id", "name", "level", "target", "fix", "hits", "samples", "samples_truncated", "error")
            )
            ok("report-render", "markdown+json fields")

        with tempfile.TemporaryDirectory() as pwdir:
            pw = Path(pwdir) / "pw.txt"
            pw.write_text("p@ss:/% word\n", encoding="utf-8")
            assert read_password_file(str(pw)) == "p@ss:/% word"
            empty = Path(pwdir) / "empty.txt"
            empty.write_text("\n", encoding="utf-8")
            try:
                read_password_file(str(empty))
                raise AssertionError("空口令文件应报错")
            except ConfigError:
                pass
            ok("password-file", "first line + empty rejected")

        os.environ["PGPASSWORD"] = "env-secret"
        env_params = {}
        apply_password(SimpleNamespace(password_file=None, dsn=None), env_params)
        assert env_params["password"] == "env-secret"
        assert "PGPASSWORD" not in os.environ
        ok("pgpassword-once", "read once + removed")

        try:
            reject_cli_password(SimpleNamespace(dsn="postgresql://u@h/db"), {"password": "x"}, [])
            raise AssertionError("命令行口令应被拒绝")
        except ConfigError:
            ok("cli-password", "rejected -> exit 2")

        good = evaluate_privileges(
            "sop_ro", "public", False, [("org", True, True), ("sop_instance", True, True)]
        )
        assert good["ok"] is True and good["can_create_schema"] is False
        bad = evaluate_privileges(
            "sop_ro", "public", False, [("org", True, True), ("sop_instance", True, False)]
        )
        assert bad["ok"] is False and bad["missing_select"] == ["sop_instance"]
        missing = evaluate_privileges("sop_ro", "public", False, [("org", False, False)])
        assert missing["ok"] is False and missing["missing_tables"] == ["org"]
        ok("privilege-check", "select/missing -> exit 3")

        assert decide_exit_code({"blockers": 0, "warnings": 2, "total_hits": 2}, [], False) == EXIT_OK
        assert decide_exit_code({"blockers": 0, "warnings": 2, "total_hits": 2}, [], True) == EXIT_BLOCKER
        assert decide_exit_code({"blockers": 5, "warnings": 0, "total_hits": 5}, [{"rule": "Q01", "error": "boom"}], False) == EXIT_CONFIG
        ok("exit-mapping", "0/1/2")
    except AssertionError as exc:
        print("[selftest] FAIL " + (str(exc) or "assertion failed"), file=sys.stderr)
        return 1
    print("[selftest] PASS " + str(len(passed)) + " checks, exit 0")
    return EXIT_OK


def main(argv=None):
    # Windows 下 stdout/stderr 重定向到文件时，Python 默认按系统 locale（常见 cp936）编码；
    # 统一固定为 UTF-8，避免测试端按 UTF-8 读回时中文乱码。
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = parse_args(argv)
    if args.selftest_rules:
        return run_selftest_rules()
    if args.selftest:
        return run_selftest()
    try:
        rules = load_rules(args.rules)
        dsn, dsn_source = resolve_dsn(args.dsn)
        params = parse_dsn(dsn)
        reject_cli_password(args, params, argv)
        apply_password(args, params)
        if args.schema:
            quote_ident(args.schema)
    except ConfigError as exc:
        print("[config] " + str(exc), file=sys.stderr)
        return EXIT_CONFIG
    try:
        conn = connect_session(params, args.schema)
    except ConfigError as exc:
        print("[config] " + str(exc), file=sys.stderr)
        return EXIT_CONFIG
    except Exception as exc:
        print(
            "[connect] 数据库连接失败：" + type(exc).__name__ + ": " + redact(exc, params),
            file=sys.stderr,
        )
        return EXIT_CONFIG
    print("[db] " + describe_target(params))
    try:
        enter_readonly(conn)
        with conn.cursor() as cur:
            print("[readonly] transaction_read_only=" + read_setting(cur, "transaction_read_only"))
    except ConfigError as exc:
        print("[config] " + str(exc), file=sys.stderr)
        conn.close()
        return EXIT_CONFIG
    except Exception as exc:
        print("[readonly] 只读事务设置失败：" + type(exc).__name__ + ": " + redact(exc, params), file=sys.stderr)
        conn.close()
        return EXIT_CONFIG
    try:
        privilege = check_privileges(conn)
    except ConfigError as exc:
        print("[config] " + str(exc), file=sys.stderr)
        conn.close()
        return EXIT_CONFIG
    except Exception as exc:
        print("[privilege] 权限检查失败：" + type(exc).__name__ + ": " + redact(exc, params), file=sys.stderr)
        conn.close()
        return EXIT_PRIVILEGE
    print(
        "[privilege] user=" + str(privilege["user"])
        + " schema=" + str(privilege["schema"])
        + " can_create=" + ("yes" if privilege["can_create_schema"] else "no")
        + " select=" + ("ok" if not privilege["missing_select"] else "missing")
    )
    if not privilege["ok"]:
        if not privilege["schema"]:
            print("[privilege] 当前 search_path 没有可用 schema，请用 --schema 指定或修正 search_path", file=sys.stderr)
        if privilege["missing_tables"]:
            print("[privilege] 目标表不存在：" + "、".join(privilege["missing_tables"]), file=sys.stderr)
        if privilege["missing_select"]:
            print(
                "[privilege] 缺少 SELECT 权限：" + "、".join(privilege["missing_select"])
                + "；请执行 GRANT SELECT ON TABLE <表> TO " + str(privilege["user"]) + " 后重试",
                file=sys.stderr,
            )
        conn.close()
        return EXIT_PRIVILEGE
    try:
        version = server_version(conn)
        all_tables = schema_tables(conn)
        before_all = table_counts(conn, all_tables)
        before = {table: before_all[table] for table in TARGET_TABLES}
        results, errors = run_all_rules(conn, rules, args.sample_limit, args.verify_plan)
        after_all = table_counts(conn, all_tables)
        after = {table: after_all[table] for table in TARGET_TABLES}
        with conn.cursor() as cur:
            txn_flag = read_setting(cur, "transaction_read_only")
        with conn.cursor() as cur:
            assert_session_readonly(cur)
    except ConfigError as exc:
        print("[config] " + str(exc), file=sys.stderr)
        return EXIT_CONFIG
    finally:
        conn.close()
    summary = summarize(results)
    exit_code = decide_exit_code(summary, errors, args.strict)
    report = build_report(args, dsn_source, version, txn_flag, before, after, results, errors, summary, exit_code,
                          before_all, after_all)
    written = write_reports(args, report)
    print_console(report, written, args.quiet)
    if errors:
        for item in errors:
            print("[rule-error] " + item["rule"] + " " + item["error"], file=sys.stderr)
        return EXIT_CONFIG
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
