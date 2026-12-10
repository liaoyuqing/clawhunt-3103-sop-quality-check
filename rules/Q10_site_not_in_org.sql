-- id: Q10
-- name: 实例站点不属于该组织
-- level: warning
-- target: sop_instance
-- fix: 纠正 site_id 或 org_id 的归属，站点被跨组织引用时先查同步链路的写入来源；复盘按组织汇总前必须先修完。
SELECT CAST(i.id AS text) AS record_id
FROM sop_instance AS i
LEFT JOIN site AS st ON st.id = i.site_id
WHERE i.deleted_at IS NULL
  AND (st.id IS NULL OR st.org_id <> i.org_id)
