# ADR-0006: Runtime dependency set and licences

- Status: accepted
- Date: 2026-12-08

| Dependency | Use | Licence | Notes |
|---|---|---|---|
| pydantic | contracts | MIT | |
| psycopg[binary], psycopg-pool | PostgreSQL | LGPL-3.0 | dynamic linking; unmodified |
| neo4j | graph driver | Apache-2.0 | used only in `ontology/store.py` |
| httpx2 | HTTP client | BSD-3-Clause | the httpx fork Starlette's TestClient recommends; Qdrant, models, acquisition |
| fastapi, uvicorn | API | MIT / BSD-3-Clause | |

The stdlib covers password hashing (`hashlib.scrypt`), TOML (`tomllib`) and robots.txt
(`urllib.robotparser`). The following were rejected to keep the surface small:
`qdrant-client`, `litellm`, `langchain`, `passlib`, `requests`.

`uv run pip-audit` runs in CI. New runtime dependencies need an entry here.
