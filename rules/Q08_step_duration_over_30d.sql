-- id: Q08
-- name: 单步耗时超过 30 天
-- level: warning
-- target: sop_step_run
-- post: duration_over_30d
-- fix: 逐条确认是步骤真的拖了很久，还是有人忘了点完成；后者按实际完成时间修正，前者写进复盘结论作为流程瓶颈。
-- 规则 SQL 只做方言无关的候选筛选；30 天阈值由脚本用 Python 计算 cutoff 后判定，
-- 因此 PostgreSQL 与 SQLite 执行的是同一份 SQL 文本，不含 interval / now() 等方言写法。
SELECT CAST(s.id AS text) AS record_id, s.started_at, s.finished_at
FROM sop_step_run AS s
WHERE s.deleted_at IS NULL
  AND s.status <> 'cancelled'
  AND s.started_at IS NOT NULL
