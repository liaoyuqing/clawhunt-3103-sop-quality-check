-- id: Q01
-- name: 步骤结束时间早于开始时间
-- level: blocker
-- target: sop_step_run
-- fix: 以来源系统的审计日志核对真实时间戳；无法判定先后时把该步骤标为待人工复核，不要直接改写原始时间。
SELECT CAST(s.id AS text) AS record_id
FROM sop_step_run AS s
WHERE s.deleted_at IS NULL
  AND s.started_at IS NOT NULL
  AND s.finished_at IS NOT NULL
  AND s.finished_at < s.started_at
