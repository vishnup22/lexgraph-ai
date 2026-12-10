-- WP05: which document versions each derived index (vector, graph) contains, and with which
-- model, so that reconciliation can detect missing, stale and model-mismatched entries.
CREATE TABLE indexed_versions (
    index_name   text NOT NULL,
    version_id   text NOT NULL REFERENCES document_versions (version_id),
    index_model  text NOT NULL,
    item_count   integer NOT NULL CHECK (item_count >= 0),
    indexed_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (index_name, version_id)
);
