-- id: Q05
-- name: 已完成实例仍有待处理步骤
-- level: blocker
-- target: sop_instance
-- fix: 核对实例状态与步骤状态谁是准的；步骤未做完就把实例回退为 in_progress，不要带着 pending 步骤报完成。
SELECT CAST(i.id AS text) AS record_id
FROM sop_instance AS i
WHERE i.deleted_at IS NULL
  AND i.status = 'completed'
  AND EXISTS (
      SELECT 1
      FROM sop_step_run AS s
      WHERE s.instance_id = i.id
        AND s.deleted_at IS NULL
        AND s.status = 'pending'
  )
