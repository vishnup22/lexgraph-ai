# PHASES.md — LEX feature-branch roadmap

Engineering rules: `AGENTS.md`. Work packages (WP00–WP19), progress and session history:
`PLAN.md`. Audit findings and per-phase limitations: `REMEDIATION.md`. Decisions:
`docs/adr/`.

The LEX phases build on the code-level work packages already done (WP03–WP16). Each phase
extends existing components in place and does not restart the architecture. Each phase is
one feature branch from the latest `develop`, merged by PR after review and CI. `main` is
never updated by a phase.

Status labels used below and in the final report:

| Label | Meaning |
|---|---|
| IMPLEMENTED | code exists and passes the quality gates |
| MOCK-TESTED | behaviour tested only with labelled MOCK models or a mocked API |
| INTEGRATION-TESTED | tested against real local PostgreSQL / Neo4j / Qdrant |
| PARTIAL | part of the scope is implemented; the rest is listed |
| BLOCKED | needs an owner decision or external authorization (OPEN-2, OPEN-6, OPEN-7) |
| NOT YET MEASURED | no accuracy figure exists (no real corpus, no attorney labels) |

Constraints for every phase (owner directives in `PLAN.md` §2): synthetic fixtures only,
labelled MOCK models only, no government data, no model downloads, no paid providers, no
deployment, no spending.

## Phase map

| Phase | Title | Builds on (WP) | Depends on | Status |
|---|---|---|---|---|
| LEX-001 | Accuracy and security remediation | WP08, WP09, WP15 | — | merged (PR #1) |
| LEX-002 | Semantic retrieval intelligence | WP05 | LEX-001 | merged (PR #2) |
| LEX-003 | Semantic legal ontology | WP04 | LEX-002 | merged (PR #4) |
| LEX-004 | Context engineering and management | WP11 | LEX-001 | merged (PR #5) |
| LEX-005 | MCP gateway and architectural flexibility | WP06 | LEX-002 | merged (PR #6) |
| LEX-006 | Agentic workflow orchestration | WP07, WP09, WP10 | LEX-002, LEX-004 | merged (PR #7) |
| LEX-007 | Independent evidence and assertion verification | WP08, WP09 | LEX-006 | merged (PR #8) |
| LEX-008 | Human validation and approval workflows | WP11 | LEX-003, LEX-004, LEX-006 | merged (PR #9) |
| LEX-009 | Document intelligence and hierarchical summarization | WP03, WP12 | LEX-004, LEX-008 | merged (PR #10) |
| LEX-010 | Attorney-first conversational workspace | WP12, WP13 | LEX-004 – LEX-009 | merged (PR #11) |
| LEX-011 | Evaluation and benchmarking infrastructure | WP14 | LEX-002 – LEX-007 | merged (PR #12) |
| LEX-012 | Security, reliability and deployment preparation | WP15, WP16 | all | merged (PR #13) |

Blocked across all phases: real-corpus acquisition (WP02, OPEN-2), real model and
embedding providers (OPEN-6), hosting (OPEN-7), attorney-labelled benchmarks (WP14). These
block **measurement and deployment**, not code: each phase builds the interfaces and tests
them with synthetic data and MOCK providers.

**Roadmap status (2026-12-14).** Every phase above is merged into `develop`; the last is
LEX-012 (PR #13, `b91542d`). CI on `develop` passes: 718 tests on Python 3.12 and 3.14 with
live PostgreSQL, Neo4j and Qdrant (coverage 98.43% / 98.27%), the web job (10 unit tests, 44
MOCKED-API e2e tests) and the secret scan. No phase is in progress. The owner has stopped
feature development; the next step is the independent full-system audit
(`FULL_SYSTEM_AUDIT.md`), and remediation starts only after the owner authorizes it. Every
accuracy-dependent capability remains NOT YET MEASURED, and the BLOCKED items above are
unchanged.

---

## LEX-003 — Semantic legal ontology

**Business value.** Attorneys can find holdings, arguments and issues across decisions, and
can see which party said what and whether a human has checked it. This turns a citation
graph into a reviewable legal knowledge base without ever presenting a model's reading as
an established fact.

**Scope.**
- Extend the schema (`ontology/schema.py`, `ONTOLOGY.md`) with `Claim` (a protest ground),
  `Proposition`, `Outcome` and `Remedy` nodes, and with the relations `RAISES_CLAIM`
  (Decision → Claim, party), `RESOLVES` (Holding → Claim), `HAS_OUTCOME` and
  `ORDERS_REMEDY`. A party's argument and the tribunal's finding stay distinct relations.
- Interpretive ontology items are stored in PostgreSQL, the system of record (ADR-0003).
  Each item has document and version attribution, verified evidence spans, extraction
  provenance (run, model, prompt version), a temporal applicability window and a
  persistent review state. This removes the LEX-001 limitation that interpretive graph
  nodes had no attribution and were withheld entirely.
- A machine extraction workflow, run through the gateway: candidate items must quote their
  evidence verbatim; quotations are checked deterministically; candidates with unverified
  or out-of-scope evidence are rejected, not repaired. Every item starts `unreviewed`.
- Deterministic entity resolution: the same normalized label in the same scope gets the
  same key, and duplicates are merged, never invented.
- Relationship validation against `RELATIONS` before storage.
- Snapshot-aware, PUBLIC-only traversal: an item is visible only when its source version is
  in the snapshot and PUBLIC. Unreviewed items are always labelled provisional.
- Retrieval integration: an `ontology` hop surfaces paragraphs that evidence approved items
  sharing a legal issue with the seed passages.
- Fix the deterministic graph writer overwriting a cited Decision node's title with the
  citing text (`REMEDIATION.md`).

**Acceptance.** No item can be stored without verified evidence. Machine items start
unreviewed and cannot be presented as approved. Approved items appear in traversal only
inside their snapshot and only if PUBLIC. The ontology hop is off by default and filtered
like every other retrieval method. The architecture test passes.

**Regression tests.** Schema rule tests (party versus tribunal, evidence required,
provenance). Extraction with fabricated, altered and out-of-scope quotations (all
rejected). Review state transitions. Snapshot and classification isolation of traversal.
The Decision title is not overwritten. Ontology hop filtering.

**Blocked / not measured.** Extraction quality on real decisions: NOT YET MEASURED (OPEN-2,
OPEN-6). Regulation effective-date modelling needs a regulation corpus (BLOCKED).

## LEX-004 — Context engineering and management

**Business value.** Each matter remembers what the attorney has established: approved facts,
issues, authorities and corrections. Follow-up questions build on it, and nothing
superseded or unapproved silently shapes an answer.

**Scope.**
- A new `context/` layer. It holds persistent matter context items (fact, issue, authority,
  instruction, correction), each with a kind, text, provenance (attorney, approved run
  output, evidence ids), status (proposed, approved, rejected, superseded, stale), version
  and content hash.
- Conversations and messages, persisted per matter, with follow-up linkage to runs.
- A context assembler. It builds role-specific context (researcher, verifier, opposing
  counsel, summarizer) with dynamic selection by relevance, explicit token allocation per
  section, and compression that keeps whole items. It never cuts inside an item, so a
  qualification is never dropped. Omitted items are reported.
- Context versioning: every change increments the matter's context version. Context
  packages record the version and the item hashes they used.
- Deterministic conflict detection: approved items on the same subject that disagree, items
  contradicting an attorney correction, and items whose evidence left the snapshot.
- Dependency tracking: an item records what it depends on. Superseding or rejecting an
  item marks its dependants stale and invalidates approvals bound to that context.
- Authorization revalidation on every assembly; tenant and matter isolation on every read.

**Acceptance.** Context is never shared across matters or tenants. Superseded, rejected
and stale items never enter a context package. Over-budget assembly omits whole items and
reports them. A dependency change invalidates its dependants. Every package is
reproducible from its recorded version.

**Regression tests.** Isolation (cross-tenant, cross-matter, revoked member).
Supersession and dependency cascades. Conflict cases. Budget allocation and omission
reports. Qualification preservation under compression.

## LEX-005 — MCP gateway and architectural flexibility

**Business value.** Firms can plug LexGraph's verified tools into other assistants, and can
switch model, embedding, reranking, graph or vector providers by configuration rather than
by rewriting.

**Scope.**
- An MCP server endpoint (JSON-RPC 2.0: `initialize`, `tools/list`, `tools/call`) built
  in-house with no new dependency. It is authenticated, has per-tool permissions,
  tenant/matter scoping and audit. Tools: search, evidence lookup, quotation verification,
  citation verification and matter context read. Untrusted tool input is validated, and
  tool output is data, never instructions.
- The tool allowlist is enforced through the existing `ToolRegistry`.
- Provider configuration contracts for chat, embedding and reranking backends, with MOCK
  implementations labelled as such. Configurable retrieval and workflow execution
  policies (validated configuration files; defaults unchanged).
- An ADR for MCP and provider flexibility.

**Acceptance.** An unauthenticated or unauthorized MCP call is refused and audited. Tool
results respect PUBLIC-only and matter isolation. Unknown tools and malformed requests get
JSON-RPC errors. Provider switch is a configuration change covered by tests.

**Regression tests.** JSON-RPC conformance (ids, errors, batch refusal). Authorization
per tool. Injection-shaped input treated as data. Configuration validation.

**Blocked.** Real providers (OPEN-6).

## LEX-006 — Agentic workflow orchestration

**Business value.** Research that resembles an associate's process: break the question
into issues, research each, look for contrary authority, check whether the evidence is
sufficient, and go back for more only where it is not. It stays within a fixed budget, and
every step is recorded.

**Scope.**
- A hierarchical research workflow (new version of `research`, older runs still
  resumable). The planner decomposes the question into issues. Per-issue retrieval runs
  in parallel with bounded concurrency. A separate contrary-authority role searches for
  adverse authority. A deterministic evidence-sufficiency and coverage assessment follows,
  then targeted follow-up research for insufficient issues (at most a fixed number of
  passes). Then synthesis, independent verification, a deterministic quality review, the
  report and the attorney gate.
- Conditional steps (skipped with a recorded reason), persistent per-pass state,
  cancellation checks inside loops, per-run budgets as today.
- Cancellation of in-flight model calls on revocation or cancel (REMEDIATION.md).

**Acceptance.** The number of passes and calls is bounded by configuration, never by
model output. Each pass is persisted and resumable. Coverage and sufficiency are computed
deterministically and shown. Contrary authority is reported separately. The verifier role
differs from the author role.

**Regression tests.** Loop bounds under adversarial planner output (too many issues,
repeated queries). Resume after a crash mid-pass. Cancellation mid-pass. Budget
exhaustion. A degraded backend in one branch.

## LEX-007 — Independent evidence and assertion verification

**Business value.** An attorney can paste text and get every citation and quotation
checked against the corpus deterministically, and can have a single assertion verified
independently, with the result explained.

**Scope.**
- A deterministic citation and quotation check of arbitrary text, with no model call:
  existence, name, date and quotation fidelity, reusing `verification/`.
- Single-assertion verification as a workflow (retrieve, then the independent verifier,
  then deterministic status), and a re-verification of research assertions against the
  contrary authority found in LEX-006.
- Adversarial synthetic fixtures (fabricated dockets, misattributed quotes, dropped
  qualifications, mixed genuine and fabricated support).

**Acceptance.** No model call in the citation check. Every adversarial fixture gets the
documented status. Positive statuses keep the LEX-001 rules.

**Not yet measured.** Verification accuracy on real briefs (WP14).

## LEX-008 — Human validation and approval workflows

**Business value.** Review happens where the work is: approve, reject, request revisions,
request more research, or comment, on a single assertion, an evidence span, an ontology
item or the final report. An approval always means "this exact version".

**Scope.**
- Persistent reviews: target type (report gate, assertion, evidence, ontology item,
  context item), target id, the artifact's SHA-256, action, comment, reviewer, time.
- Authorization by role and matter membership. Only attorneys decide; comments are
  allowed for matter members.
- Request revision rewinds the run to synthesis. Request research starts a linked
  follow-up run carrying the reviewer's note.
- Version binding: a review whose artifact hash no longer matches is shown as
  invalidated. Context or evidence changes invalidate dependent approvals (LEX-004).

**Acceptance.** No review without matching hash and authorization. Invalidated reviews
never count as approval. Every action is audited.

## LEX-009 — Document intelligence and hierarchical summarization

**Business value.** Attorneys read long decisions faster: an executive summary, then key
facts, issues, arguments, holdings and outcome, then for every paragraph a one-sentence
summary, a short summary, and the exact original paragraph.

**Scope.**
- A summarization workflow, run through the gateway in batches of paragraphs. Each summary
  is stored as derived text, separate from the source, with model, prompt version, hash
  and an `AI-generated, unreviewed` label. The document summary cites the paragraphs it
  rests on, and uncited or out-of-scope references are rejected.
- Deterministic document comparison (paragraph alignment by hash plus text diff), with no
  model call.
- Reader API: paragraphs with their summaries, citations and evidence spans.

**Acceptance.** Original text is never altered or replaced. Every summary is labelled and
attributable. Partial summarization is reported as partial.

**Not yet measured.** Summary quality (needs real models and reviewers).

## LEX-010 — Attorney-first conversational workspace

**Business value.** One simple place to work. Ask a question in plain language, get a short
answer with sources, open the detail if needed, and approve or push back inline. The
engineering views stay out of the way.

**Scope.**
- Navigation: Home, Chat, Matters, Library, Reviews. Search, graph and admin views move
  to a secondary menu.
- Chat: a collapsible conversation sidebar, a matter selector, attachments (classified
  uploads), suggested tasks, and a request router that maps a message to a supported
  workflow (research, summary, citation check, assertion check, opposing counsel,
  comparison, memorandum, matter briefing). The router is deterministic; an ambiguous
  message asks the attorney to choose.
- Progressive disclosure: executive summary, then detailed analysis, then the full
  research and verification record. Qualifications and unresolved issues appear at every
  level.
- Evidence inspector, clickable citations, the reader with summaries clearly labelled as AI
  output, inline review controls, and light and dark modes.

**Acceptance.** The UI never shows a status, metric or result the API did not return.
Mocked-API end-to-end tests cover each journey.

## LEX-011 — Evaluation and benchmarking infrastructure

**Business value.** Before relying on the system, the firm can measure it. Each design
choice (dense versus keyword, graph, multiple passes, verification) is tested by a
reproducible experiment.

**Scope.**
- E1–E8 reconciled with the owner's definitions: keyword, dense, hybrid, reranking,
  graph-assisted, multi-pass research, independent verification, full context-aware
  agentic architecture.
- Experiment manifests (configuration, benchmark hash, snapshot, code version), a
  reproducible runner, adversarial fixtures, and metrics for retrieval, verification
  safety and report quality.
- Every synthetic or MOCK-model result is labelled and never reported as accuracy.

**Blocked.** Real results (OPEN-2, OPEN-6, attorney labels).

## LEX-012 — Security, reliability and deployment preparation

**Business value.** The platform is ready for a controlled pilot once data, model and
hosting decisions are made.

**Scope.**
- Upload validation and quarantine (size, encoding, control characters, type).
- Audit-volume limits and an admin audit view (REMEDIATION.md).
- A threat model.
- Configuration contracts for local and cloud deployment.
- A full-stack local smoke test, a comprehensive regression run, and an updated
  `DEPLOYMENT.md`.

**Blocked.** Cloud deployment and production readiness (OPEN-7).
