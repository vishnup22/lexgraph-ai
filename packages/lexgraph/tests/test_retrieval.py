"""Retrieval units. HTTP clients are exercised against httpx MockTransport: MOCKED responses."""

import json
from datetime import UTC, datetime

import httpx2 as httpx
import pytest
from pydantic import ValidationError

from lexgraph.documents.model import ParagraphKind
from lexgraph.ontology.schema import (
    EdgeProvenance,
    ExtractionMethod,
    Node,
    NodeType,
    RelationType,
    ReviewStatus,
)
from lexgraph.ontology.store import Direction, Neighbor
from lexgraph.retrieval.dense import BackendError, OpenAICompatibleEmbeddings, QdrantVectorIndex
from lexgraph.retrieval.expansion import MAX_PAGES, Page, admitted_neighbors
from lexgraph.retrieval.fusion import reciprocal_rank_fusion
from lexgraph.retrieval.pipeline import (
    RetrievalBackends,
    RetrievalConfig,
    RetrievalPipeline,
    _deduplicate,
)
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph.retrieval.rerank import HttpReranker
from lexgraph.retrieval.types import Hit, Passage, RetrievalMethod, SearchCoverage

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

    def test_method_weights(self) -> None:
        rankings = [hits(RetrievalMethod.LEXICAL, "a"), hits(RetrievalMethod.DENSE, "b")]
        assert [p for p, _, _ in reciprocal_rank_fusion(rankings)] == ["a", "b"]  # tie: by id
        weighted = reciprocal_rank_fusion(rankings, weights={RetrievalMethod.DENSE: 2.0})
        assert [p for p, _, _ in weighted] == ["b", "a"]
        assert weighted[0][1] == pytest.approx(2 / 61)
        muted = reciprocal_rank_fusion(rankings, weights={RetrievalMethod.LEXICAL: 0.0})
        assert muted[-1] == ("a", 0.0, {RetrievalMethod.LEXICAL: 1})  # kept, never dropped
        with pytest.raises(ValueError, match="negative"):
            reciprocal_rank_fusion(rankings, weights={RetrievalMethod.DENSE: -1.0})
        with pytest.raises(ValidationError):
            RetrievalConfig(method_weights={RetrievalMethod.DENSE: -1.0})


def _neighbor(key: str) -> Neighbor:
    node = Node(
        key=key,
        type=NodeType.PARAGRAPH,
        label=key,
        method=ExtractionMethod.DETERMINISTIC,
        review_status=ReviewStatus.NOT_REQUIRED,
    )
    provenance = EdgeProvenance(
        method=ExtractionMethod.DETERMINISTIC,
        review_status=ReviewStatus.NOT_REQUIRED,
        created_at=datetime(2026, 12, 9, tzinfo=UTC),
    )
    return Neighbor(node, RelationType.CITES, Direction.IN, provenance, None)


class TestGraphPaging:
    """LEX-002 (audit: graph pagination): entries the caller may not use must not take up
    the page budget. Uses an in-memory page function (no graph database)."""

    @staticmethod
    def pages(keys: list[str]) -> tuple[list[tuple[int, int]], Page]:
        calls: list[tuple[int, int]] = []

        async def page(limit: int, offset: int) -> list[Neighbor]:
            calls.append((limit, offset))
            return [_neighbor(k) for k in keys[offset : offset + limit]]

        return calls, page

    @staticmethod
    async def public_only(batch: list[Neighbor]) -> list[Neighbor]:
        return [n for n in batch if n.node.key.startswith("public")]

    async def test_withheld_entries_do_not_consume_the_budget(self) -> None:
        keys = [f"hidden-{i:03d}" for i in range(7)] + ["public-1", "public-2", "public-3"]
        calls, page = self.pages(keys)
        shown, limited = await admitted_neighbors(page, self.public_only, 2)
        assert [n.node.key for n in shown] == ["public-1", "public-2"]
        assert not limited
        assert calls == [(2, 0), (2, 2), (2, 4), (2, 6), (2, 8)]

    async def test_short_page_ends_the_scan_and_max_pages_is_reported(self) -> None:
        _calls, page = self.pages(["hidden", "public-1"])
        shown, limited = await admitted_neighbors(page, self.public_only, 5)
        assert ([n.node.key for n in shown], limited) == (["public-1"], False)
        hidden = [f"hidden-{i:04d}" for i in range(MAX_PAGES * 3)] + ["public-late"]
        calls, page = self.pages(hidden)
        shown, limited = await admitted_neighbors(page, self.public_only, 3)
        assert (shown, limited, len(calls)) == ([], True, MAX_PAGES)


def _passage(pid: str, document: str, sha: str) -> Passage:
    return Passage(
        paragraph_id=pid,
        version_id=pid.split("#", maxsplit=1)[0],
        document_id=document,
        title="t",
        decision_date=None,
        kind=ParagraphKind.BODY,
        text="same",
        fused_score=0.0,
        method_ranks={},
        ordinal=1,
        start=0,
        end=4,
        text_sha256=sha,
        tribunal="GAO",
        jurisdiction="US-federal",
        document_type="decision",
    )


def test_deduplication_merges_same_text_within_a_document_only() -> None:
    coverage = SearchCoverage()
    results = [
        _passage("d:a@1#p1", "d:a", "h1"),
        _passage("d:b@1#p1", "d:b", "h1"),  # same text, another authority: kept
        _passage("d:a@2#p1", "d:a", "h1"),  # same text, same document (later version): merged
        _passage("d:a@2#p2", "d:a", "h2"),
    ]
    kept = _deduplicate(results, coverage)
    assert [p.paragraph_id for p in kept] == ["d:a@1#p1", "d:b@1#p1", "d:a@2#p2"]
    assert kept[0].duplicates == ["d:a@2#p1"]
    assert coverage.duplicates_merged == 1
    assert _deduplicate(results, SearchCoverage()) == kept  # deterministic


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

    async def test_search_filters_versions_and_kinds_inside_the_index(self) -> None:
        bodies: list[dict[str, object]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"result": {"points": []}})

        index = QdrantVectorIndex(client(handler), "c")
        assert await index.search([1.0], 5, ["v@1"], (ParagraphKind.BODY,)) == []
        assert bodies[0]["filter"] == {
            "must": [
                {"key": "version_id", "match": {"any": ["v@1"]}},
                {"key": "kind", "match": {"any": ["body"]}},
            ]
        }
        assert await index.search([1.0], 5, ["v@1"], ()) == []  # nothing eligible: no call
        assert await index.search([1.0], 5, [], (ParagraphKind.BODY,)) == []
        assert len(bodies) == 1

    async def test_http_errors_raise_backend_error(self) -> None:
        index = QdrantVectorIndex(client(lambda _r: httpx.Response(500)), "c")
        with pytest.raises(BackendError, match="HTTP 500"):
            await index.delete_versions(["v"])
        await index.delete_versions([])  # nothing to delete: no request
