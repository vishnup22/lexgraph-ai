"""Manifest-driven HTTP acquisition.

Safety properties, all enforced in code:
  * Nothing is fetched unless the caller passes ``authorized=True`` (the CLI requires an
    explicit flag). Acquisition from government sources is paused by owner directive.
  * Only hosts declared in the manifest are contacted; redirects are never followed.
  * robots.txt is honoured per RFC 9309: 4xx means no restrictions; 5xx or a network
    error means the whole host is treated as disallowed.
  * Requests are spaced by the manifest's minimum interval; retries are bounded with
    exponential backoff and honour ``Retry-After``.
  * Responses larger than the manifest limit are refused, not truncated.
  * Access controls are respected: 401/403 are recorded as failures and never retried or
    circumvented.
  * Already-stored items (by expected hash) are skipped, so runs are resumable.
"""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx2 as httpx
from httpx2 import codes

from lexgraph.acquisition.manifest import AcquisitionManifest, ManifestItem
from lexgraph.acquisition.raw_store import RawStore
from lexgraph.common.errors import LexGraphError

USER_AGENT = "LexGraphAcquisition/0.1"
_ROBOTS_AGENT = "LexGraphAcquisition"
_RETRYABLE = frozenset({429, 500, 502, 503, 504})


class AcquisitionNotAuthorizedError(LexGraphError):
    """Acquisition was attempted without explicit authorization."""


@dataclass(frozen=True, slots=True)
class AcquiredItem:
    source_key: str
    url: str
    sha256: str
    acquired_at: datetime
    byte_count: int


@dataclass(slots=True)
class AcquisitionReport:
    manifest_sha256: str
    acquired: list[AcquiredItem] = field(default_factory=list)
    skipped_existing: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay_seconds: float = 2.0
    max_delay_seconds: float = 60.0
    timeout_seconds: float = 60.0


class ManifestFetcher:
    def __init__(
        self,
        store: RawStore,
        client: httpx.AsyncClient,
        retry: RetryPolicy | None = None,
    ) -> None:
        self._store = store
        self._client = client
        self._retry = retry or RetryPolicy()
        self._last_request = 0.0
        self._robots: dict[str, RobotFileParser | None] = {}

    async def run(
        self, manifest: AcquisitionManifest, manifest_sha256: str, *, authorized: bool
    ) -> AcquisitionReport:
        if not authorized:
            raise AcquisitionNotAuthorizedError("acquisition requires explicit authorization")
        report = AcquisitionReport(manifest_sha256=manifest_sha256)
        for item in manifest.items:
            if item.expected_sha256 and self._store.exists(item.expected_sha256):
                report.skipped_existing.append(item.source_key)
                continue
            try:
                report.acquired.append(await self._fetch(manifest, item))
            except (httpx.HTTPError, LexGraphError) as error:
                report.failed[item.source_key] = f"{type(error).__name__}: {error}"
        return report

    async def _fetch(self, manifest: AcquisitionManifest, item: ManifestItem) -> AcquiredItem:
        if not await self._robots_allow(manifest, item.url):
            raise LexGraphError("disallowed by robots.txt")
        for attempt in range(1, self._retry.max_attempts + 1):
            await self._pace(manifest.min_request_interval_seconds)
            response = await self._client.get(
                item.url,
                headers={"User-Agent": USER_AGENT},
                timeout=self._retry.timeout_seconds,
                follow_redirects=False,
            )
            if response.status_code in _RETRYABLE and attempt < self._retry.max_attempts:
                await asyncio.sleep(self._delay(attempt, response))
                continue
            return self._accept(manifest, item, response)
        raise AssertionError("unreachable: the final attempt always returns or raises")

    def _accept(
        self, manifest: AcquisitionManifest, item: ManifestItem, response: httpx.Response
    ) -> AcquiredItem:
        if response.is_redirect:
            location = response.headers.get("location", "")
            host = urlsplit(location).hostname
            raise LexGraphError(f"redirect to {host or location!r} not followed; update manifest")
        if response.status_code != codes.OK:
            raise LexGraphError(f"HTTP {response.status_code}")
        data = response.content
        if len(data) > manifest.max_bytes_per_item:
            raise LexGraphError(f"{len(data)} bytes exceeds limit {manifest.max_bytes_per_item}")
        digest = self._store.put(data)
        if item.expected_sha256 and digest != item.expected_sha256:
            raise LexGraphError(f"hash {digest} differs from manifest {item.expected_sha256}")
        return AcquiredItem(item.source_key, item.url, digest, datetime.now(UTC), len(data))

    async def _robots_allow(self, manifest: AcquisitionManifest, url: str) -> bool:
        host = urlsplit(url).hostname or ""
        if host not in self._robots:
            self._robots[host] = await self._load_robots(manifest, host)
        parser = self._robots[host]
        return parser is not None and parser.can_fetch(_ROBOTS_AGENT, url)

    async def _load_robots(
        self, manifest: AcquisitionManifest, host: str
    ) -> RobotFileParser | None:
        """Parsed robots.txt; an empty parser allows all; None means disallow all."""
        await self._pace(manifest.min_request_interval_seconds)
        try:
            response = await self._client.get(
                f"https://{host}/robots.txt",
                headers={"User-Agent": USER_AGENT},
                timeout=self._retry.timeout_seconds,
                follow_redirects=False,
            )
        except httpx.HTTPError:
            return None
        parser = RobotFileParser()
        if response.status_code == codes.OK:
            parser.parse(response.text.splitlines())
            return parser
        if codes.is_client_error(response.status_code):
            parser.parse([])  # robots.txt unavailable: no restrictions (RFC 9309 2.3.1.3)
            return parser
        return None  # 5xx, or a redirect we do not follow: treat the host as disallowed

    def _delay(self, attempt: int, response: httpx.Response) -> float:
        retry_after = response.headers.get("retry-after", "")
        if retry_after.isdigit():
            return min(float(retry_after), self._retry.max_delay_seconds)
        backoff: float = self._retry.base_delay_seconds * 2.0 ** (attempt - 1)
        return min(backoff, self._retry.max_delay_seconds)

    async def _pace(self, interval: float) -> None:
        wait = self._last_request + interval - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request = time.monotonic()
