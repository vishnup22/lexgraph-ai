-- LEX-004: persistent matter context (facts, issues, authorities, instructions, corrections),
-- its version history, dependencies, the runs that used it, and matter conversations.

-- Every change to a matter's context increments its version (ADR-0008).
ALTER TABLE matters ADD COLUMN context_version bigint NOT NULL DEFAULT 0;

CREATE TABLE context_items (
    item_id        uuid PRIMARY KEY,
    tenant_id      text NOT NULL REFERENCES tenants (tenant_id),
    matter_id      uuid NOT NULL REFERENCES matters (matter_id),
    kind           text NOT NULL CHECK (kind IN ('fact', 'issue', 'authority', 'instruction',
                       'correction')),
    subject        text NOT NULL CHECK (length(subject) BETWEEN 1 AND 300),
    text           text NOT NULL CHECK (length(text) BETWEEN 1 AND 8000),
    evidence_ids   text[] NOT NULL DEFAULT '{}',
    source         text NOT NULL CHECK (source IN ('attorney', 'run_output')),
    source_run_id  uuid REFERENCES workflow_runs (run_id),
    supersedes     uuid REFERENCES context_items (item_id),
    content_sha256 text NOT NULL,
    created_by     uuid NOT NULL REFERENCES users (user_id),
    created_at     timestamptz NOT NULL DEFAULT now(),
    status         text NOT NULL CHECK (status IN ('proposed', 'approved', 'rejected',
                       'superseded', 'stale')),
    status_version bigint NOT NULL,
    decided_by     uuid REFERENCES users (user_id),
    decided_at     timestamptz,
    note           text CHECK (length(note) <= 4000),
    CHECK ((source = 'run_output') = (source_run_id IS NOT NULL)),
    CHECK (status <> 'approved' OR decided_by IS NOT NULL)
);
CREATE INDEX context_items_matter ON context_items (tenant_id, matter_id, status);

-- Content is immutable; only the status columns change.
CREATE FUNCTION context_items_status_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (to_jsonb(NEW) - ARRAY['status', 'status_version', 'decided_by', 'decided_at', 'note'])
       IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY['status', 'status_version', 'decided_by', 'decided_at', 'note']) THEN
        RAISE EXCEPTION 'context item content is immutable; only its status may change'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER context_items_status_only BEFORE UPDATE ON context_items
    FOR EACH ROW EXECUTE FUNCTION context_items_status_only();

-- An item that depends on another becomes stale when that one is rejected or superseded.
CREATE TABLE context_dependencies (
    item_id    uuid NOT NULL REFERENCES context_items (item_id),
    depends_on uuid NOT NULL REFERENCES context_items (item_id),
    PRIMARY KEY (item_id, depends_on),
    CHECK (item_id <> depends_on)
);
CREATE INDEX context_dependencies_target ON context_dependencies (depends_on);

-- The status history: the context at any version is reproducible from these events.
CREATE TABLE context_events (
    matter_id  uuid NOT NULL REFERENCES matters (matter_id),
    version    bigint NOT NULL,
    item_id    uuid NOT NULL REFERENCES context_items (item_id),
    status     text NOT NULL,
    actor      uuid REFERENCES users (user_id),
    note       text,  -- the decision's rationale; cascaded changes carry none
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (matter_id, version, item_id)
);
CREATE TRIGGER context_events_immutable BEFORE UPDATE ON context_events
    FOR EACH ROW EXECUTE FUNCTION forbid_update();

-- A run whose context changed can never be approved: gates it already has are invalidated
-- and gates it creates later are created invalidated (workflows.store.complete_step).
ALTER TABLE workflow_runs ADD COLUMN approvals_invalidated boolean NOT NULL DEFAULT false;

-- A package's id is the hash of its content, which two runs can share (same question, same
-- context): key packages per run step so that no run's audit record is dropped.
ALTER TABLE context_packages DROP CONSTRAINT context_packages_pkey;
ALTER TABLE context_packages ADD PRIMARY KEY (run_id, step_index, package_id);

-- Which runs were shown which items: a change to an item invalidates their approvals.
CREATE TABLE run_context_items (
    run_id  uuid NOT NULL REFERENCES workflow_runs (run_id),
    item_id uuid NOT NULL REFERENCES context_items (item_id),
    PRIMARY KEY (run_id, item_id)
);
CREATE INDEX run_context_items_item ON run_context_items (item_id);

CREATE TABLE conversations (
    conversation_id uuid PRIMARY KEY,
    tenant_id       text NOT NULL REFERENCES tenants (tenant_id),
    matter_id       uuid NOT NULL REFERENCES matters (matter_id),
    title           text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    created_by      uuid NOT NULL REFERENCES users (user_id),
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX conversations_matter ON conversations (tenant_id, matter_id);

CREATE TABLE conversation_messages (
    message_id      uuid PRIMARY KEY,
    conversation_id uuid NOT NULL REFERENCES conversations (conversation_id),
    seq             integer NOT NULL,
    role            text NOT NULL CHECK (role IN ('attorney', 'assistant')),
    text            text NOT NULL CHECK (length(text) BETWEEN 1 AND 8000),
    run_id          uuid REFERENCES workflow_runs (run_id),
    in_reply_to     uuid REFERENCES conversation_messages (message_id),
    context_version bigint NOT NULL,
    author          uuid REFERENCES users (user_id),
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (conversation_id, seq),
    CHECK ((role = 'attorney') = (author IS NOT NULL))
);
CREATE TRIGGER conversation_messages_immutable BEFORE UPDATE ON conversation_messages
    FOR EACH ROW EXECUTE FUNCTION forbid_update();
