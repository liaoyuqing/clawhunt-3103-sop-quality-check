# 规则说明：SOP 执行数据质量检查

本文件逐条说明 10 条检查规则的判定口径、级别依据、已知边界与修复建议。规则的权威实现是 `rules/` 目录下的 SQL，本文只做解释；两者冲突时以 SQL 为准。

## 检查对象与前提

检查围绕两张执行表：

- `sop_instance`：一次 SOP 实例（会员空间的一次复盘周期）。状态取值 `in_progress` / `completed` / `cancelled`。
- `sop_step_run`：实例下每个步骤的一次执行记录，`step_key` 标识步骤，`status` 取值 `pending` / `completed` / `skipped` / `cancelled`。

两张表都遵循统一约定：`id`、`org_id`、`site_id`、`created_at`、`created_by`、`updated_at`、`deleted_at`。**所有规则都只统计 `deleted_at IS NULL` 的行**：软删除的行属于历史留存，不参与复盘统计，也不该被当成数据质量问题。

每条规则返回一个 `record_id` 列（被判定有问题的记录 ID），脚本用 `SELECT count(DISTINCT record_id) FROM (规则) AS hit_rows` 取命中数，再用 `SELECT DISTINCT record_id ... ORDER BY record_id LIMIT 20` 取样例——规则 SQL 因 JOIN 放大行数时，同一记录只算一次。命中合计按规则逐条累加；`summary.distinct_records` 是全部命中记录的并集大小，`summary.overlap_records` 是被两条及以上规则同时命中的记录数。因此规则只允许 `SELECT` / `WITH`，不得有副作用，也不要在 SQL 里写 `LIMIT`——样例上限由脚本统一控制（`--sample-limit`）。

## 级别怎么定

只有两种级别：

- **blocker**：会让复盘结论明显失真，必须先修数据再开会。典型是时间倒挂、状态与步骤自相矛盾、责任人归属错误。
- **warning**：会让个别指标偏差，但不影响整体结论，可以带病复盘并在结论里注明。典型是跳过原因缺失、单步耗时异常、模板版本引用不上。

级别的效果只有一个：只要存在 blocker，脚本退出码为 1；只有 warning 时退出码仍为 0（要更严格可加 `--strict`，让 warning 也退出 1）。埋错数据集的分布是 blocker 11 条、warning 12 条。

## Q01 · 步骤结束时间早于开始时间

- 级别：blocker
- 判定：`finished_at < started_at`，两个时间都不为空才比较。
- 为什么是 blocker：时间倒挂说明写入链路、时区或人工补录至少有一处错了，任何基于耗时的指标（平均时长、逾期率）都不可信。
- 边界：只有一端有值不算命中（未完成的步骤有 `started_at` 没 `finished_at` 是正常的）；相等不算倒挂。
- 修复：以来源系统审计日志核对真实时间戳；无法判定先后时标为待人工复核，不要直接改写原始时间。

## Q02 · 已完成实例缺少结束时间

- 级别：blocker
- 判定：`status = 'completed' AND finished_at IS NULL`。
- 为什么是 blocker：复盘按完成时间切窗口、算周期时长，没有 `finished_at` 的实例会落到窗口外，直接少算完成量。
- 边界：`in_progress` / `cancelled` 的实例没有结束时间是正常的，不报。
- 修复：从步骤的最长 `finished_at` 回填；确实没走完的实例把状态改回 `in_progress`。

## Q03 · 跳过步骤原因为空

- 级别：warning
- 判定：`status = 'skipped'` 且 `skip_reason_code` 与 `skip_reason_text` 同时为空。
- 为什么是 warning：跳过是合法业务动作，缺原因只影响复盘时对「为什么没做」的归因，不影响完成率本身。
- 边界：代码或文本有一个非空就不算；全空格视为空（`trim` 后判断）；`cancelled` 的步骤不要求原因。
- 修复：要求执行人补一条原因；复盘前用模板原因批量回填并留痕。

## Q04 · 同一实例同一步骤存在多条未取消记录

- 级别：blocker
- 判定：按 `(instance_id, step_key)` 分组，未软删除且 `status <> 'cancelled'` 的行数大于 1。
- 为什么是 blocker：重复行会让完成率的分母和分子同时变大，复盘看到的「做了多少步」是虚的。
- 边界：`cancelled` 的行是重跑留痕，不参与计数；软删除的行不参与计数；两条都 `cancelled` 不算重复。
- 修复：保留一条有效记录，其余改为 `cancelled` 并写明原因；重跑步骤前先关闭上一轮记录。

## Q05 · 已完成实例仍有待处理步骤

- 级别：blocker
- 判定：实例 `status = 'completed'`，且它下面存在未软删除、`status = 'pending'` 的步骤。返回 `record_id` 是实例 ID。
- 为什么是 blocker：实例说完成了、步骤还没做完，两者必有一个是错的，复盘结论无法同时采信。
- 边界：一个实例有多个 pending 步骤也只算一条命中（问题在实例级别），这就是样例里看到实例 ID 而不是步骤 ID 的原因。
- 修复：核对实例状态与步骤状态谁是准的；步骤没做完就把实例回退为 `in_progress`。

## Q06 · 步骤截止时间早于实例创建时间

- 级别：warning
- 判定：步骤 `due_at < 实例 created_at`，两个时间都不为空才比较。
- 为什么是 warning：说明模板里的截止时间是写死的而不是按实例创建时间推算，逾期率会被系统性高估，但单条数据本身不一定错。
- 边界：`due_at` 为空不报。
- 修复：模板 `due_at` 按实例创建时间推算；批量重算逾期判定。

## Q07 · 步骤负责人指向已停用账号

- 级别：blocker
- 判定：`assignee_id` 非空，且对应 `staff_account.status <> 'active'`（含账号行已不存在的情况）。
- 为什么是 blocker：责任人停用意味着这步实际上没人负责，按人汇总的复盘会张冠李戴。
- 边界：`assignee_id` 为空不报（未分配是流程设计问题，不是数据错）；账号软删除或查不到会命中。
- 修复：把在办步骤转派给在职负责人；历史步骤保留原负责人但标注移交。

## Q08 · 单步耗时超过 30 天

- 级别：warning
- 判定：两个分支的并集——`finished_at - started_at > interval '30 days'`（已完成但耗时超 30 天）**或** `now() - started_at > interval '30 days'`（还没点完成、但相对今天已经超期 30 天以上）。
- 为什么是 warning：可能是真的拖了很久（业务事实），也可能是有人忘了点完成（数据问题），需要人看一眼才能定性。
- 为什么必须带未完成分支：只看 `finished_at - started_at` 时，`started_at` 很久以前、`finished_at` 仍为空的在办步骤永远命不中——而这恰恰是复盘前最该挑出来的卡单。旧口径下这类步骤完全不可见。
- 边界：`started_at` 为空不比较（没开始的步骤没有耗时）；恰好 30 天不算超过；`status = 'cancelled'` 与软删除的行不参与。阈值写在 SQL 里，改阈值改这一条即可。
- 修复：逐条确认；忘了点完成的按实际时间修正，真拖很久的写进复盘结论作为流程瓶颈。

## Q09 · 实例引用的模板版本不存在

- 级别：warning
- 判定：`version_no` 为空，或同一 `org_id` + `template_key` 下找不到该 `version_no` 的模板版本行。
- 为什么是 warning：这类实例在按模板版本分组时会被漏掉，但不影响实例本身的完成情况。
- 边界：版本行被软删除也算不存在；`version_no` 为空按不存在处理。
- 修复：归档被删版本，或把实例 `version_no` 纠正到实际发布的版本。

## Q10 · 实例站点不属于该组织

- 级别：warning
- 判定：实例的 `site_id` 在 `site` 表里找不到，或找到的站点 `org_id` 与实例 `org_id` 不一致。
- 为什么是 warning：跨组织引用通常是同步链路写错，按组织汇总时这条实例会落到错误的组织名下。
- 边界：站点行软删除按「不存在」处理；只看归属，不校验站点是否启用。
- 修复：纠正 `site_id` 或 `org_id`；先查同步链路的写入来源。

## 命中数怎么对账

`fixtures/expected/*.json` 记录每份数据集「埋进去多少条」。运行时加 `--expect fixtures/expected/bad.json`，报告里会多一张对账表，逐条比期望与实际；不一致的规则编号写进 `reconciliation.mismatches`，JSON 里 `matched` 为 `false`。这一层对账是给验收用的：埋错数据集必须全部对上，干净数据集必须全 0。

## 想改规则时注意什么

1. 只改 `rules/*.sql` 的正文，保留文件头 `-- id/name/level/target/fix` 五行，脚本靠它们填报告。
2. 规则主体必须是一条 `SELECT` 或 `WITH`，第一列命名 `record_id`；不要写 `LIMIT`，不要写多条语句。
3. 改完跑一次 `python -m pytest tests -q`，`tests/test_readonly.py` 会静态扫描规则与检查脚本，出现任何写语句关键字都会失败。
