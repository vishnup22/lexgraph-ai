"""PostgreSQL-backed retrieval: lexical full-text search, exact citation lookup, multi-hop
cited-authority search, eligibility and coverage queries, passage and context loading.

Every query is restricted to one corpus snapshot and to PUBLIC versions, and applies the
metadata filter in SQL before its LIMIT, so ineligible rows never consume the top-k.
Loading re-checks membership so stale entries from derived indexes are dropped and
counted, never served.
"""

from collections.abc import Sequence
from typing import Any

from psycopg import sql

from lexgraph.citations.extract import extract_citations
from lexgraph.citations.patterns import CitationKind
from lexgraph.documents.model import ParagraphKind
from lexgraph.persistence.corpus import SHARED_CORPUS_CLASSIFICATION
from lexgraph.persistence.database import Database
from lexgraph.retrieval.types import (
    ContextParagraph,
    Hit,
    MetadataFilter,
    Passage,
    RetrievalMethod,
)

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


def _filter_sql(flt: MetadataFilter, *, paragraphs: bool = True) -> tuple[sql.Composed, list[Any]]:
    """SQL for ``flt`` over ``v`` (versions) and, if ``paragraphs``, ``p`` (paragraphs)."""
    clauses: list[sql.Composable] = [sql.SQL("TRUE")]
    params: list[Any] = []
    if paragraphs:
        clauses.append(sql.SQL("p.kind = ANY(%s)"))
        params.append([k.value for k in flt.paragraph_kinds])
    if flt.tribunals:
        clauses.append(sql.SQL("v.tribunal = ANY(%s)"))
        params.append(list(flt.tribunals))
    if flt.jurisdictions:
        clauses.append(sql.SQL("v.jurisdiction = ANY(%s)"))
        params.append(list(flt.jurisdictions))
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

    async def cited_authority(
        self, seeds: Sequence[str], query: str, snapshot_id: int, flt: MetadataFilter, k: int
    ) -> list[Hit]:
        """One hop: paragraphs of the GAO decisions that ``seeds`` cite, matching ``query``."""
        if not seeds:
            return []
        where, params = _filter_sql(flt)
        statement = sql.SQL(
            "WITH cited AS (SELECT array_agg(DISTINCT upper(split_part(c.citation_key, ':', 2)))"
            " AS dockets FROM citations c WHERE c.paragraph_id = ANY(%s)"
            " AND c.citation_key LIKE 'gao:%%')"
            " SELECT p.paragraph_id, ts_rank_cd(p.search_vector, q) AS score{join},"
            " websearch_to_tsquery('english', %s) q, cited"
            " WHERE v.docket_numbers && cited.dockets AND p.paragraph_id <> ALL(%s)"
            " AND p.search_vector @@ q AND {where}"
            " ORDER BY score DESC, p.paragraph_id LIMIT %s"
        ).format(join=_SNAPSHOT_JOIN, where=where)
        values = [list(seeds), snapshot_id, query, list(seeds), *params, k]
        async with self._db.transaction() as conn:
            rows = await (await conn.execute(statement, values)).fetchall()
        return [
            Hit(
                paragraph_id=r["paragraph_id"],
                method=RetrievalMethod.CITED_AUTHORITY,
                rank=i,
                score=float(r["score"]),
            )
            for i, r in enumerate(rows, start=1)
        ]

    async def ontology_hop(
        self, seeds: Sequence[str], tenant_id: str, snapshot_id: int, flt: MetadataFilter, k: int
    ) -> list[Hit]:
        """One hop through the tenant's *approved* interpretations: paragraphs evidencing
        approved items that address a legal issue which an approved item evidenced by a
        seed also addresses. Ranked by the number of shared issues. Unreviewed and rejected
        items are never followed (LEX-003)."""
        if not seeds:
            return []
        where, params = _filter_sql(flt)
        statement = sql.SQL(
            "WITH issues AS (SELECT DISTINCT a.target_key FROM ontology_edges a"
            " WHERE a.tenant_id = %s AND a.relation = 'ADDRESSES'"
            " AND a.review_status = 'approved' AND a.paragraph_ids && %s::text[]),"
            " related AS (SELECT unnest(b.paragraph_ids) AS pid, b.target_key"
            " FROM ontology_edges b JOIN issues i ON i.target_key = b.target_key"
            " WHERE b.tenant_id = %s AND b.relation = 'ADDRESSES'"
            " AND b.review_status = 'approved')"
            " SELECT p.paragraph_id, count(DISTINCT r.target_key) AS shared{join}"
            " JOIN related r ON r.pid = p.paragraph_id"
            " WHERE p.paragraph_id <> ALL(%s) AND {where}"
            " GROUP BY p.paragraph_id ORDER BY shared DESC, p.paragraph_id LIMIT %s"
        ).format(join=_SNAPSHOT_JOIN, where=where)
        values = [tenant_id, list(seeds), tenant_id, snapshot_id, list(seeds), *params, k]
        async with self._db.transaction() as conn:
            rows = await (await conn.execute(statement, values)).fetchall()
        return [
            Hit(
                paragraph_id=r["paragraph_id"],
                method=RetrievalMethod.ONTOLOGY,
                rank=i,
                score=float(r["shared"]),
            )
            for i, r in enumerate(rows, start=1)
        ]

    async def scope(self, snapshot_id: int, flt: MetadataFilter) -> tuple[list[str], int]:
        """Versions the filter admits in the snapshot, and the snapshot's PUBLIC version
        count (paragraph kinds are not a version property and are applied per paragraph)."""
        where, params = _filter_sql(flt, paragraphs=False)
        statement = sql.SQL(
            "SELECT v.version_id, ({where}) AS eligible FROM document_versions v"
            " JOIN snapshot_versions s ON s.version_id = v.version_id AND s.snapshot_id = %s"
            " WHERE v.classification = {classification} ORDER BY v.version_id"
        ).format(where=where, classification=sql.Literal(int(SHARED_CORPUS_CLASSIFICATION)))
        async with self._db.transaction() as conn:
            rows = await (await conn.execute(statement, [*params, snapshot_id])).fetchall()
        return [r["version_id"] for r in rows if r["eligible"]], len(rows)

    async def eligible_paragraphs(
        self, paragraph_ids: Sequence[str], snapshot_id: int, flt: MetadataFilter
    ) -> set[str]:
        """The given paragraphs that are in the snapshot, PUBLIC and admitted by ``flt``."""
        if not paragraph_ids:
            return set()
        where, params = _filter_sql(flt)
        statement = sql.SQL(
            "SELECT p.paragraph_id{join} WHERE p.paragraph_id = ANY(%s) AND {where}"
        ).format(join=_SNAPSHOT_JOIN, where=where)
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(statement, [snapshot_id, list(paragraph_ids), *params])
            ).fetchall()
        return {r["paragraph_id"] for r in rows}

    async def load_passages(
        self, paragraph_ids: Sequence[str], snapshot_id: int
    ) -> tuple[dict[str, Passage], int]:
        """Load passages that are in the snapshot; return them and the count of stale ids."""
        if not paragraph_ids:
            return {}, 0
        statement = sql.SQL(
            "SELECT p.paragraph_id, p.version_id, v.document_id, v.title, v.decision_date,"
            " v.tribunal, v.jurisdiction, v.document_type, p.kind, p.text, p.ordinal,"
            " p.start_offset, p.end_offset, p.text_sha256{join} WHERE p.paragraph_id = ANY(%s)"
        ).format(join=_SNAPSHOT_JOIN)
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(statement, [snapshot_id, list(paragraph_ids)])
            ).fetchall()
        passages = {r["paragraph_id"]: _passage(r) for r in rows}
        return passages, len(set(paragraph_ids) - passages.keys())

    async def surrounding(
        self, passages: Sequence[Passage], window: int, snapshot_id: int
    ) -> dict[str, list[ContextParagraph]]:
        """Up to ``window`` paragraphs before and after each passage, in document order."""
        if not passages or window < 1:
            return {}
        statement = sql.SQL(
            "SELECT t.paragraph_id AS hit, p.paragraph_id, p.ordinal, p.kind, p.start_offset,"
            " p.end_offset, p.text{join}"
            " JOIN unnest(%s::text[], %s::text[], %s::int[]) AS t(paragraph_id, version_id,"
            " ordinal) ON p.version_id = t.version_id AND p.paragraph_id <> t.paragraph_id"
            " AND p.ordinal BETWEEN t.ordinal - %s AND t.ordinal + %s"
            " ORDER BY t.paragraph_id, p.ordinal"
        ).format(join=_SNAPSHOT_JOIN)
        values = [
            snapshot_id,
            [p.paragraph_id for p in passages],
            [p.version_id for p in passages],
            [p.ordinal for p in passages],
            window,
            window,
        ]
        async with self._db.transaction() as conn:
            rows = await (await conn.execute(statement, values)).fetchall()
        context: dict[str, list[ContextParagraph]] = {}
        for r in rows:
            context.setdefault(r["hit"], []).append(
                ContextParagraph(
                    paragraph_id=r["paragraph_id"],
                    ordinal=r["ordinal"],
                    kind=ParagraphKind(r["kind"]),
                    start=r["start_offset"],
                    end=r["end_offset"],
                    text=r["text"],
                )
            )
        return context


def _passage(r: dict[str, Any]) -> Passage:
    return Passage(
        paragraph_id=r["paragraph_id"],
        version_id=r["version_id"],
        document_id=r["document_id"],
        title=r["title"],
        decision_date=r["decision_date"],
        kind=ParagraphKind(r["kind"]),
        text=r["text"],
        fused_score=0.0,
        method_ranks={},
        ordinal=r["ordinal"],
        start=r["start_offset"],
        end=r["end_offset"],
        text_sha256=r["text_sha256"],
        tribunal=r["tribunal"],
        jurisdiction=r["jurisdiction"],
        document_type=r["document_type"],
    )
