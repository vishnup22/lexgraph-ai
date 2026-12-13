# ADR-0011: Attorney reviews bound to artifact versions

- Status: accepted (LEX-008)
- Date: 2026-12-12

## Context

Before LEX-008 an attorney could only approve or reject a whole report at its gate, rewind a
run to a numbered step, or decide ontology relationships and context items in their own
flows. LEX-008 asks for review where the work is: approve, reject, request a revision,
request more research, or comment, on a single assertion, an evidence passage, an ontology
item or the report. An approval must always mean "this exact version". Invalidated reviews
must never count as approval, and every action must be audited.

## Decision

- **One append-only `reviews` table** (migration 0008). A trigger blocks updates and
  deletes. Each review
  stores the target type and id, the SHA-256 the reviewer was shown, the action, a required
  comment, the reviewer and the time. A run target (report, assertion, evidence) also stores
  the **step row** it was made on.
- **Hashes are computed by the server.** `GET /api/runs/{id}/review-targets` lists the
  report, each assertion (`assertions/<index>`) and each cited evidence passage. A passage's
  hash covers every quotation the report takes from it. A review that names a different
  hash is refused (409).
- **Validity is derived when read, never stored.** A run review no longer applies when:
  - its step row was superseded by a revision, even if the new text is identical;
  - the matter context the run used has changed (LEX-004 `approvals_invalidated`);
  - for a report decision, its gate was invalidated. Cancelling a run invalidates only its
    pending gate; reviews of unchanged assertions and passages still describe that text.

  A context-item comment no longer applies when the item is superseded, stale or changed.
  A revision or research request is an action already taken, not a judgment of a version,
  so the revision it causes does not mark it as no longer applying.
  Decisions on a run whose context changed are refused; comments are still accepted.
- **One code path per decision.**
  - Approving or rejecting the report *is* the gate decision: `ApprovalService` records the
    review in the same transaction, whether it is called from `/gates/{id}/decision` or
    `/reviews`.
  - Request revision uses the existing rewind, in one transaction with its review. Gate
    decisions and rewinds lock the run row before the gate, so they cannot deadlock.
  - Request research uses the engine's normal `start`, with a hook that writes the linked
    review in the run's own transaction.

  Ontology relationships and context items keep their existing hash-bound decision flows,
  which remain the record of their status. Here they can only be commented on.
- **Authorization.** Decisions need `approve_output` and membership of the matter
  (attorneys). Comments need membership (`view_matter`). Tenant and matter are checked on
  every read and write. A run must belong to the matter named in the request.
- **Revision.** Request revision rewinds the run to its `synthesize` step. Workflows without
  synthesis (brief, assertion verification) refuse it. The next synthesis renders prompt
  `synthesizer` v2. It receives the revision requests as JSON, keeping the attorney's
  request apart from the finding it concerns. The finding is earlier model output, and the
  prompt marks it as data, never an instruction. The prompt also states that no request
  relaxes the evidence rules. If the rerun finds no evidence, each request is listed as not
  addressed. Without a request, v1 is still used,
  so earlier runs stay reproducible. The requests are recorded in the context package. At
  most 5 revisions per run; after that, start a new run.
- **More research.** Request research starts a run of the same workflow on the same corpus
  snapshot. Its question is the original question plus the attorney's note, never the
  finding: model output must not become text that later steps treat as the attorney's. The
  review links the run to the finding. The run and its review are written in one
  transaction, re-checked under a lock on the original run, so a stale hash writes
  neither.
  A question too long for the workflow is refused, never truncated. Only research workflows
  accept it.

## Consequences

- No review state can drift from the artifact it describes: validity is a query over the
  current rows, not a flag that has to be kept in sync.
- An approval of an assertion or passage records an attorney's judgment. It does not mark
  the assertion `human_validated` inside the report and does not release the run's gate;
  only the report decision does.
- Not yet built: per-paragraph review in the document reader (LEX-009 and LEX-010), and
  review assignment or notifications.
