"""Retrieval units. HTTP clients are exercised against httpx MockTransport: MOCKED responses."""

import json

import httpx2 as httpx
import pytest

from lexgraph.retrieval.dense import BackendError, OpenAICompatibleEmbeddings, QdrantVectorIndex
from lexgraph.retrieval.fusion import reciprocal_rank_fusion
from lexgraph.retrieval.pipeline import RetrievalBackends, RetrievalConfig, RetrievalPipeline
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph.retrieval.rerank import HttpReranker
from lexgraph.retrieval.types import Hit, RetrievalMethod

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def hits(method: RetrievalMethod, *ids: str) -> list[Hit]:
    return [Hit(paragraph_id=p, method=method, rank=i, score=0.0) for i, p in enumerate(ids, 1)]


def client(handler: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        base_url="https://models.invalid/v1/",
    )


class TestFusion:
    def test_rrf_scores_and_order(self) -> None:
        fused = reciprocal_rank_fusion(
            [hits(RetrievalMethod.LEXICAL, "a", "b"), hits(RetrievalMethod.DENSE, "b", "c")], k=60
        )
        assert [pid for pid, _, _ in fused] == ["b", "a", "c"]
        assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61)
        assert fused[0][2] == {RetrievalMethod.LEXICAL: 2, RetrievalMethod.DENSE: 1}

    def test_ties_break_by_id_and_best_rank_is_kept(self) -> None:
        fused = reciprocal_rank_fusion(
            [hits(RetrievalMethod.LEXICAL, "z"), hits(RetrievalMethod.LEXICAL, "y", "z")]
        )
        assert [pid for pid, _, _ in fused] == ["z", "y"]
        assert fused[0][2] == {RetrievalMethod.LEXICAL: 1}
        tied = reciprocal_rank_fusion(
            [hits(RetrievalMethod.DENSE, "q"), hits(RetrievalMethod.LEXICAL, "p")]
        )
        assert [pid for pid, _, _ in tied] == ["p", "q"]

    def test_invalid_k(self) -> None:
        with pytest.raises(ValueError, match="positive"):
            reciprocal_rank_fusion([], k=0)


class TestEmbeddings:
    async def test_batches_and_orders_by_index(self) -> None:
        requests: list[list[str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            batch = json.loads(request.content)["input"]
            requests.append(batch)
            data = [{"index": i, "embedding": [float(len(t)), 1.0]} for i, t in enumerate(batch)]
            return httpx.Response(200, json={"data": list(reversed(data))})

        embedder = OpenAICompatibleEmbeddings(
            client(handler), model_id="m", dimensions=2, batch_size=2
        )
        vectors = await embedder.embed(["a", "bb", "ccc"])
        assert vectors == [[1.0, 1.0], [2.0, 1.0], [3.0, 1.0]]
        assert requests == [["a", "bb"], ["ccc"]]

    @pytest.mark.parametrize(
        ("response", "message"),
        [
            (httpx.Response(500), "HTTP 500"),
            (httpx.Response(200, json={"data": []}), "expected 1 embeddings"),
            (httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]}), "dimension"),
        ],
    )
    async def test_invalid_responses_raise(self, response: httpx.Response, message: str) -> None:
        embedder = OpenAICompatibleEmbeddings(
            client(lambda _r: response), model_id="m", dimensions=2
        )
        with pytest.raises(BackendError, match=message):
            await embedder.embed(["text"])


class TestReranker:
    async def test_scores_in_input_order(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert json.loads(request.content)["texts"] == ["x", "y"]
            return httpx.Response(
                200, json=[{"index": 1, "score": 0.9}, {"index": 0, "score": 0.2}]
            )

        assert await HttpReranker(client(handler), model_id="r").scores("q", ["x", "y"]) == [
            0.2,
            0.9,
        ]
        assert await HttpReranker(client(handler), model_id="r").scores("q", []) == []

    @pytest.mark.parametrize(
        "response",
        [httpx.Response(503), httpx.Response(200, json=[{"index": 0, "score": 1.0}])],
    )
    async def test_invalid_responses_raise(self, response: httpx.Response) -> None:
        with pytest.raises(BackendError):
            await HttpReranker(client(lambda _r: response), model_id="r").scores("q", ["x", "y"])


def test_pipeline_rejects_enabled_components_without_backends() -> None:
    backends = RetrievalBackends(postgres=PostgresRetrieval(None))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"\['dense', 'rerank', 'graph_expansion'\]"):
        RetrievalPipeline(backends, RetrievalConfig(rerank=True, graph_expansion=True))


class TestQdrant:
    """MOCKED Qdrant REST responses; live behaviour is covered by integration tests."""

    async def test_existing_collection_dimension_is_checked(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = {"result": {"config": {"params": {"vectors": {"size": 8}}}}}
            return httpx.Response(200, json=body)

        index = QdrantVectorIndex(client(handler), "c")
        await index.ensure_collection(8)  # matches: no change requested
        with pytest.raises(BackendError, match="dimension 8, expected 16"):
            await index.ensure_collection(16)

    async def test_http_errors_raise_backend_error(self) -> None:
        index = QdrantVectorIndex(client(lambda _r: httpx.Response(500)), "c")
        with pytest.raises(BackendError, match="HTTP 500"):
            await index.delete_versions(["v"])
        await index.delete_versions([])  # nothing to delete: no request
