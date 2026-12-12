-- LEX-003: interpretive legal ontology (ADR-0007). PostgreSQL is the system of record.
-- Interpretations belong to a tenant: one firm's extractions and reviews are never visible
-- to another. Every edge is attributed to the corpus version whose text evidences it, so a
-- read can check snapshot membership and classification. Content columns are immutable;
-- only the review columns change.

CREATE TABLE ontology_nodes (
    tenant_id  text NOT NULL REFERENCES tenants (tenant_id),
    node_key   text NOT NULL CHECK (length(node_key) BETWEEN 1 AND 400),
    node_type  text NOT NULL,
    label      text NOT NULL CHECK (length(label) BETWEEN 1 AND 2000),
    -- The version a document-specific node came from; NULL for a LegalIssue, which may be
    -- shared by several decisions (its visibility comes from the edges that reach it).
    version_id text REFERENCES document_versions (version_id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, node_key)
);
CREATE TRIGGER ontology_nodes_immutable BEFORE UPDATE ON ontology_nodes
    FOR EACH ROW EXECUTE FUNCTION forbid_update();

CREATE TABLE ontology_edges (
    tenant_id         text NOT NULL REFERENCES tenants (tenant_id),
    edge_id           text NOT NULL,
    source_key        text NOT NULL,
    source_type       text NOT NULL,
    relation          text NOT NULL,
    target_key        text NOT NULL,
    target_type       text NOT NULL,
    party             text,
    version_id        text NOT NULL REFERENCES document_versions (version_id),
    evidence_ids      text[] NOT NULL CHECK (cardinality(evidence_ids) > 0),
    paragraph_ids     text[] NOT NULL CHECK (cardinality(paragraph_ids) > 0),
    quotes            jsonb NOT NULL,
    method            text NOT NULL CHECK (method IN ('machine_extracted', 'human_authored')),
    extraction_run_id uuid,
    model_id          text,
    prompt_version    text,
    applies_from      date,
    applies_until     date,
    content_sha256    char(64) NOT NULL,
    review_status     text NOT NULL DEFAULT 'unreviewed'
        CHECK (review_status IN ('unreviewed', 'approved', 'rejected')),
    reviewed_by       uuid REFERENCES users (user_id),
    reviewed_at       timestamptz,
    review_note       text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, edge_id),
    FOREIGN KEY (tenant_id, target_key) REFERENCES ontology_nodes (tenant_id, node_key),
    CHECK (applies_until IS NULL OR applies_from IS NULL OR applies_until >= applies_from),
    CHECK (method <> 'machine_extracted'
           OR (extraction_run_id IS NOT NULL AND model_id IS NOT NULL
               AND prompt_version IS NOT NULL)),
    CHECK ((review_status = 'unreviewed') = (reviewed_by IS NULL))
);
CREATE INDEX ontology_edges_version ON ontology_edges (tenant_id, version_id);
CREATE INDEX ontology_edges_target ON ontology_edges (tenant_id, target_key, relation);
CREATE INDEX ontology_edges_paragraphs ON ontology_edges USING gin (paragraph_ids);

-- Every column except the review columns is immutable: the row, minus the review columns,
-- must be identical before and after an update (LEX-003 review: listing columns let
-- provenance and the paragraph index change).
CREATE FUNCTION ontology_edges_review_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (to_jsonb(NEW) - ARRAY['review_status', 'reviewed_by', 'reviewed_at', 'review_note'])
       IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY['review_status', 'reviewed_by', 'reviewed_at', 'review_note']) THEN
        RAISE EXCEPTION 'ontology edge content is immutable; only its review may change'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER ontology_edges_review_only BEFORE UPDATE ON ontology_edges
    FOR EACH ROW EXECUTE FUNCTION ontology_edges_review_only();
