"""Attorney reviews (LEX-008): what can be reviewed in a run's report, the reviews made, and
new reviews. Authorization, hash binding and audit are enforced by ``ReviewService``."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from lexgraph.workflows.reviews import ReviewOutcome, ReviewRequest, ReviewTarget, ReviewView
from lexgraph_api.deps import ActorDep, ContainerDep

router = APIRouter(prefix="/api", tags=["reviews"])

Limit = Annotated[int, Query(ge=1, le=200)]


@router.get("/runs/{run_id}/review-targets")
async def review_targets(
    run_id: uuid.UUID, actor: ActorDep, services: ContainerDep
) -> list[ReviewTarget]:
    return await services.reviews.targets(actor, run_id)


@router.get("/runs/{run_id}/reviews")
async def run_reviews(
    run_id: uuid.UUID, actor: ActorDep, services: ContainerDep, limit: Limit = 100
) -> list[ReviewView]:
    return await services.reviews.for_run(actor, run_id, limit)


@router.get("/matters/{matter_id}/reviews")
async def matter_reviews(
    matter_id: uuid.UUID, actor: ActorDep, services: ContainerDep, limit: Limit = 100
) -> list[ReviewView]:
    return await services.reviews.for_matter(actor, matter_id, limit)


@router.post("/reviews", status_code=status.HTTP_201_CREATED)
async def submit_review(
    body: ReviewRequest, actor: ActorDep, services: ContainerDep
) -> ReviewOutcome:
    return await services.reviews.submit(actor, body)
