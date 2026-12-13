"""Document intelligence (LEX-009): deterministic comparison of two corpus versions, and a
matter's latest AI-generated summary of a document. Summaries are derived text, returned
with their label and review state; the original text is served unchanged by the reader."""

import asyncio
import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status

from lexgraph.agents.summary import StoredSummary, latest_summary
from lexgraph.documents.compare import Comparison, compare_versions
from lexgraph.security.model import Permission
from lexgraph_api.deps import ActorDep, ContainerDep

router = APIRouter(prefix="/api", tags=["documents"])

VersionId = Annotated[str, Query(min_length=1, max_length=200)]


@router.get("/compare")
async def compare(
    left: VersionId, right: VersionId, actor: ActorDep, services: ContainerDep
) -> Comparison:
    actor.require(Permission.VIEW_MATTER)
    versions = [await services.corpus.load_version(v) for v in (left, right)]
    if versions[0] is None or versions[1] is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document version not found")
    try:
        # CPU-bound (difflib): off the event loop.
        return await asyncio.to_thread(compare_versions, versions[0], versions[1])
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error


@router.get("/matters/{matter_id}/summaries")
async def matter_summary(
    matter_id: uuid.UUID, version_id: VersionId, actor: ActorDep, services: ContainerDep
) -> StoredSummary:
    await services.security.require_matter(actor, matter_id, Permission.VIEW_MATTER)
    found = await latest_summary(services.database, actor.tenant_id, matter_id, version_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no summary of this document yet")
    return found
