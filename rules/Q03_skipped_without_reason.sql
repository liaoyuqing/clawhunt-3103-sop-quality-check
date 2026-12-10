-- id: Q03
-- name: 跳过步骤原因为空
-- level: warning
-- target: sop_step_run
-- fix: 要求执行人补一条跳过原因（代码或文本至少一个）；复盘前用模板原因批量回填并留痕，不要留空。
SELECT CAST(s.id AS text) AS record_id
FROM sop_step_run AS s
WHERE s.deleted_at IS NULL
  AND s.status = 'skipped'
  AND trim(coalesce(s.skip_reason_code, '')) = ''
  AND trim(coalesce(s.skip_reason_text, '')) = ''
