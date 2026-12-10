-- id: Q06
-- name: 步骤截止时间早于实例创建时间
-- level: warning
-- target: sop_step_run
-- fix: 模板里 due_at 应按实例创建时间推算而不是写死日期；批量重算逾期判定，避免逾期率被系统性高估。
SELECT CAST(s.id AS text) AS record_id
FROM sop_step_run AS s
JOIN sop_instance AS i ON i.id = s.instance_id AND i.deleted_at IS NULL
WHERE s.deleted_at IS NULL
  AND s.due_at IS NOT NULL
  AND s.due_at < i.created_at
