-- id: Q02
-- name: 已完成实例缺少结束时间
-- level: blocker
-- target: sop_instance
-- fix: 从步骤最长结束时间回填实例 finished_at；确实未走完的实例把状态改回 in_progress，不要让它被统计成已完成。
SELECT CAST(i.id AS text) AS record_id
FROM sop_instance AS i
WHERE i.deleted_at IS NULL
  AND i.status = 'completed'
  AND i.finished_at IS NULL
