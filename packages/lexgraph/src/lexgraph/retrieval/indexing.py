"""Building and reconciling the derived indexes (vector, graph) against a corpus snapshot.

PostgreSQL is the system of record; ``indexed_versions`` records which versions each index
holds and with which model. ``reconcile`` reports missing, model-mismatched and extra
versions; ``sync`` indexes what is missing or mismatched. Writes go to the index first and
are recorded afterwards, so a crash between the two is repaired by the next sync (upserts
are idempotent: point ids and edge ids are deterministic).
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from lexgraph.ingestion.citations import extract_version_citations
from lexgraph.ontology.deterministic import decision_graph
from lexgraph.ontology.store import GraphStore
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.persistence.database import Database
from lexgraph.retrieval.dense import EmbeddingClient, VectorIndex, VectorPoint

GRAPH_MODEL = "deterministic-graph@1"


class IndexName(StrEnum):
    VECTOR = "vector"
    GRAPH = "graph"


@dataclass(frozen=True, slots=True)
class IndexStatus:
    missing: list[str]
    model_mismatch: list[str]
    extra: list[str]

    @property
    def consistent(self) -> bool:
        return not (self.missing or self.model_mismatch)


@dataclass(slots=True)
class SyncReport:
    indexed: list[str] = field(default_factory=list)


class IndexState:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def reconcile(self, index: IndexName, model: str, snapshot_id: int) -> IndexStatus:
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT s.version_id, i.index_model FROM snapshot_versions s"
                    " LEFT JOIN indexed_versions i"
                    "  ON i.version_id = s.version_id AND i.index_name = %s"
                    " WHERE s.snapshot_id = %s ORDER BY s.version_id",
                    (index.value, snapshot_id),
                )
            ).fetchall()
            extra = await (
                await conn.execute(
                    "SELECT version_id FROM indexed_versions WHERE index_name = %s"
                    " AND version_id NOT IN"
                    "  (SELECT version_id FROM snapshot_versions WHERE snapshot_id = %s)"
                    " ORDER BY version_id",
                    (index.value, snapshot_id),
                )
            ).fetchall()
        return IndexStatus(
            missing=[r["version_id"] for r in rows if r["index_model"] is None],
            model_mismatch=[r["version_id"] for r in rows if r["index_model"] not in (None, model)],
            extra=[r["version_id"] for r in extra],
        )

    async def record(self, index: IndexName, version_id: str, model: str, count: int) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO indexed_versions (index_name, version_id, index_model, item_count)"
                " VALUES (%s, %s, %s, %s) ON CONFLICT (index_name, version_id) DO UPDATE"
                " SET index_model = EXCLUDED.index_model, item_count = EXCLUDED.item_count,"
                " indexed_at = now()",
                (index.value, version_id, model, count),
            )

    async def gao_resolution(self, snapshot_id: int) -> dict[str, str]:
        """Map ``gao:<docket>`` citation keys to document ids within the snapshot."""
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    "SELECT DISTINCT lower(d) AS docket, v.document_id FROM document_versions v"
                    " JOIN snapshot_versions s ON s.version_id = v.version_id"
                    " CROSS JOIN LATERAL unnest(v.docket_numbers) d WHERE s.snapshot_id = %s"
                    " ORDER BY 1, 2",
                    (snapshot_id,),
                )
            ).fetchall()
        mapping: dict[str, str] = {}
        for row in rows:
            mapping.setdefault(f"gao:{row['docket']}", row["document_id"])
        return mapping


class Indexer:
    def __init__(self, database: Database, corpus: CorpusRepository) -> None:
        self._state = IndexState(database)
        self._corpus = corpus

    @property
    def state(self) -> IndexState:
        return self._state

    async def sync_vectors(
        self, snapshot_id: int, embeddings: EmbeddingClient, vectors: VectorIndex
    ) -> SyncReport:
        status = await self._state.reconcile(IndexName.VECTOR, embeddings.model_id, snapshot_id)
        await vectors.ensure_collection(embeddings.dimensions)
        await vectors.delete_versions(status.model_mismatch)
        report = SyncReport()
        for version in await self._corpus.load_versions([*status.missing, *status.model_mismatch]):
            texts = [p.text for p in version.paragraphs]
            vecs = await embeddings.embed(texts)
            await vectors.upsert(
                [
                    VectorPoint(
                        paragraph_id=p.paragraph_id, version_id=version.version_id, vector=v
                    )
                    for p, v in zip(version.paragraphs, vecs, strict=True)
                ]
            )
            await self._state.record(
                IndexName.VECTOR, version.version_id, embeddings.model_id, len(vecs)
            )
            report.indexed.append(version.version_id)
        return report

    async def sync_graph(self, snapshot_id: int, graph: GraphStore) -> SyncReport:
        status = await self._state.reconcile(IndexName.GRAPH, GRAPH_MODEL, snapshot_id)
        resolution = await self._state.gao_resolution(snapshot_id)
        report = SyncReport()
        now = datetime.now(UTC)
        for version in await self._corpus.load_versions([*status.missing, *status.model_mismatch]):
            occurrences = extract_version_citations(version)
            nodes, edges = decision_graph(version, occurrences, resolution.get, now)
            await graph.replace_document_graph(version.document_id, nodes, edges)
            await self._state.record(IndexName.GRAPH, version.version_id, GRAPH_MODEL, len(edges))
            report.indexed.append(version.version_id)
        return report
