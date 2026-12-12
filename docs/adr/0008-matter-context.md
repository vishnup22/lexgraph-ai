# ADR-0008: Matter context: approved items, versioned history, whole-item assembly

- Status: accepted (LEX-004)
- Date: 2026-12-12

## Context

Follow-up questions must build on what the attorney has established for a matter (facts,
issues, authorities, instructions, corrections) without anything unapproved, superseded or
contradicted silently shaping an answer. What a model was shown must be reproducible, and
an approval must not survive a change to what the approved run was shown.

## Decision

- A `context/` layer (allowed imports: common, persistence, security, workflows). Items live
  in PostgreSQL (migration 0006), scoped by tenant and matter. Content is immutable
  (trigger); only status changes. Status flows: proposed → approved | rejected;
  approved → rejected (withdrawal) | superseded | stale.
- Only an attorney approves, naming the content hash. Proposing needs `run_workflow`.
- Each change locks the matter row, increments `matters.context_version` and appends one
  event per changed item. Any earlier version's statuses are reconstructed from the events.
- Rejecting or superseding an item marks every open item depending on it (transitively)
  stale. In the same transaction, every run that read a withdrawn or stale item, or an item
  that a newly approved item contradicts (a correction, or a differing item on the same
  subject), loses its approvals: existing gates are invalidated and the run is marked so that
  any gate it creates later is created invalidated (`workflow_runs.approvals_invalidated`).
  A run records every approved item it read in the same transaction as the read
  (`run_context_items`), so no change can slip between the two.
- Each decision's note is kept in its history event; a later decision never erases it.
- Context packages are keyed per run step (run, step, content hash), so two runs with
  identical inputs each keep their audit record.
- Assembly is deterministic code. A per-role policy assigns token shares to sections
  (the verifier never sees instructions or facts). Relevance is word overlap with the
  query. Selection takes whole items only, so a qualification is never cut. The unused
  share flows to remaining items, and every omission is reported with its reason. Approved
  items that disagree, contradict an approved correction, or cite evidence outside the
  run's snapshot are withheld and reported.
- The research planner (prompt v2) receives the researcher context, including the
  conversation's earlier attorney questions. The context package records the version and
  every entry's hash, and the report states which context version was used.
- Conversations and messages are immutable, ordered per conversation, and linked to the
  runs they started.

## Alternatives considered

- Model-based summarization of context. Rejected: it can drop a qualification and is not
  reproducible. Compression here is selection of whole items.
- Semantic (embedding) relevance. Deferred until evaluation (LEX-011) shows lexical overlap
  is insufficient, so that no model dependency enters the deterministic path.

## Consequences

- Token counts are estimates (about four characters per token), not tokenizer counts.
- A run whose approvals were invalidated by a context change can never be approved, even
  after a rewind. The attorney starts a new run, which reads the current context (LEX-008
  adds the review tooling).
- A run is linked to every approved item it read, including items assembly then omitted.
  This is conservative: changing an omitted item also invalidates the run.
- Only the research planner consumes context so far. The verifier, opposing-counsel and
  summarizer policies exist and are tested, but are wired in by LEX-006, LEX-007 and LEX-009.
