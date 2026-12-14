"""``lexgraph-admin``: operator commands. Configuration comes from the environment
(``.env.example``); secrets are never accepted as command-line arguments.

Commands report their full outcome as JSON on stdout and exit non-zero on any failure or
partial result, so automation never mistakes a partial ingest for a complete one.
"""

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Coroutine
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2 as httpx
from pydantic import SecretStr

from lexgraph.acquisition.fetcher import ManifestFetcher
from lexgraph.acquisition.manifest import AcquisitionManifest
from lexgraph.acquisition.raw_store import LocalRawStore
from lexgraph.acquisition.sources.gao_jsonl import ImportSettings, iter_records
from lexgraph.common.errors import LexGraphError
from lexgraph.evaluation.benchmark import load_benchmark
from lexgraph.evaluation.runner import EvaluationSettings, evaluate
from lexgraph.persistence.ingest import ingest_sources
from lexgraph.persistence.migrations import apply_migrations
from lexgraph.retrieval.indexing import Indexer
from lexgraph.security.model import Role
from lexgraph.security.store import NewUser
from lexgraph_api.container import Container, build_container, run_worker
from lexgraph_api.observability import configure_logging
from lexgraph_api.settings import Settings

Command = Callable[[argparse.Namespace, Container], Coroutine[Any, Any, dict[str, Any]]]
BOOTSTRAP_PASSWORD_ENV = "LEXGRAPH_BOOTSTRAP_PASSWORD"  # noqa: S105 - a variable name, not a secret


async def _migrate(_args: argparse.Namespace, c: Container) -> dict[str, Any]:
    return {"applied": await apply_migrations(c.database)}


async def _create_tenant(args: argparse.Namespace, c: Container) -> dict[str, Any]:
    await c.security.create_tenant(args.tenant, args.name)
    return {"tenant": args.tenant}


async def _create_admin(args: argparse.Namespace, c: Container) -> dict[str, Any]:
    password = os.environ.get(BOOTSTRAP_PASSWORD_ENV)
    if not password:
        raise SystemExit(f"set {BOOTSTRAP_PASSWORD_ENV} (never pass passwords as arguments)")
    user = NewUser(
        tenant_id=args.tenant,
        email=args.email,
        name=args.name,
        role=Role(args.role),
        password=SecretStr(password),
    )
    return {"user_id": str(await c.security.create_user(None, user))}


async def _ingest_jsonl(args: argparse.Namespace, c: Container) -> dict[str, Any]:
    path = Path(args.path)
    settings = ImportSettings(
        source_system=args.source_system,
        license=args.license,
        dataset_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        acquired_at=datetime.now(UTC),
    )
    with path.open(encoding="utf-8") as lines:
        imported = iter_records(lines, settings)
    report = await ingest_sources(imported.sources, c.corpus)
    result: dict[str, Any] = {"invalid_lines": imported.invalid, **asdict(report)}
    result["complete"] = report.complete and not imported.invalid
    return result


async def _snapshot(args: argparse.Namespace, c: Container) -> dict[str, Any]:
    if args.action == "create":
        snapshot = await c.snapshots.create(args.label, await c.corpus.latest_version_ids())
    elif args.action == "activate":
        snapshot = await c.snapshots.activate(int(args.label))
    else:
        snapshot = await c.snapshots.rollback()
    return {"snapshot": asdict(snapshot)}


async def _index(args: argparse.Namespace, c: Container) -> dict[str, Any]:
    snapshot = await c.snapshots.active()
    if snapshot is None:
        raise SystemExit("no active snapshot")
    indexer = Indexer(c.database, c.corpus)
    if args.target == "graph":
        if c.graph is None:
            raise SystemExit("graph store not configured")
        await c.graph.ensure_schema()
        report = await indexer.sync_graph(snapshot.snapshot_id, c.graph)
    else:
        embeddings, vectors = c.search.backends.embeddings, c.search.backends.vectors
        if embeddings is None or vectors is None:
            raise SystemExit("dense retrieval not configured")
        report = await indexer.sync_vectors(snapshot.snapshot_id, embeddings, vectors)
    return {"indexed": report.indexed, "purged": report.purged}  # purges are irreversible


async def _acquire(args: argparse.Namespace, _c: Container) -> dict[str, Any]:
    manifest, digest = AcquisitionManifest.load(Path(args.manifest))
    async with httpx.AsyncClient(follow_redirects=False) as client:
        fetcher = ManifestFetcher(LocalRawStore(Path(args.raw_dir)), client)
        report = await fetcher.run(manifest, digest, authorized=args.authorized)
    return {**asdict(report), "complete": not report.failed}


def checkout_version() -> str:
    """The git commit this code runs from, marked ``-dirty`` with uncommitted changes."""
    git, here = shutil.which("git"), Path(__file__).resolve()

    def ask(*arguments: str) -> str:
        if git is None:
            raise ValueError("git is not available: pass --code-version")
        result = subprocess.run(  # noqa: S603 - fixed arguments, resolved executable
            [git, "-C", str(here.parent), *arguments],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            raise ValueError("this code is not in a git checkout: pass --code-version")
        return result.stdout.strip()

    ask("ls-files", "--error-unmatch", here.name)  # tracked here, not merely inside some checkout
    return ask("rev-parse", "HEAD") + ("-dirty" if ask("status", "--porcelain") else "")


async def _evaluate(args: argparse.Namespace, c: Container) -> dict[str, Any]:
    snapshot = await c.snapshots.active()
    settings = EvaluationSettings(
        snapshot_id=snapshot.snapshot_id if snapshot else None,
        code_version=args.code_version or await asyncio.to_thread(checkout_version),
        allow_test=args.allow_test,
    )
    report = await evaluate(load_benchmark(Path(args.benchmark)), c.search.backends, settings)
    return report.model_dump(mode="json")


async def _worker(_args: argparse.Namespace, c: Container) -> dict[str, Any]:
    if c.engine is None:
        raise SystemExit("model gateway not configured (LEXGRAPH_MODEL_ROUTES)")
    configure_logging(c.settings.log_level)  # a service: JSON lines, exceptions without messages
    await run_worker(c.engine)
    return {}  # pragma: no cover - runs until cancelled


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lexgraph-admin")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate")
    tenant = sub.add_parser("create-tenant")
    tenant.add_argument("tenant")
    tenant.add_argument("name")
    admin = sub.add_parser("create-user", help=f"password is read from {BOOTSTRAP_PASSWORD_ENV}")
    for flag in ("--tenant", "--email", "--name"):
        admin.add_argument(flag, required=True)
    admin.add_argument("--role", choices=[r.value for r in Role], default=Role.ADMIN.value)
    ingest = sub.add_parser("ingest-jsonl")
    ingest.add_argument("path")
    ingest.add_argument("--source-system", required=True)
    ingest.add_argument("--license", required=True)
    snapshot = sub.add_parser("snapshot")
    snapshot.add_argument("action", choices=["create", "activate", "rollback"])
    snapshot.add_argument("label", nargs="?", default="", help="label (create) or id (activate)")
    index = sub.add_parser("index")
    index.add_argument("target", choices=["vectors", "graph"])
    acquire = sub.add_parser("acquire", help="download a manifest (requires --authorized)")
    acquire.add_argument("manifest")
    acquire.add_argument("--raw-dir", required=True)
    acquire.add_argument(
        "--authorized",
        action="store_true",
        help="confirm that acquisition from these sources is approved",
    )
    evaluation = sub.add_parser("evaluate", help="run a benchmark on the active snapshot")
    evaluation.add_argument("benchmark")
    evaluation.add_argument(
        "--allow-test",
        action="store_true",
        help="include the held-out test split (final evaluation only)",
    )
    evaluation.add_argument(
        "--code-version",
        type=lambda value: f"declared:{value}",
        help="the code version, where there is no git checkout to read it from (a container);"
        " recorded as declared, not verified",
    )
    sub.add_parser("worker")
    return parser


COMMANDS: dict[str, Command] = {
    "migrate": _migrate,
    "create-tenant": _create_tenant,
    "create-user": _create_admin,
    "ingest-jsonl": _ingest_jsonl,
    "snapshot": _snapshot,
    "index": _index,
    "acquire": _acquire,
    "evaluate": _evaluate,
    "worker": _worker,
}


async def _main(args: argparse.Namespace) -> dict[str, Any]:
    container = await build_container(Settings.from_env())
    try:
        return await COMMANDS[args.command](args, container)
    finally:
        await container.close()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = asyncio.run(_main(args), loop_factory=asyncio.SelectorEventLoop)
    except (LexGraphError, OSError, ValueError) as error:
        # Expected operator errors are reported as JSON without a traceback; anything else
        # (a programming error) still propagates with its traceback.
        print(json.dumps({"error": f"{type(error).__name__}: {error}"}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, default=str))
    return 0 if result.get("complete", True) else 1


if __name__ == "__main__":
    sys.exit(main())
