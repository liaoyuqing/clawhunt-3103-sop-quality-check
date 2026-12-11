-- id: Q05
-- name: 已完成实例仍有待处理步骤
-- level: blocker
-- target: sop_step_run
-- fix: 核对实例状态与步骤状态谁是准的；步骤没做完就把实例回退为 in_progress，不要带着 pending 步骤报完成。
SELECT CAST(s.id AS text) AS record_id
FROM sop_step_run AS s
JOIN sop_instance AS i ON i.id = s.instance_id AND i.deleted_at IS NULL
WHERE s.deleted_at IS NULL
  AND i.status = 'completed'
  AND s.status = 'pending'
