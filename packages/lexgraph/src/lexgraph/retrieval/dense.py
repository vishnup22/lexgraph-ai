"""Dense retrieval: embedding client and vector index interfaces with HTTP implementations.

* ``OpenAICompatibleEmbeddings`` speaks the ``/v1/embeddings`` API implemented by hosted
  providers and by self-hosted servers (vLLM, Text Embeddings Inference, Ollama), so the
  model is configuration, not code.
* ``QdrantVectorIndex`` uses Qdrant's REST API directly; ``VectorIndex`` is the only
  interface callers use, so Qdrant can be replaced (e.g. by pgvector).
Responses are validated: a wrong count or dimension is an error, never padded or truncated.
``search`` takes the versions a query may see (snapshot, PUBLIC, metadata filter) and the
paragraph kinds it admits, and applies both inside the index before its top-k, so
ineligible vectors (other versions, excluded headings) never take a slot. Points carry
their paragraph kind in the payload; the index records ``VECTOR_PAYLOAD`` with the model so
points written without it are detected as mismatched and rebuilt by the next sync.
"""

import uuid
from collections.abc import Sequence
from typing import Any, Protocol

import httpx2 as httpx
from pydantic import BaseModel, ConfigDict

from lexgraph.common.errors import LexGraphError
from lexgraph.documents.model import ParagraphKind
from lexgraph.retrieval.types import Hit, RetrievalMethod

_POINT_NAMESPACE = uuid.UUID("6f1c2a52-5c7e-4d0e-9a51-0c6f1b0d4a11")
VECTOR_PAYLOAD = "payload-kind@1"  # payload schema; recorded with the embedding model


class BackendError(LexGraphError):
    """A retrieval backend returned an error or an invalid response."""


class EmbeddingClient(Protocol):
    model_id: str
    dimensions: int

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class VectorPoint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    paragraph_id: str
    version_id: str
    kind: ParagraphKind
    vector: list[float]


class VectorIndex(Protocol):
    async def ensure_collection(self, dimensions: int) -> None: ...
    async def upsert(self, points: Sequence[VectorPoint]) -> None: ...
    async def delete_versions(self, version_ids: Sequence[str]) -> None: ...
    async def search(
        self,
        vector: Sequence[float],
        k: int,
        version_ids: Sequence[str],
        kinds: Sequence[ParagraphKind],
    ) -> list[Hit]: ...


class OpenAICompatibleEmbeddings:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        model_id: str,
        dimensions: int,
        batch_size: int = 64,
    ) -> None:
        self._client = client
        self.model_id = model_id
        self.dimensions = dimensions
        self._batch_size = batch_size

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            response = await self._client.post(
                "embeddings", json={"model": self.model_id, "input": batch}
            )
            if response.status_code != httpx.codes.OK:
                raise BackendError(f"embedding request failed: HTTP {response.status_code}")
            data = sorted(response.json().get("data", []), key=lambda d: d.get("index", 0))
            if len(data) != len(batch):
                raise BackendError(f"expected {len(batch)} embeddings, got {len(data)}")
            for item in data:
                vector = [float(x) for x in item["embedding"]]
                if len(vector) != self.dimensions:
                    raise BackendError(f"embedding dimension {len(vector)} != {self.dimensions}")
                vectors.append(vector)
        return vectors


def point_id(paragraph_id: str) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, paragraph_id))


class QdrantVectorIndex:
    def __init__(self, client: httpx.AsyncClient, collection: str) -> None:
        self._client = client
        self._collection = collection

    async def _call(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        response = await self._client.request(
            method, f"collections/{self._collection}{path}", json=payload
        )
        if response.status_code not in (httpx.codes.OK, httpx.codes.ACCEPTED):
            raise BackendError(f"qdrant {method} {path or '/'}: HTTP {response.status_code}")
        return response.json().get("result")

    async def ensure_collection(self, dimensions: int) -> None:
        response = await self._client.get(f"collections/{self._collection}")
        if response.status_code == httpx.codes.OK:
            size = response.json()["result"]["config"]["params"]["vectors"]["size"]
            if size != dimensions:
                raise BackendError(f"collection has dimension {size}, expected {dimensions}")
            return
        await self._call("PUT", "", {"vectors": {"size": dimensions, "distance": "Cosine"}})
        for field in ("version_id", "kind"):
            await self._call("PUT", "/index", {"field_name": field, "field_schema": "keyword"})

    async def upsert(self, points: Sequence[VectorPoint]) -> None:
        body = {
            "points": [
                {
                    "id": point_id(p.paragraph_id),
                    "vector": p.vector,
                    "payload": {
                        "paragraph_id": p.paragraph_id,
                        "version_id": p.version_id,
                        "kind": p.kind.value,
                    },
                }
                for p in points
            ]
        }
        await self._call("PUT", "/points?wait=true", body)

    async def delete_versions(self, version_ids: Sequence[str]) -> None:
        if not version_ids:
            return
        selector = {
            "filter": {"must": [{"key": "version_id", "match": {"any": list(version_ids)}}]}
        }
        await self._call("POST", "/points/delete?wait=true", selector)

    async def search(
        self,
        vector: Sequence[float],
        k: int,
        version_ids: Sequence[str],
        kinds: Sequence[ParagraphKind],
    ) -> list[Hit]:
        if not version_ids or not kinds:
            return []
        only = {
            "must": [
                {"key": "version_id", "match": {"any": list(version_ids)}},
                {"key": "kind", "match": {"any": [k.value for k in kinds]}},
            ]
        }
        body = {"query": list(vector), "limit": k, "with_payload": True, "filter": only}
        result = await self._call("POST", "/points/query", body)
        return [
            Hit(
                paragraph_id=point["payload"]["paragraph_id"],
                method=RetrievalMethod.DENSE,
                rank=i,
                score=float(point["score"]),
            )
            for i, point in enumerate(result["points"], start=1)
        ]
