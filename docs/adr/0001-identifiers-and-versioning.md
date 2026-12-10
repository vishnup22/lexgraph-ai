# ADR-0001: Identifiers, versioning, and evidence references

- Status: accepted (WP03a)
- Date: 2026-12-08

## Context

Every material assertion must trace to original source text, and an LLM must never be able
to invent a source identifier. Source text can be re-acquired and can change. Evidence cited
in an approved work product must keep pointing at exactly the text that was reviewed.

## Decision

- **Document id** `<source>:<key>` comes from the source system's own key, so it is stable
  across re-acquisition.
- **Version id** `<document id>@<first 16 hex chars of SHA-256(raw text)>` is
  content-addressed. Any change to the source text creates a new version; old evidence is
  never rewritten.
- **Paragraph id** `<version id>#p<ordinal>` and **evidence id**
  `<paragraph id>[:<start>-<end>]` address exact spans of immutable text.
- Paragraphs are stored as offsets into the unmodified raw text. A version cannot be
  constructed unless every paragraph equals its raw span and every hash matches.
- Matching (citations, quotations, search) uses a derived *match form* with an offset map, so
  normalization never alters stored text and every match maps back to original characters.
- References supplied by a model are accepted only if they parse, resolve, and fall within the
  evidence scope actually given to that model. Invalid references are rejected with a reason,
  never repaired.

## Consequences

- Cross-version reconciliation (the "same" paragraph in a new version) must use paragraph
  hashes. This is planned for WP03b.
- The 64-bit hash prefix makes accidental collisions negligible. A collision, or any
  conflicting record under one version id, is detected and raised (`IntegrityError`).
- Provenance that legitimately differs between acquisitions of identical text (for example
  `acquired_at`) must be modelled per acquisition rather than per version. Resolve this in
  WP03b when persistence is designed.
