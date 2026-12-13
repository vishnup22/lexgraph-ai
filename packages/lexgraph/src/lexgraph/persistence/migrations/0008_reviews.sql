-- LEX-008: attorney reviews. Every review names the exact artifact version it was made on:
-- run targets by the step row (superseded by a revision) and its hash; matter items by their
-- content hash. Reviews are append-only; whether one still applies is derived when read.
CREATE TABLE reviews (
    review_id        uuid PRIMARY KEY,
    tenant_id        text NOT NULL REFERENCES tenants (tenant_id),
    matter_id        uuid NOT NULL REFERENCES matters (matter_id),
    run_id           uuid REFERENCES workflow_runs (run_id),
    step_id          bigint REFERENCES workflow_steps (step_id),
    gate_id          uuid REFERENCES approval_gates (gate_id),
    target_type      text NOT NULL CHECK (target_type IN ('report', 'assertion', 'evidence',
                         'ontology_item', 'context_item')),
    target_id        text NOT NULL CHECK (length(target_id) BETWEEN 1 AND 400),
    target_sha256    char(64) NOT NULL,
    action           text NOT NULL CHECK (action IN ('approve', 'reject', 'request_revision',
                         'request_research', 'comment')),
    comment          text NOT NULL CHECK (length(comment) BETWEEN 1 AND 10000),
    reviewer         uuid NOT NULL REFERENCES users (user_id),
    follow_up_run_id uuid REFERENCES workflow_runs (run_id),
    created_at       timestamptz NOT NULL DEFAULT now(),
    -- Run targets are bound to a step row; matter items never are.
    CHECK ((target_type IN ('report', 'assertion', 'evidence'))
           = (run_id IS NOT NULL AND step_id IS NOT NULL)),
    -- Report decisions are gate decisions; request_research always links its follow-up run.
    CHECK ((action IN ('approve', 'reject') AND target_type = 'report') = (gate_id IS NOT NULL)),
    CHECK ((action = 'request_research') = (follow_up_run_id IS NOT NULL))
);
CREATE INDEX reviews_matter ON reviews (tenant_id, matter_id, created_at);
CREATE INDEX reviews_run ON reviews (run_id, created_at) WHERE run_id IS NOT NULL;
CREATE TRIGGER reviews_immutable BEFORE UPDATE OR DELETE ON reviews
    FOR EACH ROW EXECUTE FUNCTION forbid_update();
