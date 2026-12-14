"""Full-stack local smoke test (LEX-012): builds the images, starts a throwaway Compose
project, loads the SYNTHETIC fixtures and drives the API and the UI through the web proxy, as
an attorney's browser reaches them. Run it from the repository root, with Docker running, the
web dependencies installed and no other heavy job:
``uv run python services/api/tests/smoke_local.py``.

The model is a MOCK (``smoke_model.py``): the workflows run through the real worker, but this
is never an accuracy result. The project and its volumes are removed at the end.
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx2 as httpx
import smoke_checks as checks
from smoke_checks import BASE, CSRF, PRIVILEGED
from smoke_model import MockModel

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "datasets" / "fixtures" / "synthetic"
COMPOSE = ["docker", "compose", "-p", "lexgraph-smoke"]
COMPOSE += ["-f", "compose.yaml", "-f", "compose.smoke.yaml", "--profile", "app"]
# The proxy's port is in ``BASE``; the datastores get any free port, which nothing here uses.
PORTS = {"LEXGRAPH_WEB_PORT": BASE.rsplit(":", 1)[1]}
PORTS |= dict.fromkeys(("LEXGRAPH_POSTGRES_PORT", "LEXGRAPH_BOLT_PORT"), "0")
PORTS |= {"LEXGRAPH_NEO4J_HTTP_PORT": "0"}
PASSWORD_ENV = "LEXGRAPH_BOOTSTRAP_PASSWORD"  # noqa: S105 - a variable name, not a secret
# The browser check's password travels in this variable, which only that process receives.
UI_PASSWORD_ENV = "LEXGRAPH_LIVE_PASSWORD"  # noqa: S105 - a variable name, not a secret
USERS = [
    ("smoke", "attorney", "attorney"),
    ("smoke", "colleague", "attorney"),  # same firm, not on the matter
    ("smoke", "admin", "admin"),
    ("rival", "outsider", "attorney"),
]


def run(command: list[str], cwd: Path, text: str | None, env: dict[str, str]) -> str:
    result = subprocess.run(  # noqa: S603 - fixed commands, no untrusted input
        command,
        cwd=cwd,
        input=text,
        env=os.environ | env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=1200,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{command[0]} failed: {result.stdout}\n{result.stderr}"[-6000:])
    return result.stdout + result.stderr


def compose(*args: str, text: str | None = None, env: dict[str, str] | None = None) -> str:
    return run([*COMPOSE, *args], ROOT, text, PORTS | (env or {}))


def admin(*args: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    passed = [part for name in env or {} for part in ("-e", name)]  # by name: not in argv
    output = compose("exec", "-T", *passed, "api", "lexgraph-admin", *args, env=env)
    parsed: dict[str, Any] = json.loads(output)
    return parsed


def seed(password: str) -> None:
    assert admin("migrate")["applied"], "no migration was applied to the empty database"
    for tenant in ("smoke", "rival"):
        admin("create-tenant", tenant, tenant)
    for tenant, name, role in USERS:
        user = ["--tenant", tenant, "--email", f"{name}@smoke.example", "--name", name]
        admin("create-user", *user, "--role", role, env={PASSWORD_ENV: password})
    records = [
        {
            "url": f"https://www.gao.gov/products/{key.lower()}",  # required form; never fetched
            "file_slug": key.lower(),
            "title": f"{key} (SYNTHETIC)",
            "b_numbers": key,
            "decision_date": decided,
            "text": (FIXTURES / name).read_text(encoding="utf-8"),
        }
        for key, decided, name in [
            ("B-900001.2", "March 3, 2026", "decision_alpha.txt"),
            ("B-900010", "June 9, 2025", "decision_beta.txt"),
        ]
    ]
    lines = "\n".join(json.dumps(r) for r in records)
    write = "import sys; open('/tmp/smoke.jsonl', 'w').write(sys.stdin.read())"
    compose("exec", "-T", "api", "python", "-c", write, text=lines)
    source = ["--source-system", "synthetic", "--license", "CC0-1.0"]
    admin("ingest-jsonl", "/tmp/smoke.jsonl", *source)  # noqa: S108 - inside the container
    snapshot = admin("snapshot", "create", "smoke")["snapshot"]["snapshot_id"]
    admin("snapshot", "activate", str(snapshot))
    admin("index", "graph")


def check_browser(password: str) -> None:
    """The real UI in Chromium against this stack (``services/web/live``)."""
    pnpm = shutil.which("pnpm")
    assert pnpm, "pnpm is not installed"
    command = [pnpm, "exec", "playwright", "test", "-c", "playwright.live.config.ts"]
    env = {UI_PASSWORD_ENV: password, "LEXGRAPH_LIVE_URL": BASE}
    print(run(command, ROOT / "services" / "web", None, env).strip())


def check_logs(http: httpx.Client) -> None:
    """Privileged text is in no container's log, also when the API is down."""
    compose("stop", "api")  # nginx writes failed upstream requests to its error log
    down = http.get("/api/search", params={"q": PRIVILEGED}, timeout=90)
    assert down.status_code in (502, 504), down.status_code
    logs = {s: compose("logs", "--no-color", s) for s in compose("config", "--services").split()}
    assert {"api", "worker", "web", "postgres", "neo4j"} <= set(logs)
    assert "request completed" in logs["api"]
    assert f'"GET /api/search" {down.status_code}' in logs["web"], "failed request not logged"
    forms = (PRIVILEGED, PRIVILEGED.replace(" ", "+"), PRIVILEGED.replace(" ", "%20"))
    leaks = [service for service, log in logs.items() if any(form in log for form in forms)]
    assert leaks == [], f"privileged text in the logs of {leaks}"


def run_checks(password: str, model: MockModel) -> None:
    with httpx.Client(base_url=BASE, headers=CSRF, timeout=30) as http:
        checks.check_page(http)
        checks.check_authentication(http, password)
        print("ok  check_page, check_authentication")
        for check in (checks.check_search, checks.check_text, checks.check_invalid_input):
            check(http)
            print(f"ok  {check.__name__}")
        matter = checks.check_workflows(http)
        print("ok  check_workflows")
        checks.check_cancellation(http, matter, model)
        print("ok  check_cancellation")
        checks.check_isolation(http, matter, password)
        print("ok  check_isolation")
        check_browser(password)
        print("ok  check_browser")
        checks.check_audit(http, password)
        print("ok  check_audit")
        check_logs(http)
        print("ok  check_logs")


def main() -> int:
    password = secrets.token_urlsafe(24)
    try:
        with MockModel() as model:
            print("building and starting the stack (first run: several minutes)", flush=True)
            compose("up", "--build", "--detach", "--wait", "web", "worker")
            seed(password)
            print("ok  seed", flush=True)
            run_checks(password, model)
    except Exception:
        print(compose("logs", "--no-color", "--tail", "40", "api", "worker"), file=sys.stderr)
        raise
    finally:
        compose("down", "--volumes", "--remove-orphans", "--rmi", "local")
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
