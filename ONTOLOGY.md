# ONTOLOGY.md — LexGraph legal ontology

Normative source: `packages/lexgraph/src/lexgraph/ontology/schema.py`, which enforces every
rule below at construction time. This document explains the rules; if the two ever disagree,
the code is the specification and this file must be corrected.

## 1. Principles

1. **Evidence-backed.** Every relation that asserts something about legal meaning carries
   evidence ids that resolve to exact, immutable source spans (ADR-0001).
2. **Provenance on every edge:** extraction method, review status, and, for machine
   extraction, the run id, model id and prompt version.
3. **Structure vs. interpretation.** Structural facts are produced only by deterministic
   code. Interpretive relations are produced only by machine extraction or human
   authorship, and they stay provisional (`unreviewed`) until a human approves them.
4. **Parties are not the tribunal.** `ARGUES` (a party's position) and `HAS_HOLDING` (what
   the deciding tribunal adopted) are different relations and are never merged.
5. **No unsupported authority status.** *Binding, overruled, superseded* and *controlling*
   are not relations. Classifying authority status needs jurisdiction- and time-specific
   legal analysis that the system cannot yet support with evidence (see §6).
6. **Citation is not support.** `CITES` records only that text cites an authority. Whether
   the authority supports a proposition is decided by verification (WP08/WP09) and recorded
   with its own evidence.

## 2. Node types

| Type | Key | Produced by | Notes |
|---|---|---|---|
| `Decision` | corpus document id | deterministic | one per decision in the corpus |
| `Paragraph` | paragraph id (version-pinned) | deterministic | text lives in PostgreSQL, not the graph |
| `Regulation` | citation key, e.g. `far:15.305(a)` | deterministic | FAR/DFARS/C.F.R. |
| `Statute` | citation key, e.g. `usc:31/3554(b)(1)` | deterministic | |
| `UnresolvedAuthority` | citation key | deterministic | cited but not (yet) in the corpus |
| `LegalIssue`, `Holding`, `Argument`, `MaterialFact` | generated id | machine or human | provisional until approved |

## 3. Relations

| Relation | Source → target | Methods | Evidence | Meaning |
|---|---|---|---|---|
| `HAS_PARAGRAPH` | Decision → Paragraph | deterministic | no | the decision text contains the paragraph |
| `CITES` | Paragraph → Decision, Regulation, Statute, UnresolvedAuthority | deterministic | citation span | the paragraph cites the authority |
| `HAS_HOLDING` | Decision → Holding | machine, human | yes | the tribunal adopted the holding |
| `ARGUES` | Decision → Argument (+ `party`) | machine, human | yes | a named party advanced the argument |
| `REJECTS_ARGUMENT` | Holding → Argument | machine, human | yes | the holding rejects the argument |
| `ADDRESSES` | Holding, Argument → LegalIssue | machine, human | yes | concerns the issue |
| `INTERPRETS` | Holding → Regulation, Statute | machine, human | yes | the holding construes the provision |
| `HAS_MATERIAL_FACT` | Decision → MaterialFact | machine, human | yes | the decision states the fact as found or undisputed |

Review status: deterministic edges are `not_required`, because their correctness rests on
integrity checks and deterministic extraction. Interpretive edges start `unreviewed` and
move to `approved` or `rejected` only through a human review recorded in the approval
system (WP11).

## 4. Deterministic extraction rules

- Paragraphs come from segmentation (`documents/segmentation.py`).
- `CITES` targets come from citation extraction:
  - GAO citations resolve to a corpus decision when the docket is known, and otherwise to
    `UnresolvedAuthority`.
  - FAR, DFARS and C.F.R. citations become `Regulation`; U.S.C. citations become `Statute`;
    court reporters become `UnresolvedAuthority` until court decisions are ingested.
  - `Id.` follows its resolved antecedent.
- Record citations (`AR, Tab`, `COS at`) and the decision's own caption produce no edge.

## 5. Re-indexing and temporal applicability

- Re-indexing a decision atomically replaces its deterministic structure and **preserves**
  every interpretive edge and the paragraphs those edges reference. Review work is never
  silently discarded.
- Paragraph keys are version-pinned, so an interpretation stays attached to the exact text
  that was reviewed. When a new version appears, carrying an interpretation forward is a
  review decision, not an automatic one.
- Regulation versions and effective dates are not modelled yet (no regulation corpus).
  `Regulation` nodes are therefore citation targets only and say nothing about which text
  was in force on a given date.

## 6. Planned extensions (not implemented)

Added only when a work package needs them and evaluation shows they help:

- `SourceVersion` and effective-date ranges for regulations, plus `SUPERSEDES` between
  regulation versions, once the eCFR or FAR corpus is acquired.
- `DISTINGUISHES` and `APPLIES`/`LegalRule`.
- `Contractor`, `GovernmentAgency`, `Solicitation`, `EvaluationFactor`, `Outcome` and
  `Remedy` as metadata entities, sourced from verified fields only.
- `HumanReview` and `ExtractionRun` remain records in PostgreSQL (approvals, runs) that edges
  reference by id, rather than graph nodes.

## 7. Schema evolution

- Additive changes (a new type or relation) need a code change to `schema.py`, tests, and an
  update to this file.
- Changing the meaning of an existing relation is a breaking change: introduce a new relation
  type, migrate with a script that records an `ExtractionRun`, and keep the old edges until
  they have been reviewed.
- Graph content is always rebuildable from PostgreSQL (deterministic structure) plus the
  approval records (interpretive edges). Neo4j is a derived index, not the system of record.
