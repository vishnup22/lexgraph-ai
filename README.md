# LexGraph AI

An accuracy-first, evidence-grounded legal research platform for U.S. federal procurement
law, built so that every material assertion can be traced to original source text and every
consequential output passes an attorney approval gate.

**Status.** The application code is implemented and tested on **synthetic** data only:
- deterministic core (versioning, provenance, citations, evidence, verification);
- PostgreSQL persistence, Neo4j graph and Qdrant vector integrations;
- model gateway and the multi-agent research and brief-verification workflows with
  attorney approval gates;
- security, the API and admin CLI, the web UI, the evaluation harness, and containers.

There is **no legal corpus** (government data acquisition is paused), **no approved model
provider**, **no accuracy measurement**, and **no cloud deployment**. Model behaviour has
been exercised only with mock backends. See `PLAN.md` for status and blockers.

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer.

```bash
uv sync                      # create .venv with the workspace and dev tools
uv run pytest --cov          # tests, coverage floor (95%), architecture layering
uv run ruff check . && uv run mypy
uv run uvicorn --factory lexgraph_api.app:create_app --host 127.0.0.1 --port 8000
curl http://127.0.0.1:8000/healthz
```

Configuration variables are listed in `.env.example`. Integration tests need the local
datastores: `docker compose up -d postgres neo4j qdrant`. The full local stack (API, worker,
web UI on http://127.0.0.1:8080) is described in `DEPLOYMENT.md`.

Web UI development (`services/web`): `pnpm install && pnpm dev` (proxies `/api` to port 8000).

## Repository map

| Path | Contents |
|---|---|
| `packages/lexgraph` | Deterministic core library (layering in `AGENTS.md` §11) |
| `services/api` | FastAPI service and `lexgraph-admin` operator CLI |
| `services/web` | React + TypeScript research workspace, legal reader, approvals, ontology explorer |
| `docs/adr` | Architecture decision records |
| `docs/threat-model.md` | Assets, threats, controls and residual risks |
| `ONTOLOGY.md` / `EVALUATION.md` / `DEPLOYMENT.md` | Ontology, evaluation and operations |
| `datasets/fixtures/synthetic` | Fictional test documents; never legal authority |
| `AGENTS.md` / `CLAUDE.md` | Engineering rules and quality gates |
| `PLAN.md` | Roadmap, acceptance criteria, open decisions, session history |

## Important limitations

- Citation extraction recognizes the *form* of a citation. It does not establish that the
  authority exists or supports any proposition.
- Results on synthetic fixtures are development checks, not accuracy benchmarks.
- Nothing produced by this software is legal advice.
