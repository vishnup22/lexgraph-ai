"""Content hashing. SHA-256 over UTF-8 bytes; no normalization is applied before hashing."""

import hashlib
import json
from typing import Any


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """Hash text exactly as given. Callers must not normalize text before hashing originals."""
    return sha256_bytes(text.encode("utf-8"))


def sha256_json(value: Any) -> str:
    """Hash a JSON-serializable value canonically (sorted keys, no insignificant whitespace)."""
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256_text(canonical)
