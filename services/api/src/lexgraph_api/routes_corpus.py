"""Corpus reading endpoints: legal reader, evidence resolution, search, ontology explorer.

The corpus is shared by every tenant and holds PUBLIC material only (enforced by the corpus
repository, retrieval and the graph neighbor view, which never return anything else);
reading it requires an authenticated user with the VIEW_MATTER permission. Original text is
returned exactly as stored.
"""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from lexgraph.common.errors import InvalidIdentifierError, UnknownEvidenceError
from lexgraph.common.ids import parse_evidence_id
from lexgraph.evidence.registry import EvidenceRegistry
from lexgraph.ingestion.citations import extract_version_citations
from lexgraph.ontology.schema import RelationType
from lexgraph.ontology.store import Direction
from lexgraph.retrieval.expansion import shared_neighbors
from lexgraph.retrieval.types import MetadataFilter, RetrievalTrace
from lexgraph.security.model import Permission
from lexgraph_api.deps import ActorDep, ContainerDep

router = APIRouter(prefix="/api", tags=["corpus"])


class CitationView(BaseModel):
    kind: str
    key: str | None
    raw: str
    start: int  # offset within the paragraph text
    end: int
    warnings: list[str]


class ParagraphView(BaseModel):
    paragraph_id: str
    ordinal: int
    kind: str
    text: str
    text_sha256: str  # lets a client confirm derived text (e.g. a summary) was made from it
    footnote_number: int | None
    citations: list[CitationView]


class DocumentView(BaseModel):
    document_id: str
    version_id: str
    title: str
    tribunal: str
    document_type: str
    decision_date: date | None
    docket_numbers: list[str]
    source_system: str
    source_url: str | None
    acquired_at: datetime
    license: str
    is_synthetic: bool
    paragraphs: list[ParagraphView]


@router.get("/documents/{version_id}")
async def read_document(version_id: str, actor: ActorDep, services: ContainerDep) -> DocumentView:
    actor.require(Permission.VIEW_MATTER)
    version = await services.corpus.load_version(version_id)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document version not found")
    by_paragraph: dict[str, list[CitationView]] = {}
    starts = {p.paragraph_id: p.start for p in version.paragraphs}
    for occurrence in extract_version_citations(version):
        c, offset = occurrence.citation, starts[occurrence.paragraph_id]
        by_paragraph.setdefault(occurrence.paragraph_id, []).append(
            CitationView(
                kind=c.kind.value,
                key=c.key,
                raw=c.raw,
                start=c.start - offset,
                end=c.end - offset,
                warnings=list(c.warnings),
            )
        )
    meta, prov = version.metadata, version.provenance
    return DocumentView(
        document_id=version.document_id,
        version_id=version.version_id,
        title=meta.title,
        tribunal=meta.tribunal,
        document_type=meta.document_type,
        decision_date=meta.decision_date,
        docket_numbers=list(meta.docket_numbers),
        source_system=prov.source_system,
        source_url=prov.source_url,
        acquired_at=prov.acquired_at,
        license=prov.license,
        is_synthetic=prov.is_synthetic,
        paragraphs=[
            ParagraphView(
                paragraph_id=p.paragraph_id,
                text_sha256=p.text_sha256,
                ordinal=p.ordinal,
                kind=p.kind.value,
                text=p.text,
                footnote_number=p.footnote_number,
                citations=by_paragraph.get(p.paragraph_id, []),
            )
            for p in version.paragraphs
        ],
    )


class EvidenceView(BaseModel):
    evidence_id: str
    document_id: str
    version_id: str
    paragraph_id: str
    text: str


@router.get("/evidence/{evidence_id:path}")
async def resolve_evidence(
    evidence_id: str, actor: ActorDep, services: ContainerDep
) -> EvidenceView:
    actor.require(Permission.VIEW_MATTER)
    try:
        parsed = parse_evidence_id(evidence_id)
        version = await services.corpus.load_version(parsed.version_id)
        if version is None:
            raise UnknownEvidenceError("unknown document version")
        registry = EvidenceRegistry()
        registry.add(version)
        span = registry.resolve(evidence_id)
    except (InvalidIdentifierError, UnknownEvidenceError) as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(error)) from error
    return EvidenceView(
        evidence_id=evidence_id,
        document_id=span.document_id,
        version_id=span.version_id,
        paragraph_id=span.paragraph_id,
        text=span.text,
    )


class SearchHit(BaseModel):
    paragraph_id: str
    version_id: str
    document_id: str
    title: str
    decision_date: date | None
    text: str
    start: int  # offsets of ``text`` in the version's original text
    end: int
    text_sha256: str
    fused_score: float
    methods: dict[str, int]


class SearchResult(BaseModel):
    snapshot_id: int
    hits: list[SearchHit]
    trace: RetrievalTrace


@router.get("/search")
async def search(
    actor: ActorDep,
    services: ContainerDep,
    q: Annotated[str, Query(min_length=2, max_length=1000)],
    tribunal: Annotated[str | None, Query(max_length=100)] = None,
) -> SearchResult:
    actor.require(Permission.VIEW_MATTER)
    snapshot = await services.snapshots.active()
    if snapshot is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no active corpus snapshot")
    flt = MetadataFilter(tribunals=(tribunal,) if tribunal else ())
    passages, trace = await services.search.retrieve(
        [q], snapshot.snapshot_id, flt, actor.tenant_id
    )
    hits = [
        SearchHit(
            paragraph_id=p.paragraph_id,
            version_id=p.version_id,
            document_id=p.document_id,
            title=p.title,
            decision_date=p.decision_date,
            text=p.text,
            start=p.start,
            end=p.end,
            text_sha256=p.text_sha256,
            fused_score=p.fused_score,
            methods={m.value: r for m, r in p.method_ranks.items()},
        )
        for p in passages
    ]
    return SearchResult(snapshot_id=snapshot.snapshot_id, hits=hits, trace=trace)


class NeighborView(BaseModel):
    key: str
    type: str
    label: str
    relation: RelationType
    direction: Direction
    method: str
    review_status: str
    evidence_ids: list[str]
    party: str | None


@router.get("/graph/neighbors", tags=["ontology"])
async def neighbors(
    actor: ActorDep,
    services: ContainerDep,
    key: Annotated[str, Query(max_length=400)],
    direction: Direction = Direction.OUT,
) -> list[NeighborView]:
    actor.require(Permission.VIEW_MATTER)
    if services.graph is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "graph store not configured")
    found = await shared_neighbors(services.graph, services.corpus, key, direction, limit=200)
    return [
        NeighborView(
            key=n.node.key,
            type=n.node.type.value,
            label=n.node.label,
            relation=n.relation,
            direction=n.direction,
            method=n.provenance.method.value,
            review_status=n.provenance.review_status.value,
            evidence_ids=list(n.provenance.evidence_ids),
            party=n.party,
        )
        for n in found
    ]
