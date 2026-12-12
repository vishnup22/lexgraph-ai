"""Interpretive ontology storage in PostgreSQL (LEX-003, ADR-0007).

* **Tenant-scoped.** Every read and write names the tenant; one firm's interpretations and
  reviews are invisible to another.
* **Snapshot-aware and PUBLIC-only.** An item is visible only if the version its evidence
  comes from is in the requested snapshot and is PUBLIC (the shared corpus).
* **Provisional until reviewed.** Items are stored ``unreviewed``; only an attorney can
  approve or reject one, and the decision must name the content hash the attorney saw.
  Content is immutable (database trigger); only the review changes.
* **Temporal applicability.** ``applies_from`` defaults to the decision date; an ``as_of``
  read returns only items applicable on that date.
"""

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from lexgraph.common.errors import ApprovalError, AuthorizationError
from lexgraph.common.ids import parse_evidence_id
from lexgraph.ontology.interpretation import Quote, ResolvedInterpretation
from lexgraph.ontology.schema import NodeType, RelationType, ReviewStatus
from lexgraph.persistence.corpus import SHARED_CORPUS_CLASSIFICATION
from lexgraph.persistence.database import Database
from lexgraph.security.model import Actor, Permission
from lexgraph.security.store import audit

_PUBLIC = int(SHARED_CORPUS_CLASSIFICATION)
MAX_ITEMS = 500


class OntologyItem(BaseModel):
    """One interpretive relation as shown to a reader. ``provisional`` is True unless an
    attorney approved it; provisional items must never be presented as established."""

    model_config = ConfigDict(frozen=True)

    edge_id: str
    relation: RelationType
    source_key: str
    source_type: NodeType
    source_label: str
    target_key: str
    target_type: NodeType
    target_label: str
    party: str | None
    document_id: str
    version_id: str
    evidence_ids: list[str]
    quotes: list[Quote]
    method: str
    model_id: str | None
    prompt_version: str | None
    applies_from: date | None
    applies_until: date | None
    review_status: ReviewStatus
    review_note: str | None
    reviewed_at: datetime | None
    content_sha256: str

    @property
    def provisional(self) -> bool:
        return self.review_status is not ReviewStatus.APPROVED


class ItemQuery(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str | None = None
    node_key: str | None = None  # items whose source or target is this node
    statuses: tuple[ReviewStatus, ...] = ()  # empty: every status
    as_of: date | None = None
    limit: int = Field(default=200, ge=1, le=MAX_ITEMS)
    offset: int = Field(default=0, ge=0)


class ItemPage(BaseModel):
    """One page of items. ``truncated``: more items match than were returned (never hidden)."""

    model_config = ConfigDict(frozen=True)

    items: list[OntologyItem]
    truncated: bool


class StoreResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    stored: list[str]  # newly stored, unreviewed
    existing: list[str]  # already stored (kept unchanged, with any review)


class ReviewDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    approve: bool
    subject_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field(min_length=1, max_length=4000)


_SELECT = (
    "SELECT e.*, v.document_id, coalesce(src.label, v.title) AS source_label,"
    " tgt.label AS target_label FROM ontology_edges e"
    " JOIN document_versions v ON v.version_id = e.version_id AND v.classification = %s"
    " JOIN snapshot_versions s ON s.version_id = e.version_id AND s.snapshot_id = %s"
    " JOIN ontology_nodes tgt ON tgt.tenant_id = e.tenant_id AND tgt.node_key = e.target_key"
    " LEFT JOIN ontology_nodes src ON src.tenant_id = e.tenant_id"
    "  AND src.node_key = e.source_key"
    " WHERE e.tenant_id = %s"
)


def _item(row: DictRow) -> OntologyItem:
    return OntologyItem(
        edge_id=row["edge_id"],
        relation=RelationType(row["relation"]),
        source_key=row["source_key"],
        source_type=NodeType(row["source_type"]),
        source_label=row["source_label"],
        target_key=row["target_key"],
        target_type=NodeType(row["target_type"]),
        target_label=row["target_label"],
        party=row["party"],
        document_id=row["document_id"],
        version_id=row["version_id"],
        evidence_ids=list(row["evidence_ids"]),
        quotes=[Quote.model_validate(q) for q in row["quotes"]],
        method=row["method"],
        model_id=row["model_id"],
        prompt_version=row["prompt_version"],
        applies_from=row["applies_from"],
        applies_until=row["applies_until"],
        review_status=ReviewStatus(row["review_status"]),
        review_note=row["review_note"],
        reviewed_at=row["reviewed_at"],
        content_sha256=row["content_sha256"],
    )


def _where(query: ItemQuery) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if query.document_id is not None:
        clauses.append("v.document_id = %s")
        params.append(query.document_id)
    if query.node_key is not None:
        clauses.append("(e.source_key = %s OR e.target_key = %s)")
        params += [query.node_key, query.node_key]
    if query.statuses:
        clauses.append("e.review_status = ANY(%s)")
        params.append([s.value for s in query.statuses])
    if query.as_of is not None:
        clauses.append(
            "(e.applies_from IS NULL OR e.applies_from <= %s)"
            " AND (e.applies_until IS NULL OR e.applies_until >= %s)"
        )
        params += [query.as_of, query.as_of]
    return "".join(f" AND {c}" for c in clauses), params


class OntologyRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def store(self, tenant_id: str, items: Sequence[ResolvedInterpretation]) -> StoreResult:
        """Store interpretations as unreviewed. An interpretation already stored (same
        identity) is kept unchanged with its review and reported as ``existing``."""
        stored: list[str] = []
        existing: list[str] = []
        async with self._db.transaction() as conn:
            for item in items:
                new = await _insert(conn, tenant_id, item)
                (stored if new else existing).append(item.identity)
        return StoreResult(stored=stored, existing=existing)

    async def items(self, tenant_id: str, snapshot_id: int, query: ItemQuery) -> ItemPage:
        where, params = _where(query)
        statement = (
            _SELECT + where + " ORDER BY v.document_id, e.relation, e.edge_id LIMIT %s OFFSET %s"
        )
        async with self._db.transaction() as conn:
            rows = await (
                await conn.execute(
                    statement,
                    [_PUBLIC, snapshot_id, tenant_id, *params, query.limit + 1, query.offset],
                )
            ).fetchall()
        return ItemPage(
            items=[_item(r) for r in rows[: query.limit]], truncated=len(rows) > query.limit
        )

    async def item(self, tenant_id: str, snapshot_id: int, edge_id: str) -> OntologyItem | None:
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    _SELECT + " AND e.edge_id = %s", [_PUBLIC, snapshot_id, tenant_id, edge_id]
                )
            ).fetchone()
        return _item(row) if row else None

    async def review(
        self, actor: Actor, snapshot_id: int, edge_id: str, decision: ReviewDecision
    ) -> OntologyItem:
        """An attorney's decision on one item, bound to the content hash they saw."""
        actor.require(Permission.APPROVE_OUTPUT)
        status = ReviewStatus.APPROVED if decision.approve else ReviewStatus.REJECTED
        async with self._db.transaction() as conn:
            row = await (
                await conn.execute(
                    _SELECT + " AND e.edge_id = %s FOR UPDATE OF e",
                    [_PUBLIC, snapshot_id, actor.tenant_id, edge_id],
                )
            ).fetchone()
            if row is None:  # other tenant, outside the snapshot, or not PUBLIC: no disclosure
                raise AuthorizationError("ontology item not found")
            if row["content_sha256"] != decision.subject_sha256:
                raise ApprovalError("the item changed since it was shown; review it again")
            if row["review_status"] == status:
                raise ApprovalError(f"the item is already {status.value}")
            await conn.execute(
                "UPDATE ontology_edges SET review_status = %s, reviewed_by = %s,"
                " reviewed_at = now(), review_note = %s WHERE tenant_id = %s AND edge_id = %s",
                (status.value, actor.user_id, decision.note, actor.tenant_id, edge_id),
            )
            detail = {"subject_sha256": decision.subject_sha256, "previous": row["review_status"]}
            await audit(conn, actor, f"ontology.{status.value}", edge_id, detail)
        updated = await self.item(actor.tenant_id, snapshot_id, edge_id)
        if updated is None:  # pragma: no cover - committed above in the same snapshot
            raise AuthorizationError("ontology item not found")
        return updated


async def _insert(
    conn: AsyncConnection[DictRow], tenant_id: str, item: ResolvedInterpretation
) -> bool:
    for node in item.nodes:
        await conn.execute(
            "INSERT INTO ontology_nodes (tenant_id, node_key, node_type, label, version_id)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (tenant_id, node.key, node.type.value, node.label, node.version_id),
        )
    edge, prov = item.edge, item.edge.provenance
    paragraphs = sorted({parse_evidence_id(e).paragraph_id for e in prov.evidence_ids})
    inserted = await conn.execute(
        "INSERT INTO ontology_edges (tenant_id, edge_id, source_key, source_type, relation,"
        " target_key, target_type, party, version_id, evidence_ids, paragraph_ids, quotes,"
        " method, extraction_run_id, model_id, prompt_version, applies_from, content_sha256)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT DO NOTHING",
        (
            tenant_id,
            item.identity,
            edge.source,
            edge.source_type.value,
            edge.relation.value,
            edge.target,
            edge.target_type.value,
            edge.party,
            item.version.version_id,
            list(prov.evidence_ids),
            paragraphs,
            Jsonb([q.model_dump() for q in item.quotes]),
            prov.method.value,
            uuid.UUID(prov.extraction_run_id) if prov.extraction_run_id else None,
            prov.model_id,
            prov.prompt_version,
            item.version.decision_date,
            item.content_sha256,
        ),
    )
    return inserted.rowcount == 1
