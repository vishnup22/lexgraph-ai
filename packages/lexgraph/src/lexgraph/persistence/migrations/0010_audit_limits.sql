-- LEX-012: refused requests are itemized in audit_log up to a limit per actor and minute, and
-- counted here without limit. An unknown tenant or actor is NULL and still one bucket.
CREATE TABLE denial_windows (
    tenant_id    text,
    actor_id     uuid,
    window_start timestamptz NOT NULL,
    denials      bigint NOT NULL CHECK (denials > 0),
    CONSTRAINT denial_windows_key UNIQUE NULLS NOT DISTINCT (tenant_id, actor_id, window_start)
);
CREATE INDEX audit_log_action ON audit_log (tenant_id, action, audit_id);
