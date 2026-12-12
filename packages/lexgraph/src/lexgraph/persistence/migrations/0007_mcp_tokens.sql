-- LEX-005: access tokens for the MCP endpoint. Each token belongs to one user, is scoped to
-- one matter and a fixed set of read-only tools, expires, and can be revoked. Only the
-- SHA-256 of the token is stored; the token itself is shown once, at creation.
CREATE TABLE mcp_tokens (
    token_id     uuid PRIMARY KEY,
    token_sha256 text NOT NULL UNIQUE,
    tenant_id    text NOT NULL REFERENCES tenants (tenant_id),
    user_id      uuid NOT NULL REFERENCES users (user_id),
    matter_id    uuid NOT NULL REFERENCES matters (matter_id),
    tools        text[] NOT NULL CHECK (cardinality(tools) BETWEEN 1 AND 10),
    label        text NOT NULL CHECK (length(label) BETWEEN 1 AND 100),
    created_at   timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    revoked_at   timestamptz,
    last_used_at timestamptz,
    CHECK (expires_at > created_at)
);
CREATE INDEX mcp_tokens_user ON mcp_tokens (tenant_id, user_id);
