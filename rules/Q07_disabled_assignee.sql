-- id: Q07
-- name: 步骤负责人指向已停用账号
-- level: blocker
-- target: sop_step_run
-- fix: 把在办步骤转派给在职负责人；历史步骤保留原负责人但标注移交，复盘统计按转派后责任人归属。
SELECT CAST(s.id AS text) AS record_id
FROM sop_step_run AS s
JOIN staff_account AS a ON a.id = s.assignee_id
WHERE s.deleted_at IS NULL
  AND (a.disabled_at IS NOT NULL OR a.status = 'disabled')
