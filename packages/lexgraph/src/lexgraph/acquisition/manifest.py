"""Acquisition manifests: the reviewed, hash-pinned list of what may be acquired.

A manifest names its source system, license statement, the only hosts that may be
contacted, and the items to fetch. The manifest's own SHA-256 identifies a corpus build, so
the exact acquisition can be reproduced and audited.
"""

import json
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lexgraph.common.hashing import sha256_text


class ManifestItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_key: str = Field(min_length=1, max_length=200)
    url: str
    expected_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class AcquisitionManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_system: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    description: str
    license: str = Field(min_length=1, description="SPDX id or explicit public-domain basis")
    allowed_hosts: frozenset[str] = Field(min_length=1)
    min_request_interval_seconds: float = Field(default=2.0, ge=0.5)
    max_bytes_per_item: int = Field(default=50_000_000, ge=1)
    items: tuple[ManifestItem, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        keys = [item.source_key for item in self.items]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate source_key in manifest")
        for item in self.items:
            parts = urlsplit(item.url)
            if parts.scheme != "https":
                raise ValueError(f"{item.source_key}: only https URLs are allowed")
            if parts.hostname not in self.allowed_hosts:
                raise ValueError(f"{item.source_key}: host {parts.hostname} is not allowed")
        return self

    @classmethod
    def load(cls, path: Path) -> tuple["AcquisitionManifest", str]:
        """Load a JSON manifest; return it with the SHA-256 of the file's text."""
        text = path.read_text(encoding="utf-8")
        return cls.model_validate(json.loads(text)), sha256_text(text)
