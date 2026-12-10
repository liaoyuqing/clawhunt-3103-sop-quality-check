-- id: Q09
-- name: 实例引用的模板版本不存在
-- level: warning
-- target: sop_instance
-- fix: 归档被删版本或把实例 version_no 纠正到实际发布的版本；复盘时按模板版本分组会把这类实例漏掉。
SELECT CAST(i.id AS text) AS record_id
FROM sop_instance AS i
LEFT JOIN sop_template_version AS v
       ON v.org_id = i.org_id
      AND v.template_key = i.template_key
      AND v.version_no = i.version_no
      AND v.deleted_at IS NULL
WHERE i.deleted_at IS NULL
  AND v.id IS NULL
