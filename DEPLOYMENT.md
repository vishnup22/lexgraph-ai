# Deployment and operations (WP16)

**Status.** Container images and a local Compose stack are built and smoke-tested. No
cloud deployment exists: the hosting provider and budget are not decided (OPEN-7), and
model providers are not decided (OPEN-6).

## Components

| Component | Image | Notes |
|---|---|---|
| API | `services/api/Dockerfile` | uvicorn, non-root (uid 10001), `/healthz` health check |
| Worker | same image, `lexgraph-admin worker` | executes workflow runs; scale horizontally (leases). Disable the image's HTTP health check for it: it has no port |
| Web | `services/web/Dockerfile` | static UI on unprivileged nginx; proxies `/api` (one origin) |
| PostgreSQL 18 | official | system of record (corpus, workflows, approvals, audit) |
| Neo4j 5 | official | optional; derived citation graph |
| Qdrant 1.20 | official | optional; derived vector index |

Local stack: `docker compose --profile app up --build`. The UI is then at
http://127.0.0.1:8080. It uses development credentials and is not for any real data.

## First-run procedure

All commands print JSON and exit non-zero on partial results. Exit code 2 means an
operator error.

```
lexgraph-admin migrate
lexgraph-admin create-tenant <tenant> "<name>"
LEXGRAPH_BOOTSTRAP_PASSWORD=... lexgraph-admin create-user --tenant <tenant> --email <e> --name <n> --role admin
lexgraph-admin ingest-jsonl <file> --source-system <s> --license <l>
lexgraph-admin snapshot create <label> && lexgraph-admin snapshot activate <id>
lexgraph-admin index graph        # if Neo4j is configured
lexgraph-admin index vectors      # if embeddings + Qdrant are configured
lexgraph-admin evaluate <benchmark.jsonl> --code-version <image tag or commit>
```

`acquire <manifest> --raw-dir <dir> --authorized` downloads a manifest. Run it only after
acquisition from the named sources is approved (OPEN-2). Without `--authorized` it refuses
and fetches nothing.

## Smoke test

`uv run python services/api/tests/smoke_local.py` builds the images, starts a throwaway
Compose project (`compose.smoke.yaml`: own volumes and
ports, the UI on `127.0.0.1:18080`), loads the SYNTHETIC fixtures and drives the API and the UI through the web
proxy. A scripted MOCK model on the host answers the worker, so every workflow runs, but the
result says nothing about accuracy. It needs Docker Desktop, the web dependencies
(`pnpm install`, `pnpm exec playwright install chromium`) and about 2 GB of free memory. It
removes the project afterwards.

## Configuration contract

Every variable is described in `.env.example` and validated at startup; an invalid value
stops the service. What differs between environments:

| Variable | Local | Production |
|---|---|---|
| `LEXGRAPH_ENV` | `development` | `production` (the image's default): disables `/docs` and enables the checks below |
| `LEXGRAPH_SECURE_COOKIES` | `false` over plain HTTP | `true`; anything else is refused |
| `LEXGRAPH_DATABASE_URL`, `LEXGRAPH_NEO4J_PASSWORD`, `LEXGRAPH_QDRANT_API_KEY` | Compose development credential | from the secret store; the development credential is refused |
| `LEXGRAPH_RUN_WORKER` | `true` is convenient | `false`; run `lexgraph-admin worker` separately |
| `LEXGRAPH_MODEL_ROUTES` | unset, or a local model | approved providers only (OPEN-6) |
| `LEXGRAPH_MAX_CLASSIFICATION` | `0` | as decided with the model provider's terms |
| `FORWARDED_ALLOW_IPS` | `*` inside Compose | the proxy's address only |

Run PostgreSQL with `log_error_verbosity=terse` (as `compose.yaml` does) and without statement
parameter logging: its error details quote the text of a refused write.

The proxy's error log is off for `/api/`, because nginx would write search text to it: use the
access log's status codes and the API's own log.

Request bodies are limited to 2 MiB by both the proxy (`client_max_body_size`) and the API.
Threats, controls and residual risks are in `docs/threat-model.md`.

## Production requirements (not yet met; needs approval)

1. **Secrets.** Provide a managed secret store for `LEXGRAPH_DATABASE_URL`, datastore
   passwords and provider keys. Never use the compose development credentials.
2. **TLS.** Terminate TLS in front of the web proxy and keep `LEXGRAPH_SECURE_COOKIES=true`.
   Set `FORWARDED_ALLOW_IPS` to the proxy's address only.
3. **Rate limiting.** The login rate limiter is in-process. With more than one API replica,
   add a shared limiter (e.g. at the proxy or load balancer). The same holds for `/mcp`.
4. **Backups.** Back up PostgreSQL with point-in-time recovery. Neo4j and Qdrant are
   derived: rebuild them with `index graph` and `index vectors`; `reconcile` reports drift.
5. **Network.** Expose only the web proxy. The API, worker and datastores stay on a
   private network.
6. **Observability.** Logs are structured JSON with correlation ids, and the audit log
   records the correlation id of each request. OpenTelemetry tracing is not yet wired. Add
   the OTel SDK and an exporter when a collector is chosen with the hosting decision
   (dependency and cost decision).
7. **Infrastructure as code.** Not written; it depends on the provider (OPEN-7).
8. **Model providers.** `LEXGRAPH_MODEL_ROUTES` must name approved providers (OPEN-6). The
   evidence verifier must use a different model from the assertion extractor; the
   configuration loader enforces this.
