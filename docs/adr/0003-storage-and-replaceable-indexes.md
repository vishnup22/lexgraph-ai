# ADR-0003: PostgreSQL as system of record; Neo4j and Qdrant as replaceable derived indexes

- Status: accepted (resolves OPEN-4 and OPEN-5 for the code base; deployment choice remains open)
- Date: 2026-12-08

## Context

The product must store immutable source text, provenance, workflow state, approvals and
audit records with transactional guarantees, and it must also answer graph (citation
network) and vector (semantic) queries. The owner asked that Neo4j and Qdrant stay
replaceable behind minimal typed interfaces.

## Decision

- **PostgreSQL** is the only system of record. Corpus text, citations, snapshots, users,
  matters, workflow runs, context packages, model-call records, approvals and the audit log
  live there. Immutability is enforced by triggers.
- **Graph** access goes only through `lexgraph.ontology.store.GraphStore` (four methods).
  `Neo4jGraphStore` implements it with the official async driver; all labels and
  relationship types come from validated enums, and every value is a query parameter.
- **Vectors** go only through `lexgraph.retrieval.dense.VectorIndex`. `QdrantVectorIndex`
  speaks Qdrant's REST API over `httpx`, avoiding the heavier `qdrant-client` dependency.
- Both indexes are **derived**: `indexed_versions` records what each index holds and with
  which model. `Indexer.reconcile` reports missing, model-mismatched and extra versions.
  `sync` repairs them; it is idempotent because point ids and edge ids are deterministic.
  Retrieval re-loads every hit from PostgreSQL inside the snapshot, so stale index entries
  are dropped and counted, never served.

## Alternatives considered

- pgvector and relational graph tables only. These are simpler to operate. A replacement
  needs a new implementation of the protocol, and no caller changes. Choose by the WP14
  ablation results and operating cost (OPEN-7).
- `qdrant-client` and LangChain or LlamaIndex vector stores. Rejected: larger dependency
  surface with no capability we need.

## Consequences

- Three datastores to operate in production. Graph and vector features degrade visibly
  (`/readyz`, retrieval traces) when unconfigured or failing.
- Re-indexing preserves interpretive graph edges and the paragraphs they reference.
