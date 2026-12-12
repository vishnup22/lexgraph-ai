# ADR-0010: Issue-based, multi-pass research (research v2)

- Status: accepted (LEX-006)
- Date: 2026-12-12

## Context

Research v1 ran a single plan → retrieve → synthesize → verify → challenge → report
sequence. It searched every planned query together, so it could not tell which issue was
well supported and which was not, did not look for adverse authority on purpose, and never
went back for more. LEX-006 asks for research closer to an associate's process. It must not
give a model control over how much work is done, and it must not add agents that do not
improve accuracy.

## Decision

- **A new workflow version, not a new engine.** `research` v2 is a fixed list of persisted
  steps: plan → research → contrary → follow_up_1 → follow_up_2 → retrieve → synthesize →
  verify → challenge → quality → report (attorney gate). v1 runs that are still pending
  resume with v1's own steps (`WorkflowDefinition.previous`). Synthesis, independent
  verification and the challenge step are reused unchanged.
- **Models propose; code decides.** The planner (prompt `research_planner` v3) proposes
  issues with queries. `agents.issues` keeps at most 5 distinct issues and at most 4
  distinct queries per search. It never searches a query twice, even for another issue,
  because that would credit one issue's evidence to another. Repeated and surplus issues
  are reported as not researched.
- **Per-issue retrieval in parallel, bounded.** At most 3 branches run at a time
  (`asyncio.TaskGroup`). A branch whose search fails is recorded on its issue as degraded,
  without backend detail, and the others continue. Revocation, cancellation and budget
  exhaustion still stop the run.
- **Contrary authority is a separate role and a separate result.** The
  `contrary_researcher` prompt writes at most 2 adverse queries per issue. Passages found
  only by those queries are reported as *possible* contrary authority, not as verified
  adverse holdings. They are also passed to synthesis and the challenge step.
- **Sufficiency is deterministic.** An issue is sufficient with at least 3 distinct
  passages from at least 2 documents. This is a coverage measure, not a judgment of legal
  adequacy, and the report says how it was computed.
- **Follow-up is bounded by the step list.** Exactly two follow-up steps exist. Each runs
  only for insufficient issues that are not exhausted, and otherwise records why it was
  skipped. The `follow_up_planner` prompt proposes up to 3 new queries. If none is new, the
  issue is marked exhausted and gets no further calls.
- **Consolidation is reported.** Evidence for synthesis is taken round-robin across issues,
  then contrary candidates, up to 40 paragraphs. The rest are listed in the report.
- **Quality review is rules, not a model.** It flags issues with no supported finding,
  insufficient issues, issues not researched, integrity failures, contrary candidates with
  no supported counterargument, and a degraded contrary search.
- **Cancellation reaches in-flight calls.** `StepContext.checkpoint` now also raises
  `RunCancelledError` when cancellation was requested. `StepContext.guarded` re-checks every
  2 s while a model call is awaited, and cancels the call (closing its connection) on
  revocation or cancellation. A cancelled step stores nothing.

## Consequences

- Each pass is a persisted step: a crash or failure resumes after the last completed pass
  without repeating its model calls or searches.
- The number of model calls is bounded by configuration: 1 plan + 1 contrary + at most 5 × 2
  follow-ups + synthesis + at most one verification per assertion + 1 challenge, all within
  the run's budget.
- The sufficiency thresholds are uncalibrated (NOT YET MEASURED). They need evaluation
  against an attorney-labelled benchmark before they can be called adequate (LEX-011).
- A provider may still bill for a request it had begun when the call was cancelled. The
  result is discarded, and cancellation is prompt but not instant (at most one poll interval).
