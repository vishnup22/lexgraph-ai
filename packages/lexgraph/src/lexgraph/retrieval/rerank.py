"""Cross-encoder reranking behind a minimal interface.

``HttpReranker`` speaks the Text Embeddings Inference ``/rerank`` API
(``{"query", "texts"}`` -> ``[{"index", "score"}]``), which self-hosted rerankers such as
BAAI/bge-reranker models serve. Responses are validated; missing or duplicate indexes are
errors.
"""

from collections.abc import Sequence
from typing import Protocol

import httpx2 as httpx

from lexgraph.retrieval.dense import BackendError


class Reranker(Protocol):
    model_id: str

    async def scores(self, query: str, texts: Sequence[str]) -> list[float]: ...


class HttpReranker:
    def __init__(self, client: httpx.AsyncClient, *, model_id: str) -> None:
        self._client = client
        self.model_id = model_id

    async def scores(self, query: str, texts: Sequence[str]) -> list[float]:
        if not texts:
            return []
        response = await self._client.post(
            "rerank", json={"query": query, "texts": list(texts), "raw_scores": False}
        )
        if response.status_code != httpx.codes.OK:
            raise BackendError(f"rerank request failed: HTTP {response.status_code}")
        items = response.json()
        indexes = sorted(int(item["index"]) for item in items)
        if indexes != list(range(len(texts))):
            raise BackendError("reranker response does not score every text exactly once")
        result = [0.0] * len(texts)
        for item in items:
            result[int(item["index"])] = float(item["score"])
        return result
