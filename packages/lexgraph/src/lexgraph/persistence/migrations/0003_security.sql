-- WP15: tenants, users, sessions, matters, matter membership, and the append-only audit log.
CREATE FUNCTION forbid_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'rows of % are append-only', TG_TABLE_NAME
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$;

CREATE TABLE tenants (
    tenant_id  text PRIMARY KEY CHECK (tenant_id ~ '^[a-z0-9][a-z0-9-]{1,62}$'),
    name       text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
    user_id       uuid PRIMARY KEY,
    tenant_id     text NOT NULL REFERENCES tenants (tenant_id),
    email         text NOT NULL CHECK (email = lower(email)),
    display_name  text NOT NULL,
    password_hash text NOT NULL,
    role          text NOT NULL CHECK (role IN ('admin', 'attorney', 'paralegal', 'viewer')),
    is_active     boolean NOT NULL DEFAULT true,
    failed_logins integer NOT NULL DEFAULT 0,
    locked_until  timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (email)
);

CREATE TABLE sessions (
    token_sha256 text PRIMARY KEY,
    user_id      uuid NOT NULL REFERENCES users (user_id),
    created_at   timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    revoked_at   timestamptz
);
CREATE INDEX sessions_user ON sessions (user_id);

CREATE TABLE matters (
    matter_id  uuid PRIMARY KEY,
    tenant_id  text NOT NULL REFERENCES tenants (tenant_id),
    name       text NOT NULL,
    created_by uuid NOT NULL REFERENCES users (user_id),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE matter_members (
    matter_id uuid NOT NULL REFERENCES matters (matter_id),
    user_id   uuid NOT NULL REFERENCES users (user_id),
    added_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (matter_id, user_id)
);

CREATE TABLE audit_log (
    audit_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id      text,
    actor_id       uuid,
    action         text NOT NULL,
    target         text NOT NULL,
    detail         jsonb NOT NULL DEFAULT '{}',
    correlation_id text,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_log_tenant ON audit_log (tenant_id, created_at);
CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION forbid_update();
CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION forbid_delete();
