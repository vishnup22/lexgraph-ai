-- WP07 / WP11: persistent workflow runs, step outputs, context packages, model-call audit,
-- and human approval gates.
CREATE TABLE workflow_runs (
    run_id           uuid PRIMARY KEY,
    tenant_id        text NOT NULL REFERENCES tenants (tenant_id),
    matter_id        uuid NOT NULL REFERENCES matters (matter_id),
    workflow_type    text NOT NULL,
    workflow_version integer NOT NULL,
    status           text NOT NULL CHECK (status IN ('pending', 'running', 'awaiting_approval',
                         'completed', 'rejected', 'failed', 'cancelled')),
    input            jsonb NOT NULL,
    snapshot_id      bigint NOT NULL REFERENCES corpus_snapshots (snapshot_id),
    budget           jsonb NOT NULL,
    next_step        integer NOT NULL DEFAULT 0 CHECK (next_step >= 0),
    step_attempts    integer NOT NULL DEFAULT 0,
    cancel_requested boolean NOT NULL DEFAULT false,
    lease_owner      text,
    lease_expires_at timestamptz,
    error            text,
    created_by       uuid NOT NULL REFERENCES users (user_id),
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX workflow_runs_claimable ON workflow_runs (status, lease_expires_at)
    WHERE status IN ('pending', 'running');
CREATE INDEX workflow_runs_matter ON workflow_runs (tenant_id, matter_id, created_at);

CREATE TABLE workflow_steps (
    step_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id        uuid NOT NULL REFERENCES workflow_runs (run_id),
    step_index    integer NOT NULL,
    step_name     text NOT NULL,
    output        jsonb NOT NULL,
    output_sha256 text NOT NULL,
    superseded    boolean NOT NULL DEFAULT false,
    completed_at  timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX workflow_steps_current ON workflow_steps (run_id, step_index)
    WHERE NOT superseded;

-- Exactly what an agent was shown, so every output can be audited against its inputs.
CREATE TABLE context_packages (
    package_id   text PRIMARY KEY,
    run_id       uuid NOT NULL REFERENCES workflow_runs (run_id),
    step_index   integer NOT NULL,
    prompt_key   text NOT NULL,
    snapshot_id  bigint NOT NULL REFERENCES corpus_snapshots (snapshot_id),
    evidence_ids text[] NOT NULL,
    content      jsonb NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER context_packages_immutable BEFORE UPDATE ON context_packages
    FOR EACH ROW EXECUTE FUNCTION forbid_update();

CREATE TABLE model_calls (
    call_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id     uuid NOT NULL REFERENCES workflow_runs (run_id),
    step_index integer NOT NULL,
    record     jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER model_calls_immutable BEFORE UPDATE ON model_calls
    FOR EACH ROW EXECUTE FUNCTION forbid_update();

CREATE TABLE approval_gates (
    gate_id        uuid PRIMARY KEY,
    run_id         uuid NOT NULL REFERENCES workflow_runs (run_id),
    step_index     integer NOT NULL,
    gate_type      text NOT NULL,
    subject_sha256 text NOT NULL,
    status         text NOT NULL CHECK (status IN ('pending', 'approved', 'rejected',
                       'invalidated')),
    decided_by     uuid REFERENCES users (user_id),
    decided_at     timestamptz,
    rationale      text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    -- A decision always names its human decider; invalidation keeps the original decision.
    CHECK ((status = 'pending' AND decided_by IS NULL)
        OR (status IN ('approved', 'rejected') AND decided_by IS NOT NULL)
        OR status = 'invalidated')
);
CREATE UNIQUE INDEX approval_gates_one_pending ON approval_gates (run_id) WHERE status = 'pending';
