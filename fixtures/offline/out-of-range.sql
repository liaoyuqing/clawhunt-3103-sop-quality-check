-- dataset: out-of-range
-- 由 scripts/make_fixtures.py --seed 20261210 生成；虚构数据；时间列为 UTC ISO-8601 文本。

CREATE TABLE org (id TEXT PRIMARY KEY, name TEXT);
CREATE TABLE site (id TEXT PRIMARY KEY, org_id TEXT, name TEXT);
CREATE TABLE staff_account (id TEXT PRIMARY KEY, org_id TEXT, display_name TEXT, status TEXT, disabled_at TEXT, created_at TEXT);
CREATE TABLE sop_template_version (id TEXT PRIMARY KEY, org_id TEXT, template_key TEXT, version_no INTEGER, published_at TEXT, created_at TEXT, deleted_at TEXT);
CREATE TABLE sop_instance (id TEXT PRIMARY KEY, org_id TEXT, site_id TEXT, template_key TEXT, version_no INTEGER, status TEXT, started_at TEXT, finished_at TEXT, created_at TEXT, created_by TEXT, updated_at TEXT, deleted_at TEXT);
CREATE TABLE sop_step_run (id TEXT PRIMARY KEY, instance_id TEXT, org_id TEXT, site_id TEXT, step_key TEXT, status TEXT, assignee_id TEXT, started_at TEXT, finished_at TEXT, due_at TEXT, skip_reason_code TEXT, skip_reason_text TEXT, created_at TEXT, updated_at TEXT, deleted_at TEXT);

INSERT INTO org (id, name) VALUES ('org-1', '虚构示例组织一');
INSERT INTO org (id, name) VALUES ('org-2', '虚构示例组织二');
INSERT INTO site (id, org_id, name) VALUES ('site-1', 'org-1', '示例站点一');
INSERT INTO site (id, org_id, name) VALUES ('site-2', 'org-2', '示例站点二');
INSERT INTO staff_account (id, org_id, display_name, status, disabled_at) VALUES ('staff-1', 'org-1', '示例员工甲', 'active', NULL);
INSERT INTO staff_account (id, org_id, display_name, status, disabled_at) VALUES ('staff-2', 'org-1', '示例员工乙', 'disabled', '2026-01-01 00:00:00');
INSERT INTO sop_template_version (id, org_id, template_key, version_no, created_at) VALUES ('tv-1', 'org-1', 'member-onboarding', 1, '2026-01-01 00:00:00');
INSERT INTO sop_template_version (id, org_id, template_key, version_no, created_at) VALUES ('tv-2', 'org-1', 'member-onboarding', 2, '2026-01-01 00:00:00');
INSERT INTO sop_template_version (id, org_id, template_key, version_no, created_at) VALUES ('tv-3', 'org-2', 'member-onboarding', 1, '2026-01-01 00:00:00');
INSERT INTO sop_instance (id, org_id, site_id, template_key, version_no, status, started_at, finished_at, created_at, created_by, updated_at, deleted_at) VALUES ('o-i1', 'org-1', 'site-1', 'member-onboarding', 1, 'running', NULL, NULL, '2026-07-10 09:00:00', NULL, NULL, NULL);
INSERT INTO sop_instance (id, org_id, site_id, template_key, version_no, status, started_at, finished_at, created_at, created_by, updated_at, deleted_at) VALUES ('o-i2', 'org-1', 'site-1', 'member-onboarding', 1, 'running', NULL, NULL, '2026-07-10 09:00:00', NULL, NULL, NULL);
INSERT INTO sop_step_run (id, instance_id, org_id, site_id, step_key, status, assignee_id, started_at, finished_at, due_at, skip_reason_code, skip_reason_text, created_at, updated_at, deleted_at) VALUES ('o-s1', 'o-i1', 'org-1', 'site-1', 'q06', 'completed', NULL, '2026-07-01 09:00:00', '2026-07-02 09:00:00', '2026-07-09 09:00:00', NULL, NULL, '2026-01-01 00:00:00', NULL, NULL);
INSERT INTO sop_step_run (id, instance_id, org_id, site_id, step_key, status, assignee_id, started_at, finished_at, due_at, skip_reason_code, skip_reason_text, created_at, updated_at, deleted_at) VALUES ('o-s2', 'o-i2', 'org-1', 'site-1', 'due-equal', 'completed', NULL, '2026-07-01 09:00:00', '2026-07-02 09:00:00', '2026-07-10 09:00:00', NULL, NULL, '2026-01-01 00:00:00', NULL, NULL);
INSERT INTO sop_step_run (id, instance_id, org_id, site_id, step_key, status, assignee_id, started_at, finished_at, due_at, skip_reason_code, skip_reason_text, created_at, updated_at, deleted_at) VALUES ('o-s3', 'o-i2', 'org-1', 'site-1', 'due-null', 'completed', NULL, '2026-07-01 09:00:00', '2026-07-02 09:00:00', NULL, NULL, NULL, '2026-01-01 00:00:00', NULL, NULL);
INSERT INTO sop_step_run (id, instance_id, org_id, site_id, step_key, status, assignee_id, started_at, finished_at, due_at, skip_reason_code, skip_reason_text, created_at, updated_at, deleted_at) VALUES ('o-s4', 'o-i2', 'org-1', 'site-1', 'q01', 'completed', NULL, '2026-07-03 10:00:00', '2026-07-03 09:00:00', NULL, NULL, NULL, '2026-01-01 00:00:00', NULL, NULL);
INSERT INTO sop_step_run (id, instance_id, org_id, site_id, step_key, status, assignee_id, started_at, finished_at, due_at, skip_reason_code, skip_reason_text, created_at, updated_at, deleted_at) VALUES ('o-s5', 'o-i2', 'org-1', 'site-1', 'start-equal', 'completed', NULL, '2026-07-03 09:00:00', '2026-07-03 09:00:00', NULL, NULL, NULL, '2026-01-01 00:00:00', NULL, NULL);
