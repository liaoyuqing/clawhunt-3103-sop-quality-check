-- id: Q08
-- name: 单步耗时超过 30 天
-- level: warning
-- target: sop_step_run
-- params: window, cutoff
-- fix: 逐条确认是步骤真的拖了很久，还是有人忘了点完成；后者按实际完成时间修正，前者写进复盘结论作为流程瓶颈。
-- 判定全部在 SQL 内完成：finished_at - started_at > :window（PG 为 interval，SQLite 为整数秒），
-- 未完成步骤用 started_at < :cutoff（cutoff = 检查时刻 - 30 天，由 Python 绑定传参）。
SELECT CAST(s.id AS text) AS record_id
FROM sop_step_run AS s
WHERE s.deleted_at IS NULL
  AND s.status <> 'cancelled'
  AND s.started_at IS NOT NULL
  AND (
        (s.finished_at IS NOT NULL AND s.finished_at - s.started_at > :window)
     OR (s.finished_at IS NULL AND s.started_at < :cutoff)
      )
