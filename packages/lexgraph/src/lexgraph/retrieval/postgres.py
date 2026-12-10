"""PostgreSQL-backed retrieval: lexical full-text search, exact citation lookup, and passage
loading. Every query is restricted to one corpus snapshot; loading re-checks membership so
stale entries from derived indexes are dropped and counted, never served.
"""

from collections.abc import Sequence
from typing import Any

from psycopg import sql

from lexgraph.citations.extract import extract_citations
from lexgraph.citations.patterns import CitationKind
from lexgraph.documents.model import ParagraphKind
from lexgraph.persistence.corpus import SHARED_CORPUS_CLASSIFICATION
from lexgraph.persistence.database import Database
from lexgraph.retrieval.types import Hit, MetadataFilter, Passage, RetrievalMethod

_AUTHORITY_KINDS = frozenset(
    {
        CitationKind.GAO_DECISION,
        CitationKind.FAR,
        CitationKind.DFARS,
        CitationKind.CFR,
        CitationKind.USC,
        CitationKind.REPORTER,
    }
)


def _filter_sql(flt: MetadataFilter) -> tuple[sql.Composed, list[Any]]:
    clauses = [sql.SQL("p.kind = ANY(%s)")]
    params: list[Any] = [[k.value for k in flt.paragraph_kinds]]
    if flt.tribunals:
        clauses.append(sql.SQL("v.tribunal = ANY(%s)"))
        params.append(list(flt.tribunals))
    if flt.document_types:
        clauses.append(sql.SQL("v.document_type = ANY(%s)"))
        params.append(list(flt.document_types))
    if flt.decided_on_or_after:
        clauses.append(sql.SQL("v.decision_date >= %s"))
        params.append(flt.decided_on_or_after)
    if flt.decided_on_or_before:
        clauses.append(sql.SQL("v.decision_date <= %s"))
        params.append(flt.decided_on_or_before)
    return sql.SQL(" AND ").join(clauses), params


# Only shared-corpus (PUBLIC) versions are ever retrieved, whatever a snapshot contains.
_SNAPSHOT_JOIN = sql.SQL(
    " FROM paragraphs p JOIN document_versions v ON v.version_id = p.version_id"
    " AND v.classification = {classification}"
    " JOIN snapshot_versions s ON s.version_id = v.version_id AND s.snapshot_id = %s"
).format(classification=sql.Literal(int(SHARED_CORPUS_CLASSIFICATION)))


class PostgresRetrieval:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def lexical(self, query: str, snapshot_id: int, flt: MetadataFilter, k: int) -> list[Hit]:
        where, params = _filter_sql(flt)
        statement = sql.SQL(
            "SELECT p.paragraph_id, ts_rank_cd(p.search_vector, q) AS score{join},"
            " websearch_to_tsquery('english', %s) q"
            " WHERE p.search_vector @@ q AND {where}"
            " ORDER BY score DESC, p.paragraph_id LIMIT %s"
        ).format(join=_SNAPSHOT_JOIN, where=where)
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(statement, [snapshot_id, query, *params, k])
            ).fetchall()
        return [
            Hit(
                paragraph_id=r["paragraph_id"],
                method=RetrievalMethod.LEXICAL,
                rank=i,
                score=float(r["score"]),
            )
            for i, r in enumerate(rows, start=1)
        ]

    async def citation_lookup(
        self, query: str, snapshot_id: int, flt: MetadataFilter, k: int
    ) -> list[Hit]:
        """Paragraphs of a cited GAO decision, then paragraphs citing any cited authority."""
        keys = [c.key for c in extract_citations(query) if c.kind in _AUTHORITY_KINDS and c.key]
        if not keys:
            return []
        dockets = [key.split(":", 1)[1].upper() for key in keys if key.startswith("gao:")]
        where, params = _filter_sql(flt)
        statement = sql.SQL(
            "SELECT paragraph_id FROM ("
            " SELECT p.paragraph_id, 0 AS tier, p.ordinal AS pos, v.decision_date{join}"
            "  WHERE v.docket_numbers && %s::text[] AND {where}"
            " UNION ALL"
            " SELECT p.paragraph_id, 1 AS tier, c.ordinal AS pos, v.decision_date{join}"
            "  JOIN citations c ON c.paragraph_id = p.paragraph_id"
            "  WHERE c.citation_key = ANY(%s) AND {where}"
            ") hits GROUP BY paragraph_id"
            " ORDER BY min(tier), max(decision_date) DESC NULLS LAST, min(pos), paragraph_id"
            " LIMIT %s"
        ).format(join=_SNAPSHOT_JOIN, where=where)
        values = [snapshot_id, dockets, *params, snapshot_id, keys, *params, k]
        async with self._db.transaction() as conn:
            rows = await (await conn.execute(statement, values)).fetchall()
        return [
            Hit(
                paragraph_id=r["paragraph_id"],
                method=RetrievalMethod.CITATION,
                rank=i,
                score=1.0 / i,
            )
            for i, r in enumerate(rows, start=1)
        ]

    async def load_passages(
        self, paragraph_ids: Sequence[str], snapshot_id: int
    ) -> tuple[dict[str, Passage], int]:
        """Load passages that are in the snapshot; return them and the count of stale ids."""
        if not paragraph_ids:
            return {}, 0
        statement = sql.SQL(
            "SELECT p.paragraph_id, p.version_id, v.document_id, v.title, v.decision_date,"
            " p.kind, p.text{join} WHERE p.paragraph_id = ANY(%s)"
        ).format(join=_SNAPSHOT_JOIN)
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(statement, [snapshot_id, list(paragraph_ids)])
            ).fetchall()
        passages = {
            r["paragraph_id"]: Passage(
                paragraph_id=r["paragraph_id"],
                version_id=r["version_id"],
                document_id=r["document_id"],
                title=r["title"],
                decision_date=r["decision_date"],
                kind=ParagraphKind(r["kind"]),
                text=r["text"],
                fused_score=0.0,
                method_ranks={},
            )
            for r in rows
        }
        return passages, len(set(paragraph_ids) - passages.keys())
