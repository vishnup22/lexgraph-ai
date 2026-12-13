"""Matter context and conversations (LEX-004). Authorization is enforced by the core stores
on every call (tenant, matter membership, role); these handlers only translate HTTP."""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from lexgraph.agents.research import ResearchInput
from lexgraph.context.assembler import AssemblyRequest, assemble, detect_conflicts
from lexgraph.context.conversations import (
    Conversation,
    ConversationMessage,
    MessagePage,
    NewMessage,
)
from lexgraph.context.model import (
    AssembledContext,
    Conflict,
    ContextItem,
    ContextRole,
    Decision,
    NewItem,
)
from lexgraph.retrieval.types import MetadataFilter
from lexgraph.workflows.model import RunRequest
from lexgraph_api.deps import ActorDep, ContainerDep

router = APIRouter(prefix="/api", tags=["context"])
PREVIEW_TOKENS = 3000


class ContextView(BaseModel):
    context_version: int
    items: list[ContextItem]
    conflicts: list[Conflict]  # among the items approved at ``context_version``
    # The snapshot evidence was checked against (the active one); None: not checked.
    evidence_snapshot_id: int | None


class PreviewView(BaseModel):
    context: AssembledContext
    rendered: str  # exactly what the role's prompt would contain


class CreateConversation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)


class PostMessage(NewMessage):
    research: bool = False  # also start a research run on this question
    filters: MetadataFilter = MetadataFilter()
    # A run the attorney already started from this message (e.g. a document summary); it
    # must be in the conversation's matter.
    run_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_run(self) -> "PostMessage":
        if self.research and self.run_id is not None:
            raise ValueError("a message starts a research run or links a run, not both")
        return self


class PostedMessage(BaseModel):
    message: ConversationMessage
    run_id: uuid.UUID | None


async def _snapshot_versions(services: ContainerDep) -> tuple[int, set[str]]:
    snapshot = await services.snapshots.active()
    if snapshot is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no active corpus snapshot")
    return snapshot.snapshot_id, set(await services.snapshots.version_ids(snapshot.snapshot_id))


@router.get("/matters/{matter_id}/context")
async def matter_context(
    matter_id: uuid.UUID,
    actor: ActorDep,
    services: ContainerDep,
    at_version: Annotated[int | None, Query(ge=0)] = None,
) -> ContextView:
    version, items = await services.context.items(actor, matter_id, at_version)
    snapshot = await services.snapshots.active()
    versions = set(await services.snapshots.version_ids(snapshot.snapshot_id)) if snapshot else None
    return ContextView(
        context_version=version,
        items=items,
        conflicts=detect_conflicts(items, versions),
        evidence_snapshot_id=snapshot.snapshot_id if snapshot else None,
    )


@router.post("/matters/{matter_id}/context", status_code=status.HTTP_201_CREATED)
async def propose_item(
    matter_id: uuid.UUID, body: NewItem, actor: ActorDep, services: ContainerDep
) -> ContextItem:
    return await services.context.add_item(actor, matter_id, body)


@router.post("/context/{item_id}/decision")
async def decide_item(
    item_id: uuid.UUID, body: Decision, actor: ActorDep, services: ContainerDep
) -> ContextItem:
    return await services.context.decide(actor, item_id, body)


@router.get("/matters/{matter_id}/context/preview")
async def preview_context(
    matter_id: uuid.UUID,
    actor: ActorDep,
    services: ContainerDep,
    role: ContextRole,
    query: Annotated[str, Query(max_length=4000)] = "",
) -> PreviewView:
    """What a role would be shown now (without conversation history): for attorneys to
    check what shapes an answer before they ask."""
    version, items = await services.context.items(actor, matter_id)
    _snapshot, versions = await _snapshot_versions(services)
    request = AssemblyRequest(
        role=role, query=query, budget_tokens=PREVIEW_TOKENS, snapshot_versions=versions
    )
    assembled = assemble(request, version, items)
    return PreviewView(context=assembled, rendered=assembled.render())


@router.post("/matters/{matter_id}/conversations", status_code=status.HTTP_201_CREATED)
async def create_conversation(
    matter_id: uuid.UUID, body: CreateConversation, actor: ActorDep, services: ContainerDep
) -> Conversation:
    return await services.conversations.create(actor, matter_id, body.title)


@router.get("/matters/{matter_id}/conversations")
async def list_conversations(
    matter_id: uuid.UUID, actor: ActorDep, services: ContainerDep
) -> list[Conversation]:
    return await services.conversations.for_matter(actor, matter_id)


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(
    conversation_id: uuid.UUID,
    actor: ActorDep,
    services: ContainerDep,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> MessagePage:
    return await services.conversations.messages(actor, conversation_id, before)


@router.post("/conversations/{conversation_id}/messages", status_code=status.HTTP_201_CREATED)
async def post_message(
    conversation_id: uuid.UUID, body: PostMessage, actor: ActorDep, services: ContainerDep
) -> PostedMessage:
    """Record the attorney's message; with ``research``, first start a research run on it
    (a follow-up: the run is shown this conversation's earlier questions)."""
    message = NewMessage(text=body.text, in_reply_to=body.in_reply_to)
    # Validate everything before a run is started on the message's behalf.
    conversation = await services.conversations.check_message(actor, conversation_id, message)
    run_id = (
        await _start_research(services, actor, conversation, body) if body.research else body.run_id
    )
    recorded = await services.conversations.add_message(actor, conversation_id, message, run_id)
    return PostedMessage(message=recorded, run_id=run_id)


async def _start_research(
    services: ContainerDep, actor: ActorDep, conversation: Conversation, body: PostMessage
) -> uuid.UUID:
    if services.engine is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "model gateway not configured")
    snapshot_id, _versions = await _snapshot_versions(services)
    try:
        payload = ResearchInput(
            question=body.text, filters=body.filters, conversation_id=conversation.conversation_id
        )
    except ValidationError as error:
        detail = error.errors(include_url=False, include_context=False, include_input=False)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail) from error
    request = RunRequest(
        matter_id=conversation.matter_id,
        workflow_type="research",
        payload=payload.model_dump(mode="json"),
        snapshot_id=snapshot_id,
    )
    return await services.engine.start(actor, request)
