# syntax=docker/dockerfile:1
# API and worker image. Build from the repository root:
#   docker build -f services/api/Dockerfile -t lexgraph-api .
FROM python:3.14-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY packages/lexgraph packages/lexgraph
COPY services/api services/api
# Locked, production-only install of the API and the core library (no dev tools).
RUN uv sync --frozen --no-dev --no-editable --package lexgraph-api

FROM python:3.14-slim
RUN useradd --system --uid 10001 --no-create-home lexgraph
COPY --from=build /app/.venv /app/.venv
# Trust X-Forwarded-For only from the reverse proxy; set FORWARDED_ALLOW_IPS to its address.
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 LEXGRAPH_ENV=production FORWARDED_ALLOW_IPS=127.0.0.1
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
# The worker runs as a separate container: `lexgraph-admin worker`.
CMD ["uvicorn", "--factory", "lexgraph_api.app:create_app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
