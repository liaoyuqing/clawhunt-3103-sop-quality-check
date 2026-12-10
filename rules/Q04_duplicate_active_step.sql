-- id: Q04
-- name: 同一实例同一步骤存在多条未取消记录
-- level: blocker
-- target: sop_step_run
-- fix: 保留一条有效记录，其余重复行改为 cancelled 并写明原因；重跑步骤前先关闭上一轮记录，避免完成率被重复计入。
WITH dup AS (
    SELECT s.instance_id, s.step_key
    FROM sop_step_run AS s
    WHERE s.deleted_at IS NULL
      AND s.status <> 'cancelled'
    GROUP BY s.instance_id, s.step_key
    HAVING count(*) > 1
)
SELECT CAST(s.id AS text) AS record_id
FROM sop_step_run AS s
JOIN dup AS d ON d.instance_id = s.instance_id AND d.step_key = s.step_key
WHERE s.deleted_at IS NULL
  AND s.status <> 'cancelled'
