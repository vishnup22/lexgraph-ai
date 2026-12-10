# ADR-0002: Deterministic, in-house citation extraction for procurement-law forms

- Status: accepted for WP03a; revisit in WP08
- Date: 2026-12-08

## Context

Citation extraction is deterministic work and must not use an LLM. The forms that dominate
GAO bid protest decisions are GAO B-numbers with Comptroller General Procurement Decisions
(CPD) references, FAR/DFARS sections, C.F.R., U.S.C., federal reporters, agency-record
citations (`AR, Tab`, `COS at`), and `Id.` short forms. Inspection during WP00 showed U+2010
hyphens inside B-numbers, so matching must be Unicode-aware.

## Decision

Implement a small, bounded-regex extractor (`lexgraph.citations`) that runs on the match
form and reports exact original spans, normalized lookup keys, and explicit warnings
(invalid dates, CPD-year mismatches, out-of-range regulation parts, unresolved `Id.`). It
never corrects what it finds. Within a document, `Id.` resolution is scoped to the body or to
a single footnote.

## Alternatives considered

- **Free Law Project `eyecite`** (court reporter citations): likely stronger for case-law
  reporters, but it does not cover GAO, CPD, FAR or record citations. Its current version,
  licence and Python 3.14 support were **not verified** in this session (OPEN). Evaluate
  in WP08 for reporter citations specifically, against the WP14 benchmark.
- **An LLM extractor**: rejected (AGENTS.md §1.5).

## Consequences and known limitations

- An authority named inside a record citation's description is not reported separately
  (PLAN.md risk R-3).
- Accuracy so far is measured only on hand-labelled synthetic text. Real-corpus precision and
  recall are unknown until WP02 and WP14.
