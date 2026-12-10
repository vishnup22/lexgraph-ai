"""WP02 acquisition tooling. HTTP tests use httpx MockTransport: MOCKED, no network access."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx2 as httpx
import pytest
from pydantic import ValidationError

from lexgraph.acquisition.fetcher import (
    AcquisitionNotAuthorizedError,
    ManifestFetcher,
    RetryPolicy,
)
from lexgraph.acquisition.manifest import AcquisitionManifest
from lexgraph.acquisition.raw_store import LocalRawStore
from lexgraph.acquisition.sources.gao_jsonl import ImportSettings, iter_records
from lexgraph.common.errors import IntegrityError
from lexgraph.common.hashing import sha256_bytes
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source

FIXTURES = Path(__file__).resolve().parents[3] / "datasets" / "fixtures" / "synthetic"

pytestmark = pytest.mark.anyio
FAST = RetryPolicy(max_attempts=3, base_delay_seconds=0.0, timeout_seconds=5.0)
Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def manifest(**overrides: object) -> AcquisitionManifest:
    data: dict[str, object] = {
        "source_system": "example",
        "description": "test manifest",
        "license": "CC0-1.0",
        "allowed_hosts": ["data.example.org"],
        "min_request_interval_seconds": 0.5,
        "items": [{"source_key": "a", "url": "https://data.example.org/a.txt"}],
    }
    data.update(overrides)
    return AcquisitionManifest.model_validate(data)


def fetcher(tmp_path: Path, handler: Handler) -> tuple[ManifestFetcher, LocalRawStore]:
    store = LocalRawStore(tmp_path)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    fetch = ManifestFetcher(store, client, FAST)
    fetch._pace = _no_pace  # type: ignore[method-assign] # tests do not wait for pacing
    return fetch, store


async def _no_pace(_interval: float) -> None:
    return None


def site(routes: dict[str, httpx.Response]) -> Handler:
    calls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return routes.get(request.url.path, httpx.Response(404))

    handle.calls = calls  # type: ignore[attr-defined]
    return handle


class TestManifest:
    def test_rejects_undeclared_hosts_and_http(self) -> None:
        with pytest.raises(ValidationError, match="not allowed"):
            manifest(items=[{"source_key": "a", "url": "https://evil.example.com/a"}])
        with pytest.raises(ValidationError, match="only https"):
            manifest(items=[{"source_key": "a", "url": "http://data.example.org/a"}])

    def test_rejects_duplicates_and_fast_pacing(self) -> None:
        item = {"source_key": "a", "url": "https://data.example.org/a"}
        with pytest.raises(ValidationError, match="duplicate"):
            manifest(items=[item, item])
        with pytest.raises(ValidationError):
            manifest(min_request_interval_seconds=0.1)

    def test_load_returns_file_hash(self, tmp_path: Path) -> None:
        path = tmp_path / "m.json"
        path.write_text(manifest().model_dump_json(), encoding="utf-8")
        loaded, digest = AcquisitionManifest.load(path)
        assert loaded == manifest()
        assert len(digest) == 64


class TestRawStore:
    def test_write_once_content_addressing(self, tmp_path: Path) -> None:
        store = LocalRawStore(tmp_path)
        digest = store.put(b"bytes")
        assert digest == sha256_bytes(b"bytes")
        assert store.put(b"bytes") == digest
        assert store.get(digest) == b"bytes"
        assert store.exists(digest)
        assert not list(tmp_path.rglob(".partial-*"))

    def test_corruption_is_detected(self, tmp_path: Path) -> None:
        store = LocalRawStore(tmp_path)
        digest = store.put(b"original")
        next(p for p in tmp_path.rglob(digest)).write_bytes(b"tampered")
        with pytest.raises(IntegrityError, match="corrupted"):
            store.get(digest)

    def test_rejects_non_digest_addresses(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="SHA-256"):
            LocalRawStore(tmp_path).get("../../etc/passwd")


class TestFetcher:
    async def test_requires_authorization(self, tmp_path: Path) -> None:
        fetch, _ = fetcher(tmp_path, site({}))
        with pytest.raises(AcquisitionNotAuthorizedError):
            await fetch.run(manifest(), "x" * 64, authorized=False)

    async def test_successful_fetch_is_stored(self, tmp_path: Path) -> None:
        fetch, store = fetcher(tmp_path, site({"/a.txt": httpx.Response(200, content=b"doc")}))
        report = await fetch.run(manifest(), "m" * 64, authorized=True)
        assert [i.sha256 for i in report.acquired] == [sha256_bytes(b"doc")]
        assert store.get(sha256_bytes(b"doc")) == b"doc"
        assert report.failed == {}

    async def test_retries_transient_errors_then_succeeds(self, tmp_path: Path) -> None:
        responses = iter(
            [
                httpx.Response(503),
                httpx.Response(429, headers={"retry-after": "0"}),
                httpx.Response(200, content=b"ok"),
            ]
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404) if request.url.path == "/robots.txt" else next(responses)

        fetch, _ = fetcher(tmp_path, handler)
        report = await fetch.run(manifest(), "m" * 64, authorized=True)
        assert len(report.acquired) == 1

    @pytest.mark.parametrize(
        ("response", "reason"),
        [
            (httpx.Response(403), "HTTP 403"),
            (httpx.Response(503), "HTTP 503"),
            (httpx.Response(302, headers={"location": "https://other.org/x"}), "redirect"),
            (httpx.Response(200, content=b"x" * 11), "exceeds limit"),
        ],
    )
    async def test_failures_are_recorded_not_hidden(
        self, tmp_path: Path, response: httpx.Response, reason: str
    ) -> None:
        fetch, _ = fetcher(tmp_path, site({"/a.txt": response}))
        report = await fetch.run(manifest(max_bytes_per_item=10), "m" * 64, authorized=True)
        assert reason in report.failed["a"]
        assert report.acquired == []

    async def test_hash_mismatch_is_reported(self, tmp_path: Path) -> None:
        items = [
            {
                "source_key": "a",
                "url": "https://data.example.org/a.txt",
                "expected_sha256": "0" * 64,
            }
        ]
        fetch, _ = fetcher(tmp_path, site({"/a.txt": httpx.Response(200, content=b"doc")}))
        report = await fetch.run(manifest(items=items), "m" * 64, authorized=True)
        assert "differs from manifest" in report.failed["a"]

    async def test_existing_objects_are_skipped(self, tmp_path: Path) -> None:
        handler = site({})
        fetch, store = fetcher(tmp_path, handler)
        digest = store.put(b"doc")
        items = [
            {"source_key": "a", "url": "https://data.example.org/a.txt", "expected_sha256": digest}
        ]
        report = await fetch.run(manifest(items=items), "m" * 64, authorized=True)
        assert report.skipped_existing == ["a"]
        assert handler.calls == []  # type: ignore[attr-defined]

    @pytest.mark.parametrize(
        ("robots", "allowed"),
        [
            (httpx.Response(200, text="User-agent: *\nDisallow: /a.txt\n"), False),
            (httpx.Response(200, text="User-agent: *\nDisallow: /private/\n"), True),
            (httpx.Response(404), True),
            (httpx.Response(500), False),
            (httpx.Response(301, headers={"location": "https://x.org/robots.txt"}), False),
        ],
    )
    async def test_robots_txt_is_honoured(
        self, tmp_path: Path, robots: httpx.Response, allowed: bool
    ) -> None:
        routes = {"/robots.txt": robots, "/a.txt": httpx.Response(200, content=b"doc")}
        fetch, _ = fetcher(tmp_path, site(routes))
        report = await fetch.run(manifest(), "m" * 64, authorized=True)
        assert bool(report.acquired) is allowed
        if not allowed:
            assert report.failed["a"] == "LexGraphError: disallowed by robots.txt"

    async def test_network_error_on_robots_disallows(self, tmp_path: Path) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("unreachable", request=request)

        fetch, _ = fetcher(tmp_path, handler)
        report = await fetch.run(manifest(), "m" * 64, authorized=True)
        assert report.failed["a"] == "LexGraphError: disallowed by robots.txt"


class TestGaoImporter:
    SETTINGS = ImportSettings(
        source_system="gao_corpus",
        license="US-Gov-PD (17 U.S.C. 105); compilation license undeclared",
        dataset_sha256="d" * 64,
        acquired_at=datetime(2026, 12, 8, tzinfo=UTC),
    )

    def test_imports_valid_records_and_reports_invalid_ones(self) -> None:
        with (FIXTURES / "gao_records.jsonl").open(encoding="utf-8") as lines:
            result = iter_records(lines, self.SETTINGS)
        assert [s.source_key for s in result.sources] == ["b-900001.2"]
        assert sorted(result.invalid) == [2, 3, 4, 5]
        assert "decision_date" in result.invalid[3]
        source = result.sources[0]
        assert source.raw_text == (FIXTURES / "decision_alpha.txt").read_text(encoding="utf-8")
        assert source.metadata.docket_numbers == ("B-900001.2",)
        assert source.provenance.acquisition_method == "jsonl-import:" + "d" * 16
        outcome = normalize_source(source)
        assert isinstance(outcome, AcceptedDocument)
        assert outcome.version.document_id == "gao_corpus:b-900001.2"

    def test_third_party_labels_are_not_imported(self) -> None:
        with (FIXTURES / "gao_records.jsonl").open(encoding="utf-8") as lines:
            source = iter_records(lines, self.SETTINGS).sources[0]
        described = source.metadata.model_dump_json() + source.provenance.model_dump_json()
        assert "sustained" not in described  # third-party outcome label
        assert "Department of Examples" not in described  # third-party agency label
