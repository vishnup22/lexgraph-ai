"""Immutable, content-addressed storage for acquired bytes.

Objects are addressed by the SHA-256 of their bytes and written once. Writes go to a
temporary file that is renamed into place, so a crash never leaves a partial object under a
valid address. Reads re-hash the bytes and fail loudly on corruption.

``RawStore`` is the minimal interface the rest of the system depends on; ``LocalRawStore``
serves development and single-host deployments, and an S3-compatible implementation can
replace it without changing callers.
"""

import os
import re
import tempfile
from pathlib import Path
from typing import Protocol

from lexgraph.common.errors import IntegrityError
from lexgraph.common.hashing import sha256_bytes

_DIGEST = re.compile(r"[0-9a-f]{64}")


class RawStore(Protocol):
    def put(self, data: bytes) -> str: ...
    def get(self, sha256: str) -> bytes: ...
    def exists(self, sha256: str) -> bool: ...


class LocalRawStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, sha256: str) -> Path:
        if not _DIGEST.fullmatch(sha256):
            raise ValueError("object address must be a lowercase hex SHA-256 digest")
        return self._root / sha256[:2] / sha256[2:4] / sha256

    def put(self, data: bytes) -> str:
        digest = sha256_bytes(data)
        target = self._path(digest)
        if target.exists():
            return digest
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".partial-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, target)
        except BaseException:
            Path(temp_name).unlink(missing_ok=True)
            raise
        return digest

    def get(self, sha256: str) -> bytes:
        data = self._path(sha256).read_bytes()
        if sha256_bytes(data) != sha256:
            raise IntegrityError(f"raw object {sha256} is corrupted")
        return data

    def exists(self, sha256: str) -> bool:
        return self._path(sha256).exists()
