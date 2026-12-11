# SOP 执行数据质量检查报告

| 项 | 值 |
| --- | --- |
| 报告标签 | warnings |
| 生成时间 | 2026-12-11T09:30:45+08:00 |
| 数据库 | PostgreSQL 16.16 |
| 模式 | t3103_ev_f232e484 |
| 只读事务 | on |
| 规则数 / 命中规则数 | 10 / 1 |
| 命中合计 | 2（blocker 0 / warning 2） |
| 命中去重后记录数 | 2 |
| 跨规则重叠记录数 | 0 |
| 退出码 | 0 |
| 连接串来源 | 环境变量 SOP_DB_DSN（连接串不写入报告） |

## 汇总

| 规则 | 名称 | 级别 | 命中数 | 样例数 | 样例记录 ID（最多 3 条） |
| --- | --- | --- | --- | --- | --- |
| Q01 | 步骤结束时间早于开始时间 | blocker | 0 | 0 | — |
| Q02 | 已完成实例缺少结束时间 | blocker | 0 | 0 | — |
| Q03 | 跳过步骤原因为空 | warning | 2 | 2 | d0d64bcc-79b6-52ff-9370-133a071867c3、f6a0c748-f870-5f66-b6c8-08e28db73b4b |
| Q04 | 同一实例同一步骤存在多条未取消记录 | blocker | 0 | 0 | — |
| Q05 | 已完成实例仍有待处理步骤 | blocker | 0 | 0 | — |
| Q06 | 步骤截止时间早于实例创建时间 | warning | 0 | 0 | — |
| Q07 | 步骤负责人指向已停用账号 | blocker | 0 | 0 | — |
| Q08 | 单步耗时超过 30 天 | warning | 0 | 0 | — |
| Q09 | 实例引用的模板版本不存在 | warning | 0 | 0 | — |
| Q10 | 实例站点不属于该组织 | warning | 0 | 0 | — |

## 逐条明细

### Q01 · 步骤结束时间早于开始时间

- 级别：blocker
- 命中数：0
- 检查对象：sop_step_run
- 规则 SQL：`rules/Q01_step_finished_before_started.sql`
- 修复建议：以来源系统的审计日志核对真实时间戳；无法判定先后时把该步骤标为待人工复核，不要直接改写原始时间。
- 样例记录 ID：无

### Q02 · 已完成实例缺少结束时间

- 级别：blocker
- 命中数：0
- 检查对象：sop_instance
- 规则 SQL：`rules/Q02_completed_without_finished.sql`
- 修复建议：从步骤最长结束时间回填实例 finished_at；确实未走完的实例把状态改回 in_progress，不要让它被统计成已完成。
- 样例记录 ID：无

### Q03 · 跳过步骤原因为空

- 级别：warning
- 命中数：2
- 检查对象：sop_step_run
- 规则 SQL：`rules/Q03_skipped_without_reason.sql`
- 修复建议：要求执行人补一条跳过原因（代码或文本至少一个）；复盘前用模板原因批量回填并留痕，不要留空。
- 样例记录 ID（上限 20 条，按 ID 排序）：d0d64bcc-79b6-52ff-9370-133a071867c3、f6a0c748-f870-5f66-b6c8-08e28db73b4b

### Q04 · 同一实例同一步骤存在多条未取消记录

- 级别：blocker
- 命中数：0
- 检查对象：sop_step_run
- 规则 SQL：`rules/Q04_duplicate_active_step.sql`
- 修复建议：保留一条有效记录，其余重复行改为 cancelled 并写明原因；重跑步骤前先关闭上一轮记录，避免完成率被重复计入。
- 样例记录 ID：无

### Q05 · 已完成实例仍有待处理步骤

- 级别：blocker
- 命中数：0
- 检查对象：sop_instance
- 规则 SQL：`rules/Q05_completed_with_pending_step.sql`
- 修复建议：核对实例状态与步骤状态谁是准的；步骤未做完就把实例回退为 in_progress，不要带着 pending 步骤报完成。
- 样例记录 ID：无

### Q06 · 步骤截止时间早于实例创建时间

- 级别：warning
- 命中数：0
- 检查对象：sop_step_run
- 规则 SQL：`rules/Q06_due_before_instance_created.sql`
- 修复建议：模板里 due_at 应按实例创建时间推算而不是写死日期；批量重算逾期判定，避免逾期率被系统性高估。
- 样例记录 ID：无

### Q07 · 步骤负责人指向已停用账号

- 级别：blocker
- 命中数：0
- 检查对象：sop_step_run
- 规则 SQL：`rules/Q07_disabled_assignee.sql`
- 修复建议：把在办步骤转派给在职负责人；历史步骤保留原负责人但标注移交，复盘统计按转派后责任人归属。
- 样例记录 ID：无

### Q08 · 单步耗时超过 30 天

- 级别：warning
- 命中数：0
- 检查对象：sop_step_run
- 规则 SQL：`rules/Q08_step_duration_over_30d.sql`
- 修复建议：逐条确认是步骤真的拖了很久，还是有人忘了点完成；后者按实际完成时间修正，前者写进复盘结论作为流程瓶颈。
- 样例记录 ID：无

### Q09 · 实例引用的模板版本不存在

- 级别：warning
- 命中数：0
- 检查对象：sop_instance
- 规则 SQL：`rules/Q09_unknown_template_version.sql`
- 修复建议：归档被删版本或把实例 version_no 纠正到实际发布的版本；复盘时按模板版本分组会把这类实例漏掉。
- 样例记录 ID：无

### Q10 · 实例站点不属于该组织

- 级别：warning
- 命中数：0
- 检查对象：sop_instance
- 规则 SQL：`rules/Q10_site_not_in_org.sql`
- 修复建议：纠正 site_id 或 org_id 的归属，站点被跨组织引用时先查同步链路的写入来源；复盘按组织汇总前必须先修完。
- 样例记录 ID：无

## 只读核对（运行前后行数）

| 表 | 运行前 | 运行后 | 是否一致 |
| --- | --- | --- | --- |
| org | 2 | 2 | 是 |
| site | 3 | 3 | 是 |
| staff_account | 4 | 4 | 是 |
| sop_template_version | 3 | 3 | 是 |
| sop_instance | 5 | 5 | 是 |
| sop_step_run | 11 | 11 | 是 |

全部目标表行数一致：是

## 埋入数与命中数对账

| 规则 | 期望命中 | 实测命中 | 结果 |
| --- | --- | --- | --- |
| Q01 | 0 | 0 | 一致 |
| Q02 | 0 | 0 | 一致 |
| Q03 | 2 | 2 | 一致 |
| Q04 | 0 | 0 | 一致 |
| Q05 | 0 | 0 | 一致 |
| Q06 | 0 | 0 | 一致 |
| Q07 | 0 | 0 | 一致 |
| Q08 | 0 | 0 | 一致 |
| Q09 | 0 | 0 | 一致 |
| Q10 | 0 | 0 | 一致 |

结论：全部一致
