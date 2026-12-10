-- SOP 复盘数据质量检查：桩表结构（S3-SOP 真实表字段未定时的最小契约）。
-- 业务表保留 id / org_id / site_id / created_at / created_by / updated_at / deleted_at 的统一约定。

CREATE TABLE IF NOT EXISTS org (
    id uuid PRIMARY KEY,
    name text NOT NULL
);

CREATE TABLE IF NOT EXISTS site (
    id uuid PRIMARY KEY,
    org_id uuid NOT NULL REFERENCES org (id),
    name text NOT NULL
);

CREATE TABLE IF NOT EXISTS staff_account (
    id uuid PRIMARY KEY,
    org_id uuid NOT NULL REFERENCES org (id),
    display_name text NOT NULL,
    status text NOT NULL DEFAULT 'active',
    disabled_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sop_template_version (
    id uuid PRIMARY KEY,
    org_id uuid NOT NULL REFERENCES org (id),
    template_key text NOT NULL,
    version_no integer NOT NULL,
    published_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    deleted_at timestamptz,
    UNIQUE (org_id, template_key, version_no)
);

CREATE TABLE IF NOT EXISTS sop_instance (
    id uuid PRIMARY KEY,
    org_id uuid NOT NULL,
    site_id uuid NOT NULL,
    template_key text NOT NULL,
    version_no integer,
    status text NOT NULL,
    started_at timestamptz,
    finished_at timestamptz,
    created_at timestamptz NOT NULL,
    created_by uuid,
    updated_at timestamptz,
    deleted_at timestamptz
);

CREATE TABLE IF NOT EXISTS sop_step_run (
    id uuid PRIMARY KEY,
    instance_id uuid NOT NULL REFERENCES sop_instance (id),
    org_id uuid NOT NULL,
    site_id uuid NOT NULL,
    step_key text NOT NULL,
    status text NOT NULL,
    assignee_id uuid,
    started_at timestamptz,
    finished_at timestamptz,
    due_at timestamptz,
    skip_reason_code text,
    skip_reason_text text,
    created_at timestamptz NOT NULL,
    updated_at timestamptz,
    deleted_at timestamptz
);

CREATE INDEX IF NOT EXISTS ix_sop_step_run_instance ON sop_step_run (instance_id, step_key);
CREATE INDEX IF NOT EXISTS ix_sop_instance_org_site ON sop_instance (org_id, site_id);
