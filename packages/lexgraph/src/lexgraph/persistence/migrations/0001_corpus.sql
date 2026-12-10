-- WP03b: corpus storage. Source text is immutable once stored (see triggers below).

CREATE FUNCTION forbid_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'rows in % are immutable', TG_TABLE_NAME USING ERRCODE = 'integrity_constraint_violation';
END;
$$;

CREATE TABLE source_documents (
    document_id   text PRIMARY KEY,
    source_system text NOT NULL,
    source_key    text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_system, source_key)
);

CREATE TABLE document_versions (
    version_id         text PRIMARY KEY,
    document_id        text NOT NULL REFERENCES source_documents (document_id),
    content_sha256     char(64) NOT NULL,
    raw_text           text NOT NULL,
    -- 4 (export-controlled) can never be stored: the ingestion policy rejects it first.
    classification     smallint NOT NULL CHECK (classification BETWEEN 0 AND 3),
    title              text NOT NULL,
    tribunal           text NOT NULL,
    jurisdiction       text NOT NULL,
    document_type      text NOT NULL,
    decision_date      date,
    docket_numbers     text[] NOT NULL DEFAULT '{}',
    canonical_citation text,
    created_at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX document_versions_content ON document_versions (content_sha256);
CREATE INDEX document_versions_document ON document_versions (document_id);
CREATE TRIGGER document_versions_immutable BEFORE UPDATE ON document_versions
    FOR EACH ROW EXECUTE FUNCTION forbid_update();

-- One row per acquisition: identical text acquired twice shares one version (ADR-0001).
CREATE TABLE acquisitions (
    acquisition_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version_id         text NOT NULL REFERENCES document_versions (version_id),
    source_system      text NOT NULL,
    source_url         text,
    acquired_at        timestamptz NOT NULL,
    acquisition_method text NOT NULL,
    license            text NOT NULL,
    raw_sha256         char(64) NOT NULL,
    is_synthetic       boolean NOT NULL,
    recorded_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (version_id, raw_sha256, acquired_at)
);

CREATE TABLE paragraphs (
    paragraph_id    text PRIMARY KEY,
    version_id      text NOT NULL REFERENCES document_versions (version_id),
    ordinal         integer NOT NULL CHECK (ordinal >= 1),
    kind            text NOT NULL CHECK (kind IN ('heading', 'body', 'footnote')),
    start_offset    integer NOT NULL,
    end_offset      integer NOT NULL CHECK (end_offset > start_offset),
    text            text NOT NULL,
    text_sha256     char(64) NOT NULL,
    footnote_number integer,
    footnote_refs   integer[] NOT NULL DEFAULT '{}',
    search_vector   tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED,
    UNIQUE (version_id, ordinal)
);
CREATE INDEX paragraphs_search ON paragraphs USING gin (search_vector);
CREATE INDEX paragraphs_text_hash ON paragraphs (text_sha256);
CREATE TRIGGER paragraphs_immutable BEFORE UPDATE ON paragraphs
    FOR EACH ROW EXECUTE FUNCTION forbid_update();

CREATE TABLE citations (
    version_id         text NOT NULL REFERENCES document_versions (version_id),
    ordinal            integer NOT NULL,
    paragraph_id       text NOT NULL REFERENCES paragraphs (paragraph_id),
    kind               text NOT NULL,
    citation_key       text,
    raw                text NOT NULL,
    start_offset       integer NOT NULL,
    end_offset         integer NOT NULL,
    pinpoint           text,
    b_numbers          text[] NOT NULL DEFAULT '{}',
    decision_date      date,
    cpd                text,
    year               integer,
    antecedent_ordinal integer,
    warnings           text[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (version_id, ordinal)
);
CREATE INDEX citations_key ON citations (citation_key);

CREATE TABLE quality_reports (
    version_id text PRIMARY KEY REFERENCES document_versions (version_id),
    passed     boolean NOT NULL,
    findings   jsonb NOT NULL
);

CREATE TABLE quarantine (
    quarantine_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_system text NOT NULL,
    source_key    text NOT NULL,
    reason        text NOT NULL,
    detail        text NOT NULL,
    raw_sha256    char(64) NOT NULL,
    raw_text      text,
    findings      jsonb,
    created_at    timestamptz NOT NULL DEFAULT now(),
    resolved_at   timestamptz,
    UNIQUE (source_system, source_key, raw_sha256)
);

-- Policy rejections deliberately store no content.
CREATE TABLE ingestion_rejections (
    rejection_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_system text NOT NULL,
    source_key    text NOT NULL,
    reason        text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE content_duplicates (
    version_id           text NOT NULL REFERENCES document_versions (version_id),
    duplicate_version_id text NOT NULL REFERENCES document_versions (version_id),
    detected_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (version_id, duplicate_version_id)
);

CREATE TABLE corpus_snapshots (
    snapshot_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    label        text NOT NULL UNIQUE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    is_active    boolean NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX corpus_snapshots_one_active ON corpus_snapshots (is_active) WHERE is_active;

CREATE TABLE snapshot_versions (
    snapshot_id bigint NOT NULL REFERENCES corpus_snapshots (snapshot_id),
    version_id  text NOT NULL REFERENCES document_versions (version_id),
    PRIMARY KEY (snapshot_id, version_id)
);

CREATE TABLE snapshot_activations (
    activation_id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    snapshot_id          bigint NOT NULL REFERENCES corpus_snapshots (snapshot_id),
    previous_snapshot_id bigint REFERENCES corpus_snapshots (snapshot_id),
    activated_at         timestamptz NOT NULL DEFAULT now()
);
