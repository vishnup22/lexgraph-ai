# PLAN.md — LexGraph AI master plan and progress tracker

Engineering rules: `AGENTS.md`. Claim labels used below: **VERIFIED** (inspected evidence),
**PROPOSED** (recommendation), **ASSUMPTION** (not independently established), **OPEN**
(needs approval or investigation).

## 1. Product goal

An accuracy-first, evidence-grounded, multi-agent legal research platform for U.S. federal
procurement law (initially GAO bid protests, FAR, and related tribunals) that measurably
improves research completeness, citation and assertion verification, and traceability, with
attorney approval gates on every consequential output. Target: deployed public-data MVP by
2026-12-13, demonstration 2026-12-14 (stretch goal; accuracy is not traded for the date).

## 2. Current constraints (owner directives)

| Date | Directive | Effect |
|---|---|---|
| 2026-12-08 | Do not access government sites or government data; focus on code. | WP02 (acquisition) is **blocked**. All tests use synthetic fixtures. Remaining dataset research for WP00 is paused. |
| 2026-12-08 | Mandatory engineering standards adopted. | Recorded in `AGENTS.md`; applied to all work below. |
| 2026-12-08 | No commits, pushes, deployments, or costs without approval. | Git repository initialized locally with no commits, no remote. |
| 2026-12-08 | Implement all unblocked code-level WPs without per-WP approval; build acquisition tooling but do not run it. | WP02 tooling done; execution blocked. |
| 2026-12-09 | Remediate audit findings on bugfix branches; do not commit or push a remediation until it is independently reviewed and approved. | LEX-001 implemented on `bugfix/lex-001-accuracy-security-remediation`, uncommitted, awaiting review. Findings tracked in `REMEDIATION.md`. |
| 2026-12-09 | LEX-001 provisionally approved subject to a second-pass review (graph disclosure, case-name identity, omissions and qualifications, short quotations, integrity vs verdict, revocation boundaries, deployment budget limits); defer audit-volume hardening to LEX-012. | Second pass implemented on the same branch, uncommitted, awaiting review. |
| 2026-12-12 | Complete the unblocked platform autonomously through LEX-003 – LEX-012: per phase, branch from `develop`, review, gates, PR, merge after CI; never merge into `main`; no data, model, deployment or spending changes. | Roadmap in `PHASES.md`; LEX-002 merged (PR #2). Completed 2026-12-14: LEX-012 merged (PR #13). |
| 2026-12-14 | Stop new feature development; move from implementation to full-system validation. Run an independent audit of the whole `develop` codebase without changing application behaviour; remediation needs separate authorization. `main` stays unchanged. | Audit reported in `FULL_SYSTEM_AUDIT.md`, data plan in `REAL_DATA_INTEGRATION_PLAN.md`. No feature work in progress. |

## 3. Delivery realism (stated plainly)

As of 2026-12-08 the stretch date is five days away. A deployed MVP that meets the accuracy
bar is **not realistic** by 2026-12-13: there is no corpus (WP02 blocked), no benchmark
(WP14), and no deployment approval. What is realistic: a tested deterministic verification
core, the API foundation, and a clearly scoped plan. The demo should show only functionality
that genuinely works, with real (if small) measured results.

## 4. Work packages

Status: `done` · `in progress` · `next` · `planned` · `blocked` · `paused`.

Quality gates that apply to **every** work package (from `AGENTS.md` §10): Ruff format and
lint (incl. complexity ≤ 10) clean; `mypy --strict` clean; all tests pass; coverage floors
(core ≥ 90%, verification/authorization/approval ≥ 95%); architecture layering test passes;
pip-audit reports no known vulnerabilities; vulture reports no dead code; no secrets; an
independent code review (`AGENTS.md` §12) with verified issues fixed; a completion report.

| WP | Title | Status | Depends on |
|---|---|---|---|
| WP00 | Requirements, research, architecture | paused (data research) | — |
| WP01 | Repository and development infrastructure | done | — |
| WP02 | Data acquisition and corpus manifests | tooling done; **execution blocked** (OPEN-2) | WP01 |
| WP03 | Document normalization, citations, provenance | done (WP03a + WP03b) | WP01 |
| WP04 | Legal ontology and graph ingestion | done (code; deterministic edges only, ONTOLOGY.md) | WP03 |
| WP05 | Retrieval and reranking | done (code; quality unmeasured) | WP03 |
| WP06 | Tool services and model gateway | done (code; no provider configured, OPEN-6) | WP01 |
| WP07 | Multi-agent workflow orchestration | done (code; ADR-0004) | WP06, WP11 |
| WP08 | Citation resolution and verification | done (code) | WP03, WP05 |
| WP09 | Assertion extraction and evidence verification | done (code; accuracy unmeasured) | WP05, WP06, WP08 |
| WP10 | Adversarial research and opposing counsel analysis | done (code) | WP09 |
| WP11 | Context engineering and persistent human gates | done (code) | WP03 |
| WP12 | Research workspace and legal reader (frontend) | done (code; mocked E2E) | WP03, WP11 |
| WP13 | Ontology explorer and verification interface | done (code; mocked E2E) | WP04, WP09, WP12 |
| WP14 | Benchmark construction and accuracy evaluation | harness done; **benchmark blocked** (needs corpus + attorney labels) | WP02, WP05, WP09 |
| WP15 | Security and authentication | done (code) | WP01 |
| WP16 | Cloud deployment and observability | containers + compose done; **cloud blocked** (OPEN-7) | WP15 |
| WP17 | End-to-end acceptance and demonstration | **blocked** (needs WP02 data, OPEN-6 models) | all Release A |
| WP18 | Matter management and administrative automation | Release C | WP15 |
| WP19 | Government contracting opportunity intelligence | Release C | WP02 |

### WP01 — Repository and development infrastructure
- **Objective:** a monorepo where every quality gate runs locally and in CI.
- **Scope:** uv workspace (`packages/lexgraph`, `services/api`); Ruff, mypy strict, pytest
  with coverage floors, architecture layering test, pip-audit, vulture, pre-commit config
  (incl. gitleaks), GitHub Actions CI definition (not pushed), `.gitignore`, `.env.example`,
  FastAPI service skeleton with liveness/readiness, structured JSON logging, and correlation ids.
- **Non-goals:** Docker Compose datastores (added in the first WP that uses them), auth (WP15),
  frontend tooling (WP12).
- **Acceptance:** `uv sync` succeeds from clean; all gates in §4 pass; `/healthz` and `/readyz`
  respond; every response carries `X-Correlation-ID`; architecture test fails on a seeded
  violation.
- **Risks:** Python 3.14 wheel availability for future ML dependencies (mitigation: CI matrix
  3.12 and 3.14). Rollback: delete generated environments; no external state.
- **Result (2026-12-08):** acceptance met, except that pre-commit and CI run only once a git
  repository exists (OPEN-1). The CI workflow file is written and parses but has never run on
  GitHub.

### WP02 — Data acquisition and corpus manifests (blocked)
- **Objective:** a reproducible, manifest-driven acquisition of public legal sources into
  immutable raw storage with hashes, licenses, and provenance.
- **Acceptance:** re-running acquisition is idempotent; every raw object has a SHA-256 hash,
  a source URL, a license, and an acquisition timestamp; the validation corpus is pinned by
  manifest hash. Unblocks when the owner lifts the data directive.

### WP03 — Document normalization, citations, provenance (synthetic scope)
- **Objective:** turn acquired text into immutable, integrity-checked document versions with
  stable paragraph and evidence ids, extracted citations, and parse-quality verdicts.
- **Scope (WP03a, now):** id grammar; match-form normalization with offset maps; document,
  version, paragraph, and provenance models with integrity invariants; deterministic paragraph
  and footnote segmentation; citation extraction and normalization (GAO, CPD, FAR, DFARS, CFR,
  U.S.C., reporters, record cites, `Id.`); evidence registry resolving ids to exact source
  spans; parse-quality validation with quarantine verdicts; exact-duplicate detection.
- **Scope (WP03b, next):** PostgreSQL persistence with transactional, idempotent ingestion,
  quarantine table, snapshot activation and rollback; Docker Compose for PostgreSQL.
- **Non-goals:** PDF parsing (WP02 source dependent), near-duplicate detection (after corpus
  inspection), ontology extraction (WP04).
- **Acceptance:** a document version cannot be constructed if any paragraph differs from its
  raw span or any hash mismatches; every citation span in the output maps to the exact
  original characters; malformed, unknown, and out-of-range evidence ids are rejected;
  segmentation and extraction pass golden tests on synthetic fixtures; re-processing identical
  input yields identical ids (determinism test).
- **Accuracy tests:** citation extraction precision and recall on a labeled synthetic set
  (reported as development-set numbers only, never as benchmark results).
- **Security:** no network access; input size limits; regexes are bounded (no catastrophic
  backtracking).
- **Risks:** real-corpus formatting variance is unknown until WP02 (synthetic fixtures model
  formats observed during WP00 inspection; see §7). Rollback: pure library, no state.
- **Result WP03a (2026-12-08):** acceptance criteria met on synthetic data. The hand-labelled
  fixture (16 citations) is extracted exactly; this is a development check on one synthetic
  document written by the developer, **not** an accuracy result.
- **WP03b acceptance (next):** PostgreSQL schema migrations; ingestion is transactional and
  idempotent (re-running a batch changes nothing); quarantine and rejection records are
  persisted (rejections without content); provenance is stored per acquisition (ADR-0001);
  cross-version paragraph reconciliation by hash; snapshot activation and rollback are atomic;
  integration tests run against a real PostgreSQL container; `/readyz` checks the database.

### WP03b – WP16: results (2026-12-08, code level)

"Done (code)" means: implemented; tested with unit tests and with integration tests against
real local PostgreSQL, Neo4j and Qdrant; all quality gates pass. It does **not** mean
validated on real legal data, measured for accuracy, or production-ready. Model behaviour is
tested only with labelled MOCK backends.

- **WP03b persistence.** Forward-only checksummed migrations (0001–0004). Transactional,
  idempotent ingestion with quarantine and rejection records. Immutability triggers.
  Snapshots with atomic activation and rollback.
- **WP02 acquisition tooling.** Manifest-driven fetcher: host allowlist, robots.txt, rate
  limit, bounded retries, size cap, hash verification. It refuses to run without explicit
  `--authorized`. GAO JSONL importer. **Never executed against a government source.**
  Missing adapters are listed in `docs/data-sources.md`.
- **WP04 ontology.** Typed node and relation schema with mandatory provenance
  (`ONTOLOGY.md`). Deterministic HAS_PARAGRAPH/CITES edges. Interpretive edges need
  evidence, run, model and prompt metadata, and start `unreviewed`. `GraphStore` protocol
  with a Neo4j implementation. No LLM ontology extraction has run.
- **WP05 retrieval.** Postgres full-text and exact citation lookup, dense retrieval
  (embeddings + Qdrant), RRF fusion, co-citation graph expansion, optional reranker and
  multi-query. Every query is scoped to a snapshot. Stale hits are dropped and counted.
  Backend failures are reported as degraded. Index reconciliation and sync.
- **WP06 gateway.** Role routing (the verifier must differ from the extractor), versioned
  TOML prompts, budget enforcement, Pydantic-validated output with one corrective retry, an
  OpenAI-compatible backend, and a tool allowlist registry (ADR-0005).
- **WP07/WP11 workflows.** Persistent engine with leases, atomic step commits, context
  packages, model-call records, bounded retries, cancellation, and approval gates bound to
  the output hash. Rewind invalidates dependent gates (ADR-0004).
- **WP08 verification.** Quotation verification (exact, normalized, edited with
  ellipsis/brackets), citation existence and metadata checks against the snapshot, and the
  support contract.
- **WP09/WP10 agents.** Research workflow (plan → retrieve → synthesize → verify →
  challenge → report → attorney gate) and brief verification workflow. Assertion status is
  decided deterministically from verified quotes plus an independent verifier verdict.
  Opposing-counsel counterarguments are verified the same way.
- **WP15 security.** scrypt passwords, hashed session tokens, lockout, roles and
  permissions, tenant and matter isolation, append-only audit log with correlation ids,
  CSRF header, login rate limiting, HttpOnly SameSite=Strict cookies.
- **API and CLI.** FastAPI routes for auth, matters, runs, gates, reader, evidence, search
  and graph. `lexgraph-admin` CLI for migrate, tenants and users, ingest, snapshot, index,
  acquire, evaluate and worker.
- **WP12/WP13 frontend.** React + TypeScript UI (`services/web`): login, matters, workflow
  start, run detail with report, assertion verification cards, evidence links, attorney
  gate panel, legal reader with citation and evidence-span highlighting, search, and the
  ontology explorer. Playwright E2E runs against a MOCKED API.
- **WP14 evaluation harness.** Benchmark format with a held-out test split, metrics,
  citation and quote runners, and E1–E8 retrieval ablations (`EVALUATION.md`). Tested on a
  SYNTHETIC benchmark only. **No accuracy results exist.**
- **WP16 deployment.** API/worker and web images (non-root), nginx with CSP, compose `app`
  profile, CI jobs for datastores and the frontend. A local stack smoke test passed
  (`DEPLOYMENT.md`). No cloud deployment (OPEN-7). OpenTelemetry not wired.

### LEX-001 — Accuracy and security remediation (merged to `develop`, PR #1)
Audit findings F1, F2, F3, F4, F6, F7, F14 and F15 were each confirmed against the code and
remediated with regression and adversarial tests; per-finding detail, behavior changes and
remaining limitations are in `REMEDIATION.md`. The owner provisionally approved the first
pass subject to a second pass, which is also implemented. In short: bracket substitutions
and every interior omission are ALTERED, and partial quotations that leave out a flagged
qualification of their sentence are TRUNCATED (neither is verified); a fabricated quotation
gives INTEGRITY_FAILURE (not a verdict on the proposition); a positive status needs a
substantial verified quotation (a whole sentence or 8+ words) and every cited authority
confirmed under its whole, correct name (else NAME_MISMATCH / NAME_AMBIGUOUS); uploads must
declare a classification and are admitted before persistence; the shared corpus is
PUBLIC-only on every write and read path, including the graph neighbor view; the run's
creator is re-authorized before every retrieval, evidence load, model call and output
write; budgets are bounded by a deployment ceiling within hard ceilings; refusals and
actor-less events are audited under the tenant. A final independent review found and fixed
two P1 defects (a fabricated docket listed beside a real one; a model "contradicted" verdict
without verified evidence). Accuracy on real legal text is unmeasured. Remaining
limitations are assigned to future phases in `REMEDIATION.md`.

### LEX-002 — Retrieval intelligence (merged to `develop`, PR #2)
Enhances the existing WP05 retrieval pipeline in place. Each search first works out what
it may see: the snapshot's PUBLIC versions that the metadata filter admits. Every method
applies that before its top-k (dense search inside the vector index). The graph is read in
filtered pages, so withheld entries cannot use up the budget. Passages carry their source
offsets and text hash. Traces record coverage. Index reconciliation ignores and purges
legacy non-PUBLIC entries. New, all optional: jurisdiction filter, per-method fusion
weights, per-method scores, a cited-authority hop, surrounding-paragraph context, and
deduplication. The audit text of F5 was not supplied; LEX-002 addresses the retrieval
findings recorded from the LEX-001 review instead. Details and limitations: `REMEDIATION.md`.
Accuracy effects are unmeasured (synthetic fixtures and test-double embeddings only).
The full agentic research loop is LEX-006.

### LEX-003 – LEX-012 — roadmap (complete, 2026-12-14)
Defined by the owner on 2026-12-12 and documented in `PHASES.md` (scope, dependencies,
acceptance criteria, regression tests and business value of each phase). Each phase is a
feature branch from `develop`, merged by PR after an independent review and CI; `main` is not
updated. Limitations previously assigned to "the ontology phase" and "the evaluation phase"
are now LEX-003 and LEX-011 (`REMEDIATION.md`).

All twelve phases are merged into `develop` (PR #1, #2 and #4 – #13; the last merge is
`b91542d`, 2026-12-14). Final CI on `develop` (run 49185866771): quality jobs on Python 3.12
and 3.14 pass (718 tests each, with PostgreSQL, Neo4j and Qdrant; coverage 98.43% and
98.27%), the web job passes (10 unit tests, 44 MOCKED-API Playwright tests), secret scan
passes. `main` is still at `1b294ac`. The code is complete for the unblocked scope only: no
result has been measured on real legal text or with a real model. Remaining blockers: WP02
corpus (OPEN-2), model providers and budget (OPEN-6), hosting (OPEN-7), the attorney-labelled
WP14 benchmark, and WP17 acceptance, which needs all of them. Open limitations per phase are
listed in `REMEDIATION.md`.

### WP17 — End-to-end acceptance (blocked)
Needs: (1) an authorized real corpus (OPEN-2); (2) approved model providers and budget
(OPEN-6); (3) an attorney-labelled benchmark with a held-out split; (4) a hosting decision
(OPEN-7) for a deployed demo. Until then, end-to-end runs use mock models only.

## 5. Risk register

| Id | Risk | Mitigation / status |
|---|---|---|
| R-1 | Citation and segmentation rules were tuned on synthetic text, so real-corpus behaviour is unknown | Measure on the real corpus once OPEN-2 is lifted; WP14 benchmark |
| R-2 | Segmentation treats short unpunctuated lines as headings (captions included) | Acceptable for retrieval; revisit with real layouts |
| R-3 | An authority inside a record citation's description is not reported separately | Pinned by test; re-evaluate in WP08 |
| R-4 | `Id.` in a footnote is left unresolved instead of guessed | Deliberate (accuracy over recall); exposed as a warning |
| R-5 | The evidence registry is in-memory | Resolved: evidence resolves from PostgreSQL within a snapshot |
| R-6 | Login rate limiter is per process | Shared limiter needed for multi-replica deployments (DEPLOYMENT.md) |
| R-7 | A worker retries a failing claim after a fixed idle delay (no backoff) | Acceptable at current scale; revisit with load testing |
| R-8 | Re-indexing the graph for a new version of a document replaces only that version's deterministic edges | Edges from superseded versions stay until the version leaves all snapshots; reconcile reports extras |
| R-9 | E1–E8 definitions were reconstructed, not copied from the original brief | Resolved in LEX-011: reconciled with the owner's definitions (ADR-0014) |
| R-10 | Model prompts and verification behaviour are untested against real models | First task after OPEN-6: run the dev benchmark with real models |

## 6. Open decisions requiring owner approval

| Id | Decision | Default until decided |
|---|---|---|
| OPEN-1 | Initialize a git repository (`main` + `develop`) | **Resolved 2026-12-09**: owner-approved baseline commit `3f8bf90` ("Initial codebase") pushed to the private GitHub repository `vishnup22/lexgraph-ai` as both `develop` and `main`; `main` is the default branch and stays at the baseline until the owner approves synchronization. Work continues on `develop`. The first CI run failed at action setup (unresolvable `setup-uv@v10` tag; pnpm version not read from `services/web/package.json`); the follow-up commit "Fix CI configuration" (`1b294ac`) pins every action to a release commit SHA and fixes the pnpm setup. CI passed on `develop`; with owner approval `main` was fast-forwarded to `1b294ac` and CI passed on `main` |
| OPEN-2 | Lift the government-data directive for WP02 | Synthetic fixtures only |
| OPEN-3 | Orchestration framework | **Decided in code (ADR-0004)**: in-house persistent engine; owner may revisit |
| OPEN-4 | Graph store | Neo4j behind the `GraphStore` protocol (ADR-0003); replaceable |
| OPEN-5 | Vector store | Qdrant behind the `VectorIndex` protocol (ADR-0003); confirm by E2 vs. E3 ablation on real data |
| OPEN-6 | Hosted model providers permitted at runtime and the budget for them | None configured |
| OPEN-7 | Hosting provider and monthly budget | No deployment |

## 7. WP00 findings recorded before the data pause (2026-12-08)

These were inspected before the directive and are kept so that work isn't repeated. No
further government sources were accessed afterwards.

- **VERIFIED** `KMisener90/GAO-Bid-Protest-Dataset` (GitHub): data files are Git LFS pointers
  (JSON ≈ 177.5 MB, CSV ≈ 103.6 MB); README states about 5,700 decisions, 2017-12-17 to
  2025-12-22; the licence file declares CC-BY with "no claim to original government works".
- **VERIFIED** `acqagent/GAO-Bid-Protest-Nexus` (GitHub): code Apache-2.0, data CC BY 4.0; its
  ground/outcome coding is model-assigned (README: 27,232 of 33,136 grounds machine-assigned).
  `data/mapped-decisions.json` holds 5,986 records, and some ids are malformed (e.g. `B-29`).
  **Not suitable as labels.**
- **VERIFIED** `Kmisener/GAO-Bid-Protest` (Hugging Face): a single `gao_corpus.jsonl`
  (406,005,123 bytes; README: 33,193 records, newest decision 2026-10-29). There is **no licence
  declared** on the dataset card (OPEN; the underlying decisions are U.S. government works).
  Record fields include url, b_numbers, decision_date, agency, outcome, digest, text,
  text_noise_pct, protective_order and redacted. Sampled text keeps `[n]` footnotes as
  trailing blocks and uses U+2010 hyphens in B-numbers (hence the match-form
  normalization). A sample of 144 records contained about 1,480 `CPD ¶` citations.
- **VERIFIED** gao.gov returned HTTP 403 to non-browser requests. GovInfo and eCFR APIs were
  reachable (GovInfo `DEMO_KEY` limit header: 10). CourtListener search requires an API token.
- **OPEN** One sampled record (B-417297.2) has a decision date that looks inconsistent with
  its B-number range; it was not verified against the official source.

## 8. Session history

| Date | Session | Outcome |
|---|---|---|
| 2026-12-08 | WP00 start | Environment inspected (Python 3.14.2, Node 24.13, uv 0.11.28, pnpm 11.5, Docker 29.5, git 2.48; empty folder, not a git repo). Partial dataset inspection (§6). |
| 2026-12-08 | Directive | Government data paused; the owner asked to focus on code. Engineering standards adopted (`AGENTS.md`). WP01 and WP03a started. |
| 2026-12-08 | WP01 + WP03a | Implemented and reviewed. 183 tests pass, 100% line and branch coverage, all gates clean, also verified on Python 3.12. Review found and fixed 3 defects (silent registry overwrite, uncaught oversized input, unbounded paragraph ordinal); 2 more were caught by tests (trailing-newline id acceptance, B-number boundaries). ADR-0001 and ADR-0002 written. |
| 2026-12-08 | WP02 tooling, WP03b–WP16 (code level) | Git initialized locally (no commits, no remote). Implemented persistence, acquisition tooling (not executed), ontology, retrieval, gateway, workflows, verification, agents, security, API and CLI, web UI, evaluation harness, containers and CI definitions. Final run: 352 Python tests pass with integration required (PostgreSQL, Neo4j, Qdrant live), total coverage 97.83%; ruff, mypy strict, vulture and pip-audit clean. Web: 10 unit and 4 MOCKED-API Playwright tests pass; tsc, ESLint, Prettier and `pnpm audit` clean. A local compose smoke test passed (login, search, matter, graph indexing, ontology endpoint through the nginx proxy). Review and smoke testing found and fixed 5 defects, each with a regression test: (1) login failure accounting was rolled back; (2) the CLI printed tracebacks for operator errors; (3) the Neo4j test fixture wiped the whole shared database; (4) the container leaked resources when construction failed; (5) the gateway accepted route files missing a prompt's role. No accuracy results exist. Blocked: WP02 execution (OPEN-2), WP14 benchmark, WP16 cloud (OPEN-7), WP17. |
| 2026-12-09 | Baseline + CI | Owner-approved baseline: commit `3f8bf90` pushed to the private GitHub repository as `develop` and `main`. First CI run failed at action setup; `1b294ac` "Fix CI configuration" pinned every action to a release SHA and fixed pnpm setup. CI green on `develop`, then `main` fast-forwarded to `1b294ac` (CI green: 352 tests on Python 3.12 and 3.14, web, gitleaks). |
| 2026-12-09 | LEX-001 (uncommitted, pending review) | Audit findings F1–F4, F6, F7, F14, F15 confirmed against the code and remediated (`REMEDIATION.md`). Final local run with integration required: 393 Python tests pass (352 before), 0 skipped, total coverage 97.91%; ruff, mypy strict, vulture, pip-audit clean. Web: tsc, ESLint, Prettier clean; 10 unit and 5 MOCKED-API Playwright tests pass. Two existing tests encoded the defects and were corrected with inline justification (substitution "[the protester's]" accepted as EDITED; a fixture record titled "Beta" for a citation naming "Placeholder Analytics Corp."); one fixture title was corrected; a shared login rate limiter was isolated per test. Found during the work: invalid workflow payloads returned 500 (now 422). |
| 2026-12-09 | LEX-001 second pass (uncommitted, pending review) | Seven owner concerns addressed (`REMEDIATION.md`): graph neighbor view checks every corpus reference at read time; whole-name case identity with NAME_AMBIGUOUS; all interior omissions ALTERED and qualification-dropping fragments TRUNCATED, with context from the whole paragraph; substantial-quotation rule for positive statuses; INTEGRITY_FAILURE separated from verdicts; re-authorization before every retrieval, evidence load, model call and output write; deployment budget ceiling within the hard ceilings. Final local run with integration required: 428 Python tests pass, 0 skipped, total coverage 97.98%; ruff, mypy strict, vulture, pip-audit, pre-commit (incl. gitleaks) clean. Web: tsc, ESLint, Prettier clean; 10 unit and 5 MOCKED-API Playwright tests pass; pnpm audit clean. Existing tests changed with inline justification: quotation tests that relied on omissions or fragments now expect ALTERED/TRUNCATED or quote whole sentences; the integration mock model quotes whole sentences; a fabricated assertion expects `integrity_failure`; one entity-designator case is NAME_AMBIGUOUS; synthetic dev gold label q-3 changed to not verified. Also fixed: a leading ellipsis was treated as an interior omission; the unused `WorkflowEngine` `lease` parameter was removed. |
| 2026-12-09 | LEX-001 final review | Independent read-only reviewer over the full branch diff (428 tests passing at review). Fixed the two P1 findings and three P2 findings (interpretive graph nodes fail closed; Decision labels shown by key; attribution/rejection words flagged). 434 Python tests pass, total coverage 98.02%; ruff, mypy, vulture clean. Remaining limitations assigned to LEX-002, LEX-006, LEX-012, the ontology phase and the evaluation phase in `REMEDIATION.md`. Owner-approved: commit, push, PR into `develop`, merge after CI. |
| 2026-12-09 | LEX-001 merged; LEX-002 implemented (uncommitted) | LEX-001 committed as `6aff410` and merged to `develop` through PR #1. CI passed on the PR and on `develop`; `main` is unchanged (`1b294ac`). `feature/lex-002-retrieval-intelligence` was created from `develop`. LEX-002 retrieval changes are listed in `REMEDIATION.md`. Stopped at the review boundary: nothing committed or pushed. |
| 2026-12-12 | LEX-002 focused review | Recovered state: LEX-001 merged (PR #1, CI green on `develop`); LEX-002 uncommitted on `feature/lex-002-retrieval-intelligence`; no `PHASES.md` exists and no phase after LEX-002 is defined in the repository. Read-only review of the full LEX-002 diff found three P2 coverage-reporting defects (brief coverage double-counted returned passages; brief merge dropped a later search's graph-scan limit and counters; a limited graph scan was not disclosed in the coverage note), one P3 (CLI hid irreversible index purges) and a stale limitation note; all fixed with regression tests (`REMEDIATION.md`). Validation with integration required (PostgreSQL, Neo4j, Qdrant live): 456 Python tests pass, 0 skipped, total coverage 98.16%; ruff, mypy strict, vulture, pip-audit clean. Web: tsc, ESLint, Prettier clean, 10 unit tests pass (Playwright not re-run: the only web change is a type addition). Nothing committed or pushed. |
| 2026-12-12 | LEX-002 integrated; roadmap | Pre-commit pytest hook run alone: 456 passed, 98.16%. Its earlier failures were reproduced as concurrent suites sharing the local Neo4j (`REMEDIATION.md`). Committed `41a528c` "Enhance semantic retrieval and evidence discovery" (all hooks passed), PR #2, CI green on Python 3.12 and 3.14, web and gitleaks; merged as `9d061db`; `main` unchanged. `PHASES.md` written (LEX-003 – LEX-012) and reconciled with this plan and `REMEDIATION.md`. |
| 2026-12-12 | LEX-003 semantic ontology | Interpretive ontology in PostgreSQL per tenant (ADR-0007, migration 0005): new types Claim/Proposition/Outcome/Remedy and relations RAISES_CLAIM/RESOLVES/STATES_PROPOSITION/HAS_OUTCOME/ORDERS_REMEDY; party versus tribunal enforced; deterministic entity resolution; `ontology_extraction` workflow (MOCK-TESTED: verbatim-quote and schema checks, provisional storage, PARTIAL disclosure); hash-bound attorney review with audit (`/api/ontology`); snapshot, PUBLIC and `as_of` scoping; optional approved-only `ontology` retrieval hop; cited-Decision title overwrite fixed. Independent review: six findings, all fixed with regression tests (`REMEDIATION.md`). 479 tests pass with integration required, coverage 98.14%; ruff, mypy strict, vulture, pip-audit clean. Extraction quality NOT YET MEASURED. |
| 2026-12-12 | LEX-004 context engineering | LEX-003 merged (PR #4, `8f06a19`; develop CI green). New `context/` layer (ADR-0008, migration 0006): matter context items with attorney approval bound to content hashes, versioned history, dependency cascades, conflict detection (disagreement, corrections, out-of-snapshot evidence), deterministic role-based whole-item assembly with omission reports; conversations linked to runs; the research planner (prompt v2) uses the matter context and conversation history; context changes invalidate approvals, including gates not yet created. API `/api/matters/{id}/context`, `/context/preview`, conversations and messages. Independent review: eleven findings, all fixed with regression tests. 500 tests pass with integration required, coverage 98.03%; ruff, mypy strict, vulture, pip-audit clean. |
| 2026-12-12 | LEX-005 MCP gateway | LEX-004 merged (PR #5, `6f10586`). In-house MCP endpoint `POST /mcp` (JSON-RPC 2.0; ADR-0009) with matter- and tool-scoped expiring tokens (migration 0007; hashed, re-checked per request, rate-limited per client, audited); five read-only deterministic tools through `ToolRegistry` (search, evidence, quotation and citation verification, matter context), PUBLIC and snapshot scoped. Validated retrieval policy file (`LEXGRAPH_RETRIEVAL_CONFIG`). Independent review: seven important findings and three nits, all fixed with regression tests. 511 tests pass with integration required, coverage 97.94%; ruff, mypy strict, vulture, pip-audit clean. Real providers BLOCKED (OPEN-6). |
| 2026-12-12 | LEX-006 agentic orchestration | LEX-005 merged (PR #6, `ec35154`). Research v2 (ADR-0010): plan → per-issue research (parallel, bounded) → contrary authority → two bounded follow-up passes → consolidation → synthesis → independent verification → challenge → deterministic quality review → gated report; v1 runs still resume. Bounds, sufficiency and coverage are deterministic; model calls are guarded (cancellation reaches in-flight calls); the budget reserves calls atomically. Web report shows issues, flags and contrary candidates. Independent review: six important findings, all fixed with regression tests. Sufficiency thresholds NOT YET MEASURED. |
| 2026-12-12 | LEX-007 assertion verification | LEX-006 merged (PR #7, `d3df3b6`). Deterministic text check (`POST /api/verification/check-text`; no model): citations and quotations, with fixed attribution rules and honest statuses (unverifiable and source-unavailable are never reported as not found). Single-assertion verification workflow with a rule-built explanation. Research v3 rechecks supported assertions against possible contrary authority (flag only; budget-bounded). SYNTHETIC adversarial brief with documented statuses. Fixed a citation-name bug when a quotation precedes the citation. Independent review: nine findings fixed with regression tests. Accuracy on real briefs NOT YET MEASURED. |
| 2026-12-12 | LEX-008 human validation | LEX-007 merged (PR #8, `82cb4b7`). Attorney reviews (approve, reject, request revision, request research, comment) on the report, a single assertion, an evidence passage, an ontology relationship or a context item. Every review names the SHA-256 the reviewer saw and, for run targets, the step row; validity is derived when read (revised run, changed matter context or invalidated gate). Report decisions remain the gate decisions. Revision rewinds to synthesis and shows the request to the next draft (prompt `synthesizer` v2); research requests start a linked follow-up run atomically. Only attorneys decide; members comment; every action is audited. ADR-0011. MOCK-TESTED and INTEGRATION-TESTED on synthetic fixtures. |
| 2026-12-12 | LEX-009 document intelligence | LEX-008 merged (PR #9, `b982931`). `document_summary` workflow: one-sentence and short summaries of every substantive paragraph (batches of 12) and a cited document summary (executive summary, key facts, issues, arguments, holdings, outcome), stored as run outputs with the source paragraph hash, prompt versions, model and the label `AI-generated, unreviewed`; attorney gate. Out-of-scope ids, uncited items and quotations not found verbatim are rejected; partial results list every reason. Deterministic comparison (`GET /api/compare`: hash alignment, similarity pairing, word diff, moves). Reader endpoint for a matter's latest summary. ADR-0012. MOCK-TESTED and INTEGRATION-TESTED on synthetic fixtures; summary quality NOT YET MEASURED. |
| 2026-12-12 | LEX-010 attorney workspace | LEX-009 merged (PR #10, `00355f2`). Home, Chat, Matters, Library and Reviews. Deterministic chat routing (`POST /api/chat/route`): one clear workflow is proposed, a question that names a workflow or an unclear message asks the attorney to choose, direct requests to draft, file or send are refused with research still offered; nothing runs until the attorney confirms. Chat shows runs' real status, never generated answers; a message links only a run its author started in the matter, once (migration 0009). Review inbox (`GET /api/inbox`) with truncation. Reader shows each summary beside the original paragraph, only when hashes match and the report is not rejected. Comparison view; light and dark modes. ADR-0013. MOCK-TESTED (web e2e against a mocked API) and INTEGRATION-TESTED (API, routing). |
| 2026-12-12 | LEX-011 evaluation | LEX-010 merged (PR #11, `b796d9d`). E1-E8 reconciled with the owner's definitions: E1-E5 retrieval (keyword, dense, hybrid, reranking, graph-assisted; X1-X3 keep citation lookup, multi-query and filters measurable), E6-E8 research (drafted findings, + independent verification, + contrary recheck and context) from one real workflow run per case, scored against graded relevance and known-false traps. Experiment manifests (benchmark hash, snapshot, code version, configurations, models; MOCK named) embedded in every report. SYNTHETIC adversarial fixture: 0/5 unfaithful quotations accepted; both original genuine partial quotations conservatively routed to review. ADR-0014. Independent review: twelve findings, all fixed with regression tests or corrected documentation (`REMEDIATION.md`); the most serious was that the harness could execute other matters' queued runs. 661 tests pass with integration required, 0 skipped, coverage 98%; ruff, mypy strict and vulture clean. Pipeline checks only; real accuracy NOT YET MEASURED. |
| 2026-12-13 | LEX-012 security, reliability, deployment preparation | LEX-011 merged (PR #12, `82a2248`). Upload quarantine, 2 MiB request limit, refusals itemized up to a limit and then counted (migration 0010), audit page, production startup checks, threat model, configuration contract, ADR-0015. Found and fixed in existing code: privileged text in logs, runs repeated without end on text that cannot be stored, model calls forgotten by failed attempts, contrast below WCAG AA. Independent review: 11 findings, all confirmed, 10 fixed and 1 documented, plus three defects found while checking them; the most serious let a quotation that drops its condition verify when a case name stood between them (`REMEDIATION.md`). 718 tests pass with integration required (0 skipped), 98.27% coverage. Web: 10 unit and 44 MOCKED-API e2e tests. Full-stack smoke test on a throwaway stack passed: all five workflows and their cancellation in the worker container, isolation, invalid input, one LIVE browser journey, logs of every container; MOCK model, SYNTHETIC documents. Its first runs found two more defects (document text in PostgreSQL's log; a worker always reported unhealthy), both fixed. Line endings normalized to LF in a separate commit. No accuracy results exist. Still blocked: WP02 (OPEN-2), model providers (OPEN-6), hosting (OPEN-7), WP14 benchmark, WP17. |
| 2026-12-14 | Roadmap complete; validation begins | LEX-012 merged through PR #13 (`b91542d`, 2026-12-14). CI on `develop` green: 718 tests on Python 3.12 (98.43%) and 3.14 (98.27%) with live datastores, web (10 unit, 44 MOCKED-API e2e), secrets. LEX-001 – LEX-012 are all merged; `main` unchanged at `1b294ac`. The owner stopped feature development and asked for an independent full-system audit (`FULL_SYSTEM_AUDIT.md`) and a real-data integration plan (`REAL_DATA_INTEGRATION_PLAN.md`); application code is not changed by the audit. Blockers unchanged: OPEN-2, OPEN-6, OPEN-7, WP14 benchmark, WP17. |
