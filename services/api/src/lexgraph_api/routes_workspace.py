"""Attorney workspace (LEX-010): deterministic chat routing and the review inbox.

Routing only says which workflow a message asks for (or that the attorney must choose); it
starts nothing. Workflows are started by their own endpoints, which authorize and validate
the request as they always do."""

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from lexgraph.agents.routing import RouteDecision, route_message
from lexgraph.security.model import Permission
from lexgraph.workflows.inbox import MAX_INBOX, Inbox, awaiting_review
from lexgraph_api.deps import ActorDep, ContainerDep

router = APIRouter(prefix="/api", tags=["workspace"])


class RouteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=8000)


@router.post("/chat/route")
async def route_chat(body: RouteRequest, actor: ActorDep) -> RouteDecision:
    actor.require(Permission.RUN_WORKFLOW)
    return route_message(body.text)


@router.get("/inbox")
async def inbox(
    actor: ActorDep,
    services: ContainerDep,
    limit: Annotated[int, Query(ge=1, le=MAX_INBOX)] = 50,
) -> Inbox:
    return await awaiting_review(services.database, actor, limit)
