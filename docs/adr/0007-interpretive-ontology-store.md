# ADR-0007: Interpretive ontology in PostgreSQL, tenant-scoped and review-bound

- Status: accepted (LEX-003)
- Date: 2026-12-12

## Context

LEX-001 found that interpretive graph nodes in Neo4j (holdings, arguments, issues, facts)
had no per-node document attribution, so the neighbor view had to withhold them entirely.
Interpretations are also firm work product: one tenant's extractions and its attorneys'
reviews must not shape what another tenant sees. A review must bind to the exact content
the attorney read, and must be audited in the same transaction.

## Decision

- Interpretive relations live in PostgreSQL (`ontology_nodes`, `ontology_edges`,
  migration 0005), keyed by tenant. Every edge names the corpus version whose text
  evidences it, its evidence ids and verbatim quotations, extraction provenance, an
  applicability window and its review state.
- Reads join the version to the snapshot and require PUBLIC classification, like every
  other corpus read.
- Content columns are immutable (trigger). Review is the only change: an attorney names the
  content SHA-256; the decision and its audit record commit together.
- An item's identity is (source, relation, target, party), not its evidence: quotations
  of the same interpretation found in one run are merged into one item; a later run that
  finds it again stores nothing new (the stored item and its review are kept unchanged).
  The same argument by two parties is two items.
- Entity keys are deterministic (type, normalized label, and version for document-specific
  nodes); only `LegalIssue` nodes are shared across decisions. No fuzzy matching.
- Neo4j keeps deterministic structure only. Retrieval reaches interpretations through SQL
  (the `ontology` hop), so no second copy has to be kept consistent.
- The `ontology` layer may import `persistence` and `security` (for the review's
  authorization and audit); the architecture test records this.

## Alternatives considered

- Interpretive nodes in Neo4j with attribution properties. This needs tenant isolation and
  snapshot checks in a second store, plus synchronization of reviews. Rejected for now. A
  derived projection can be added if graph algorithms over approved interpretations prove
  useful in evaluation (LEX-011).
- A shared, cross-tenant ontology. Rejected: one firm's unreviewed or rejected readings
  would become visible to others.

## Consequences

- Interpretations are not shared between tenants, so each firm reviews its own.
- Graph traversal over interpretations is SQL; multi-hop graph algorithms over approved
  items are not available yet.
- Interpretive nodes in Neo4j written before LEX-003 remain withheld by the neighbor view.
