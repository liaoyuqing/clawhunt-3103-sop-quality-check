# SOP 执行数据质量检查脚本

复盘会前跑一遍，把 SOP 执行数据里会让复盘结论失真的问题先挑出来：10 条规则、Markdown + JSON 两份报告、blocker 存在时退出码 1，可直接挂进流水线。脚本只发 `SELECT`，运行前后各表行数不变。

## 目录

```text
check_sop_data_quality.py    检查脚本（唯一入口）
rules/                       10 条规则，一条一个 .sql，文件头写 id/name/level/target/fix
fixtures/schema.sql          最小桩表结构（org / site / staff_account / sop_template_version / sop_instance / sop_step_run）
fixtures/datasets.py         三份虚构数据集的构造函数（干净 / 埋错 / 只有 warning）
fixtures/populate_bad.py     载入埋错数据集（另有 populate_clean.py / populate_warnings.py）
fixtures/expected/           每份数据集的期望命中数，用于 --expect 对账
tests/                       四项验收对应的 pytest 用例；test_offline_selftest.py 为不连库的离线用例
docs/rules.md                10 条规则的判定口径与边界
docs/checks/                 实跑证据：三份报告、退出码、行数快照、对账表
scripts/make_evidence.py     一键重跑并刷新 docs/checks
scripts/plan_check.py       运行时计划校验证据：EXPLAIN 只出计划不执行，逐条规则前后行数快照
scripts/anon_check.sh       匿名可读自检：codeload zip 与 raw README 都必须是 200
```

## 环境

- Python 3.10 及以上（用到 `str | None` 之外的写法也兼容 3.10）。
- PostgreSQL 16，`psycopg` 3.x（走 `psycopg[binary]`，无需本机编译）。
- 一个能建 schema 的数据库账号即可；脚本本身只需要 `SELECT` 权限。

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
# 跑测试再加：
pip install -r requirements-dev.txt
```

## 无数据库也能跑

不连数据库、不读连接串，先把统计/样例截断/级别/对账/报告渲染（Markdown+JSON）/退出码全链路跑一遍：

```bash
python check_sop_data_quality.py --selftest
# 最后一行：[selftest] PASS 13 checks, exit 0

python check_sop_data_quality.py --selftest-rules
# 6 组固定样本跑 Q01–Q10；bad 组 Q01=3 Q02=2 Q03=4 Q04=2 Q05=2 Q06=2 Q07=2 Q08=3 Q09=1 Q10=2
# 最后一行：[selftest-rules] PASS 6 datasets, exit 0

python -m pytest -q -m "not db"
# 43 passed, 50 deselected
```

`--selftest` 用内置假查询结果驱动与真实运行相同的统计/样例/级别/对账/报告/退出码代码；`--selftest-rules` 直接读取仓库内 `fixtures/offline/*.sql`（6 组确定性样本，见下节），用标准库 sqlite3 建内存库后复用产品代码的 `execute()` / `execute_rule()` 跑 Q01–Q10 并断言逐条命中、样例与报表字段。两者都不打开 socket，也不读 `SOP_DB_DSN`；数据库相关用例都标了 `db` 标记，离线时用 `-m "not db"` 跳过。

## 离线样本（可复现）

`fixtures/offline/` 里提交的是 clean、bad、null、soft-delete、cancelled、out-of-range 六组样本（.sql 文本，人可读）与 `expected.json`；`--selftest-rules` 只读这些文件，**不在运行时生成**。

```bash
python scripts/make_fixtures.py --seed 20261210   # 重新生成，输出与仓库文件逐字节一致
# sha256=e0011f1f8e877fce17a1fbb1f04922a053a794913e713cab42b51cdc0d315211 files=7 seed=20261210
```

时间列以 UTC ISO-8601 文本写盘，装载时转成 Unix 秒（SQLite 没有 timestamptz）。Q08 在 SQL 内用 `EXTRACT(EPOCH FROM (finished_at - started_at)) > :window` 归一成整数秒；SQLite 仅此一处声明式改写（去掉 SQLite 不支持的 `EXTRACT(EPOCH FROM …)` 包装，减法本身即秒数差），单位与判定同义。`tests/test_offline_selftest.py` 会比对生成结果与仓库文件逐字节一致。

## 连接串

连接串只从环境变量 `SOP_DB_DSN`（或 `--dsn`）读取，不写进代码、报告和日志。报告里只记「来自环境变量」或「来自命令行」。

口令来源按优先级：`--password-file <文件>`（首行，去尾部空白）→ `SOP_DB_DSN` 里的完整连接串（含口令）→ `PGPASSWORD` 环境变量（标准 libpq 变量）→ `~/.pgpass`。脚本只在建立连接前读取 `PGPASSWORD` 一次并立即从进程环境移除，后续日志、报表、异常栈与子进程都拿不到它。检测到 `--dsn` 内含口令、或命令行参数里出现 `password=` 时直接退出码 2，避免口令进 shell 历史与进程列表。

连接串用 `psycopg.conninfo.conninfo_to_dict` 解析，支持 `postgresql://` URI 与 `keyword=value` 两种写法，不做手工切分。口令含 `@ : / %` 或空格时：URI 写法按百分号编码（例如 `p%40ss`），keyword 写法用单引号包住（例如 `password='p@ss:/% word'`）。日志与错误信息只显示 `user/host/port/dbname`，口令一律不回显、不落盘。

```bash
export SOP_DB_DSN='postgresql://checker@db.example.internal:5432/member_space'
# Windows PowerShell: $env:SOP_DB_DSN = 'postgresql://checker@db.example.internal:5432/member_space'
```

## 快速开始

先建桩表并载入一份埋错数据集（演示与测试用，生产环境不用这一步）：

```bash
python fixtures/populate_bad.py --schema t3103_demo
```

再跑检查：

```bash
python check_sop_data_quality.py --schema t3103_demo --out-dir docs/checks --label bad \
    --expect fixtures/expected/bad.json
```

屏幕输出（节选，真实运行结果）：

```text
[Q01] blocker hits=3    samples=3   HIT
[Q02] blocker hits=2    samples=2   HIT
[Q03] warning hits=4    samples=4   HIT
[Q04] blocker hits=2    samples=2   HIT
[Q05] blocker hits=2    samples=2   HIT
[Q06] warning hits=2    samples=2   HIT
[Q07] blocker hits=2    samples=2   HIT
[Q08] warning hits=3    samples=3   HIT
[Q09] warning hits=1    samples=1   HIT
[Q10] warning hits=2    samples=2   HIT
[summary] rules=10 hit_rules=10 hits=23 blockers=11 warnings=12
[reconcile] matched=true file=fixtures/expected/bad.json
[exit] 1
```

`out/` 或 `--out-dir` 下会得到 `report-bad.md` 与 `report-bad.json`：汇总表 + 逐条明细（级别、命中数、样例记录 ID 最多 20 条、修复建议）+ 只读核对表 + 对账表。

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--dsn` | 空 | 连接串；缺省读 `SOP_DB_DSN`，两者都没有时退出码 2 |
| `--schema` | 空 | 把检查限定在一个 schema；不传则用连接默认 schema |
| `--out-dir` | `out` | 报告输出目录 |
| `--label` | `run` | 报告文件名标签，默认产出 `report-run.md` / `report-run.json` |
| `--rules` | 全部 | 只跑指定规则，逗号分隔，如 `Q01,Q05` |
| `--format` | `both` | `md` / `json` / `both` |
| `--expect` | 空 | 期望命中数 JSON，用于埋入数与命中数对账 |
| `--sample-limit` | 20 | 每条规则输出的样例记录 ID 上限 |
| `--strict` | 关 | warning 也按失败处理（退出码 1） |
| `--quiet` | 关 | 不打印逐条结果，只打印汇总 |
| `--selftest` | 关 | 离线自测：不连数据库、不读连接串，跑通统计/样例/级别/对账/报告/退出码全链路 |
| `--selftest-rules` | 关 | 离线规则自证：sqlite 内存库 + 6 组样本，复用规则执行函数跑 Q01–Q10 |
| 计划校验 | 恒开 | PostgreSQL 路径每条规则执行前先跑 `EXPLAIN (FORMAT JSON)` 校验计划里没有写节点；没有开关可关闭（`--verify-plan` 已移除） |
| `--password-file` | 空 | 从文件首行读取口令；拒绝命令行口令 |

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 没有 blocker（只有 warning 也算通过） |
| 1 | 存在 blocker；或加了 `--strict` 且存在 warning |
| 2 | 配置或规则问题：没有连接串、连不上库、schema 名非法、规则文件头损坏、未知规则编号、命令行携带口令 |
| 3 | 连库后前置检查失败：目标表缺失，或当前角色缺少目标表的 `SELECT` 权限 |

退出码就是流水线的闸门：`set -e` 或 `bash -e` 下直接失败，不需要再解析报告。

## 只读保证

六道闸，缺一不可：

0. **会话设置全部走连接参数**：`connect(..., options='-c default_transaction_read_only=on -c statement_timeout=60000 -c search_path=…')`，连上即只读，进程内不发 `SET`；连接上的写操作由 PostgreSQL 直接拒绝。
1. **权限自检也跑在只读事务里**：`SELECT current_user, current_schema(), has_schema_privilege(current_schema(), 'CREATE')`，再逐表 `to_regclass` 判存在、`has_table_privilege(<表>, 'SELECT')` 判可读；缺表或缺 `SELECT` 时打印缺哪张表/哪项权限并以退出码 3 结束，此时一条规则都没执行。自检本身只有 SELECT，会话已是只读，不存在先后副作用。`CREATE` 只提示不阻断——本工具只读，推荐的只读角色没有 `CREATE` 是预期。
2. **每个查询前断言**：每次 `SELECT` 前先用 `SELECT current_setting('transaction_read_only')` 读标志，不是 `on` 就以退出码 2 中止，避免连接池或中间件把会话重置回可写。
3. **角色层兜底 + 静态扫描**：生产环境建议用只读角色运行（见下），并在规则加载时只允许 `SELECT` / `WITH` 开头；`tests/test_readonly.py` 同时扫描脚本与 10 个规则文件里的写关键字。
4. **运行时计划校验（默认、不可关闭）**：PostgreSQL 路径在每条规则执行前跑 `EXPLAIN (FORMAT JSON)`（不带 `ANALYZE`，只生成计划不跑语句），递归收集 `Node Type`，命中 `ModifyTable/Insert/Update/Delete/Merge` 就以 `ConfigError` 拒绝。静态首词检查只认 `SELECT`/`WITH`，会放行 `WITH d AS (DELETE …) SELECT …` 这类 CTE 写语句；计划校验补上这个洞。反向用例实测见 `docs/checks/readonly-guard.txt`，正向行数快照见 `docs/checks/plan-check.txt`。
5. **SQL 拼装边界**：规则 SQL 只从仓库内 `rules/*.sql` 扫描，逐条校验父目录与只读首词，不接受命令行/环境变量路径；唯一的动态拼接量 `sample_limit` 由 `checked_sample_limit` 限定为 1..1000 的 int，非整数或越界直接退出码 2。装进连接参数 `options=-c search_path=…` 前先按白名单校验 schema 名（只允许 `^[A-Za-z_][A-Za-z0-9_]*$`，否则直接退出码 2）。

建议的只读角色（口令用 psql 的 `\password` 交互设置，不写进连接串、不提交到仓库）：

```sql
CREATE ROLE sop_ro LOGIN;
GRANT CONNECT ON DATABASE member_space TO sop_ro;
GRANT USAGE ON SCHEMA public TO sop_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO sop_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO sop_ro;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public FROM sop_ro;
-- 然后在 psql 里执行：\password sop_ro
```

测试覆盖：`test_readonly.py` 用与脚本相同的连接参数（`-c default_transaction_read_only=on`）执行 `INSERT INTO sop_instance DEFAULT VALUES`，断言被 PostgreSQL 拒绝且 SQLSTATE 为 `25006` 或 `42501`；同时核对运行前后 6 张表的行数与 `pg_stat` 写计数均不变，并静态断言脚本里没有 `SET`/`SHOW` 语句。
## 规则表

| 编号 | 名称 | 级别 | 对象 |
| --- | --- | --- | --- |
| Q01 | 步骤结束时间早于开始时间 | blocker | sop_step_run |
| Q02 | 已完成实例缺少结束时间 | blocker | sop_instance |
| Q03 | 跳过步骤原因为空 | warning | sop_step_run |
| Q04 | 同一实例同一步骤存在多条未取消记录 | blocker | sop_step_run |
| Q05 | 已完成实例仍有待处理步骤 | blocker | sop_step_run |
| Q06 | 步骤截止时间早于实例创建时间 | warning | sop_step_run |
| Q07 | 步骤负责人指向已停用账号 | blocker | sop_step_run |
| Q08 | 单步耗时超过 30 天 | warning | sop_step_run |
| Q09 | 实例引用的模板版本不存在 | warning | sop_instance |
| Q10 | 实例站点不属于该组织 | warning | sop_instance |

判定口径、边界与修复建议见 [docs/rules.md](docs/rules.md)；Q08 把 30 天阈值作为绑定参数（`:window` / `:cutoff`）传进 SQL，并在 SQL 内用 `EXTRACT(EPOCH FROM (finished_at - started_at)) > :window` 显式归一到整数秒，规则 SQL 里没有 `interval` / `now()`；**两方言比较的都是整数秒**（PG 绑整数秒 + timestamptz，SQLite 绑整数秒/epoch，且 SQLite 只有 Q08 一处已声明的 `EXTRACT(EPOCH …)` 包装改写，片段缺失即报错）。命中口径是「一行命中 = 一条违规记录行」，按坏行逐条计数、不按实例去重，所以命中数与埋入数可以一一对账。级别口径：会让复盘结论明显失真的记 blocker（Q01/Q02/Q04/Q05/Q07 五条，埋错集共命中 11 条），只让个别指标偏差的记 warning（Q03/Q06/Q08/Q09/Q10 五条，埋错集共命中 12 条），合计 23 条命中。

## 埋入数对账

`fixtures/expected/bad.json` 形如：

```json
{
  "dataset": "bad",
  "rules": {"Q01": 3, "Q02": 2, "Q03": 4, "Q04": 2, "Q05": 2, "Q06": 2, "Q07": 2, "Q08": 3, "Q09": 1, "Q10": 2}
}
```

`--expect` 会逐条比对，报告里多出「埋入数与命中数对账」表；不一致时 `reconciliation.matched` 为 `false`，`mismatches` 列出对不上的规则编号。

## 三份数据集

| 数据集 | 载入命令 | 规模 | 期望结果 |
| --- | --- | --- | --- |
| 干净 | `python fixtures/populate_clean.py --schema t3103_demo` | 4 实例 / 9 步骤 | 全部 0 命中，退出码 0 |
| 埋错 | `python fixtures/populate_bad.py --schema t3103_demo` | 18 实例 / 36 步骤 | 23 命中（blocker 11 / warning 12），退出码 1 |
| 只有 warning | `python fixtures/populate_warnings.py --schema t3103_demo` | 5 实例 / 11 步骤 | 只含 warning 级缺陷，期望 2 条命中，退出码 0 |

数据全部虚构：组织名是「虚构示例空间」，人名是「示例员工」，ID 由固定命名空间的 uuid5 生成，重复载入结果一致。载入脚本按 `--schema` 建一次性 schema 并写入桩表，不会碰 `public`。

## 测试

```bash
export SOP_DB_DSN='postgresql://checker@db.example.internal:5432/member_space'
python -m pytest tests -q          # 全部 93 条
python -m pytest tests -q -m "not db"   # 离线 43 条，不需要数据库
```

50 条数据库用例覆盖四项验收：`test_rule_hits.py`（10 条规则逐条命中数、样例落在埋入记录上、样例上限 20、对账不一致路径、干净集零命中）、`test_exit_codes.py`（干净 0 / blocker 1 / 只有 warning 0 / `--strict` 1 / 缺 DSN 2 / 未知规则 2 / 权限不足 3 且已进只读事务、一条规则未跑 / 格式开关）、`test_readonly.py`（行数不变、全 schema 逐表行数不变、只读事务拒绝写、`pg_stat` 写计数不动、静态扫描、规则首词、规则改写 PUT/INSERT 被拒、默认每条规则都有计划校验、CTE 写语句被计划校验与只读事务两层拒绝且行数不变）、`test_null_handling.py`（NULL 与空串、软删除、取消态不被误判）、`test_dialect_parity.py`（同一份 bad 数据集在 PG16 与 SQLite 上逐规则命中数一致）。每个用例建一个 `t3103_t_<随机>` schema，结束先按依赖反序删表、再删 schema（不带级联删除）。另有 43 条离线用例（`test_offline_selftest.py`）：连接串解析（含 `@ : / %` 与空格口令、URI 与 keyword 两种写法）、口令脱敏、只读语句扫描、假数据命中与样例截断、报告字段完整性、退出码映射、`--selftest` / `--selftest-rules` 子进程实跑、规则 SQL 无 interval/now 的静态守卫、SQLite 方言改写仅 Q08 一处且片段缺失即报错的回归守卫、Q05 按 pending 步骤行计数、Q08 阈值作为绑定参数、离线样本与仓库文件逐字节一致、口令文件（首行/空文件）、命令行口令拒绝、`PGPASSWORD` 读取一次即移除、权限判定（缺表/缺 SELECT/只读角色无 CREATE）。

没设 `SOP_DB_DSN` 时数据库相关用例自动 skip，离线用例照常跑。

## 接进流水线

复盘前定时跑，或在发布流水线里拦一道：

```bash
#!/usr/bin/env bash
set -euo pipefail
python check_sop_data_quality.py --out-dir artifacts/sop-quality --label pre-review --format both
# 退出码 1 = 有 blocker，流水线红灯，把 artifacts/sop-quality/report-pre-review.md 贴进复盘会材料
```

想让 warning 也拦流水线，加 `--strict`。只关心某几条规则时用 `--rules Q01,Q04,Q05`。

## 换成真实表结构

桩表只是最小契约。真实 S3-SOP 表上线后，三种做法任选：

1. 直接改 `rules/*.sql` 里的表名与列名（规则头的 `target` 只用于报告展示）。
2. 建一组同名视图把真实表映射成桩表形状，规则一行不改。
3. 复制一份 `rules/` 改成真实列名，用 `--rules` 或替换目录切换。

无论哪种，都要保留 `deleted_at`（软删除）与 `record_id` 第一列这两个约定。

## 证据

`docs/checks/` 是实跑产物，可用 `python scripts/make_evidence.py`（从 `SOP_DB_DSN` 读连接串）重新生成：

| 文件 | 内容 |
| --- | --- |
| `report-bad.md` / `.json` | 埋错数据集报告：23 命中、11/12、退出码 1、对账一致 |
| `report-clean.md` / `.json` | 干净数据集报告：全 0、退出码 0 |
| `report-warnings.md` / `.json` | 只有 warning 的数据集：Q03=2、退出码 0 |
| `exit-codes.txt` | 三份数据集的退出码与汇总 |
| `rowcount-before-after.txt` | 6 张表 × 3 份数据集的行数前后快照，delta 全 0 |
| `expected-vs-actual.txt` | 30 行对账明细（每份数据集 10 条规则） |
| `ac-states.log` | 三项验收标准的状态与对应证据路径 |
| `check-runs.log` | 三次运行的完整控制台输出 |
| `selftest.txt` | `--selftest` 离线自测的 PASS 行与退出码 |
| `selftest-rules.txt` | `--selftest-rules` 六组样本的 10 规则命中矩阵与退出码 |
| `privilege-check.txt` | 前置权限检查：正常角色与受限角色的实际输出、退出码 3 |
| `plan-check.txt` | 运行时计划校验下 10 条规则逐条 EXPLAIN (FORMAT JSON) 前后各表行数，delta 全 0 |
| `readonly-guard.txt` | 只读守卫反向用例：静态首词放行 CTE 写语句、计划出现 ModifyTable、`execute_rule()` 拒绝、直写被只读事务拒绝、行数不变 |
| `dialect-parity.txt` | 同一份 bad 数据集、同一份规则 SQL 在 PG16 与 SQLite 上的逐规则命中数对照，parity=ok |
| `pytest-offline.txt` / `pytest-summary.txt` | 离线 43 条与全部 93 条用例的计数与退出码 |

## 许可

本仓库为交付件，代码与虚构数据可自由用于本项目的验收与二次开发。
