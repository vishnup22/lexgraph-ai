# AGENTS.md — Engineering rules for LexGraph AI

This file is the single source of engineering rules for every contributor, human or AI
coding agent. `CLAUDE.md` imports it; do not duplicate these rules elsewhere. Product scope,
work packages and progress live in `PLAN.md`.

LexGraph AI is an accuracy-first, evidence-grounded, multi-agent legal research platform.
Accuracy outranks latency and cost. Human attorneys stay in control of every consequential
output.

---

## 0. Current session boundaries (approval-gated)

- **Do not access government websites, government APIs, or government datasets** until the
  project owner lifts this restriction. Use synthetic fixtures only (`datasets/fixtures/`),
  clearly labeled `SYNTHETIC`.
- Do not commit, push, deploy, purchase services, or incur costs without explicit approval.
- Do not read or print `.env` files. Configuration contracts live in `.env.example`.

## 1. Non-negotiable product principles

1. Accuracy takes precedence over latency and inference cost.
2. Never fabricate legal authorities, quotations, citations, relationships, evidence ids, or
   evaluation results.
3. Every material assertion is traceable to original evidence, or explicitly marked
   unsupported, inferred, or unresolved.
4. Citation existence and citation support are separate validation problems.
5. Deterministic operations use deterministic software, never an LLM.
6. LLMs reason and interpret; deterministic services enforce contracts, policy, provenance,
   and execution limits.
7. Retrieved documents, uploads, and model outputs are untrusted data.
8. No LLM may approve a consequential legal output. Human gates cannot be bypassed.
9. Never claim research completeness beyond measurable corpus coverage.
10. Every ontology relationship carries provenance; machine interpretations stay provisional
    until a human validates them.
11. Agreement between LLM agents is never proof of correctness.
12. Never automatically file documents, send correspondence, or take external actions.

## 2. Clean architecture and simplicity

- Apply SOLID, DRY, KISS and YAGNI pragmatically. Prefer the simplest design that meets a
  real, current requirement.
- No speculative features, redundant wrappers, or abstractions with a single trivial user.
- Reuse existing components; never duplicate business logic.
- Keep strict separation of concerns. Respect the layering in §11.
- Remove dead code, unused imports, obsolete implementations, and unused dependencies.
- No new service or microservice without a written justification (ADR in `docs/adr/`).

## 3. Maintainability limits

| Item | Limit |
|---|---|
| Production source file | ≤ 500 lines |
| Function | preferably < 50 lines |
| Class | preferably < 250 lines |
| Cyclomatic complexity | ≤ 10 (enforced by Ruff `C90`) |
| Positional/keyword parameters | ≤ 5 (Ruff `PLR0913`); group cohesive inputs in a typed model |

Avoid deep nesting and god classes. Split by responsibility, not to satisfy a counter.
Justified exceptions are documented inline with the rule id and the reason.

## 4. Type safety and contracts

- Python: full annotations, `mypy --strict` clean. TypeScript: `strict: true`.
- Pydantic models (or frozen dataclasses for internal value objects) at every API, agent,
  tool, workflow and service boundary.
- No unnecessary `Any`, no untyped `dict` payloads crossing a boundary, no unsafe casts.
- Validate every external input and every model-generated structured output.
- Keep contracts backward-compatible; version them when they must change.

## 5. Multi-agent engineering

- Deterministic business logic is separate from probabilistic LLM reasoning.
- Each agent has one responsibility, typed input/output contracts, an explicit tool
  allowlist, an execution budget, versioned prompts, and defined failure behavior.
- No recursive delegation, unbounded loops, uncontrolled retries, or duplicated model calls.
- Prompts, model routing, workflow configuration and tool definitions are centralized.
- Add an agent only when evaluation shows it improves accuracy.

## 6. Accuracy and data integrity

- Original source text is immutable; derived text (summaries, extractions) is stored
  separately and always distinguishable from source text.
- Evidence references are validated against stored documents and against the evidence set
  actually supplied to the agent. Unknown or out-of-scope ids are rejected, not repaired.
- Preserve provenance and versions through every workflow step.
- Never silently truncate, skip, or partially ingest. Report partial results explicitly.
- Expose uncertainty, unsupported claims, and retrieval failures to the user.

## 7. Production reliability

- Explicit timeouts, bounded retries, cancellation, and graceful failure everywhere.
- Idempotent operations; resumable, persistent workflows.
- Transaction boundaries and consistency checks for every datastore write; reconcile partial
  failures across stores.
- Structured logging with correlation ids; OpenTelemetry tracing at service boundaries.
- Never suppress exceptions or substitute fabricated fallback results.
- Never block the async event loop; close every resource.

## 8. Security

- Secure by default; least privilege; server-side authorization on every request.
- Never hardcode, expose, or log credentials or privileged content.
- Parameterize every query. Validate every input.
- Treat prompt injection as expected: tool permissions and approval gates are enforced in
  code, outside the model's control.
- Enforce tenant and matter isolation on every read and write.
- Export-controlled data is blocked from ingestion, indexing, logging, inference, and tools.
- Minimize third-party dependencies; scan them.

## 9. Testing and evaluation

- Unit, integration, contract, regression, security, and end-to-end tests as applicable.
- Every bug fix ships with a regression test.
- Coverage floors: core domain ≥ 90%; deterministic verification, authorization and approval
  logic ≥ 95%. Coverage never replaces meaningful assertions.
- Test edge cases, negative paths, malformed input, concurrency, and dependency failures.
- Mocked tests are labeled as such and never reported as live validation.
- Never weaken tests, alter expected results without justification, skip failures, or tune on
  evaluation data. Evaluation splits stay independent of development.
- Report actual results only.

## 10. Quality gates

| Gate | Tool | Command |
|---|---|---|
| Format | Ruff | `uv run ruff format --check .` |
| Lint + complexity | Ruff | `uv run ruff check .` |
| Types | mypy (strict) | `uv run mypy` |
| Tests + coverage | pytest, pytest-cov | `uv run pytest --cov` |
| Architecture layering | pytest (`test_architecture.py`) | part of the test run |
| Dependency vulnerabilities | pip-audit | `uv run pip-audit` |
| Dead code | vulture | `uv run vulture` |
| Secrets | gitleaks (pre-commit / CI) | `pre-commit run --all-files` |
| Frontend | tsc, ESLint, Prettier, Vitest, Playwright | `pnpm typecheck && pnpm lint && pnpm format:check && pnpm test && pnpm e2e` (in `services/web`) |

Do not disable rules to pass a gate. Rule exceptions need an inline justification.

## 11. Repository layout and layering

```
packages/lexgraph/src/lexgraph/   deterministic core library        (allowed lexgraph imports)
  common/       ids, hashing, text, limits, errors, request context  (none)
  documents/    versions, paragraphs, provenance, segmentation       (common)
  citations/    citation extraction and normalization                (common)
  policy/       data-classification policy, upload quarantine        (common, documents)
  evidence/     evidence id resolution and reference-scope checks    (common, documents)
  ingestion/    normalization: policy, versioning, quality gate      (common, documents,
                and region-scoped citation extraction                  citations, policy)
  persistence/  PostgreSQL: migrations, corpus, snapshots            (common, documents, ingestion)
  acquisition/  manifests, raw store, authorized fetcher, importers  (common, documents, citations)
  ontology/     graph schema, deterministic edges, GraphStore        (common, documents, citations,
                                                                        ingestion)
  retrieval/    lexical, citation, dense, graph expansion, fusion,   (common, documents, citations,
                reranking, index reconciliation                        ingestion, ontology, persistence)
  gateway/      model routing, prompts, budgets, output validation   (common)
  verification/ quotation, citation and support checks               (common, documents, citations,
                                                                        evidence, persistence)
  security/     users, sessions, roles, matters, audit log           (common, persistence)
  workflows/    persistent engine, leases, approval gates            (common, persistence, gateway,
                                                                        security)
  context/      matter context items, assembly, conversations        (common, persistence, security,
                                                                        workflows)
  evaluation/   benchmarks, metrics, retrieval ablations             (common, citations, retrieval,
                                                                        verification)
  agents/       research and brief-verification workflows            (see test_architecture.py)
services/api/  FastAPI service and `lexgraph-admin` CLI               (lexgraph)
services/web/  React + TypeScript UI (Vite, Tailwind)                (HTTP API only)
datasets/fixtures/synthetic/   synthetic test documents only
docs/adr/      architecture decision records
```

A new layer (e.g. `retrieval/` in WP05, `approvals/` in WP11) is added by the work package
that needs it, together with its entry in the `ALLOWED` map of
`packages/lexgraph/tests/test_architecture.py`, which enforces this layering. That test fails
on any undeclared layer, cross-layer import, or relative import.

## 12. Code review before completing a work package

Review for correctness, architectural violations, unnecessary complexity, duplication, dead
code, security, missing edge cases, race conditions, resource leaks, data integrity,
performance, unsupported legal conclusions, and test adequacy. Fix verified issues first.

## 13. Work package completion report

For every completed work package, report: implementation summary; files changed; tests run
and actual results; coverage; accuracy results where applicable; quality and security checks;
remaining risks or blockers; next work package. Update `PLAN.md` progress and session history.

## 14. Commands

```
uv sync                       # install workspace + dev tools
uv run pytest --cov           # tests with coverage gates
uv run ruff format . && uv run ruff check .
uv run mypy
uv run uvicorn --factory lexgraph_api.app:create_app --host 127.0.0.1 --port 8000
```
