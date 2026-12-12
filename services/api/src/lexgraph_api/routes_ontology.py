"""Interpretive ontology endpoints (LEX-003): read items, and attorney review of one item.

Items are the tenant's own interpretations of PUBLIC decisions in the active snapshot.
Every item carries its review status; unreviewed and rejected items are ``provisional`` and
must be shown as such. Extraction runs through the workflow API (``ontology_extraction``).
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from lexgraph.ontology.repository import (
    MAX_ITEMS,
    ItemQuery,
    OntologyItem,
    OntologyRepository,
    ReviewDecision,
)
from lexgraph.ontology.schema import ReviewStatus
from lexgraph.persistence.snapshots import Snapshot
from lexgraph.security.model import Permission
from lexgraph_api.deps import ActorDep, ContainerDep

router = APIRouter(prefix="/api/ontology", tags=["ontology"])


class ItemView(BaseModel):
    item: OntologyItem
    provisional: bool  # True unless an attorney approved it


class ItemList(BaseModel):
    snapshot_id: int
    items: list[ItemView]
    truncated: bool  # more items match: request the next page with ``offset``


async def _active(services: ContainerDep) -> Snapshot:
    snapshot = await services.snapshots.active()
    if snapshot is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no active corpus snapshot")
    return snapshot


class ItemFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str | None = Field(default=None, max_length=300)
    node_key: str | None = Field(default=None, max_length=400)
    review_status: list[ReviewStatus] = Field(default_factory=list, max_length=3)
    as_of: date | None = None
    limit: int = Field(default=200, ge=1, le=MAX_ITEMS)
    offset: int = Field(default=0, ge=0)


@router.get("/items")
async def items(
    actor: ActorDep, services: ContainerDep, filters: Annotated[ItemFilters, Query()]
) -> ItemList:
    actor.require(Permission.VIEW_MATTER)
    snapshot = await _active(services)
    query = ItemQuery(
        document_id=filters.document_id,
        node_key=filters.node_key,
        statuses=tuple(filters.review_status),
        as_of=filters.as_of,
        limit=filters.limit,
        offset=filters.offset,
    )
    found = await OntologyRepository(services.database).items(
        actor.tenant_id, snapshot.snapshot_id, query
    )
    return ItemList(
        snapshot_id=snapshot.snapshot_id,
        items=[ItemView(item=i, provisional=i.provisional) for i in found.items],
        truncated=found.truncated,
    )


@router.post("/items/{edge_id}/review")
async def review(
    actor: ActorDep, services: ContainerDep, edge_id: str, decision: ReviewDecision
) -> ItemView:
    snapshot = await _active(services)
    item = await OntologyRepository(services.database).review(
        actor, snapshot.snapshot_id, edge_id, decision
    )
    return ItemView(item=item, provisional=item.provisional)
