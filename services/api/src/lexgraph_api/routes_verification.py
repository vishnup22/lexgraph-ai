"""Deterministic verification of pasted text (LEX-007): every citation and quotation is
checked against the active corpus snapshot. No model is called, and the text is neither
stored nor logged (it may be privileged); only the results are returned."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from lexgraph.policy.uploads import admit_upload
from lexgraph.security.model import Permission
from lexgraph.verification.lookup import SnapshotDecisionLookup
from lexgraph.verification.text_check import MAX_TEXT_CHARS, check_text
from lexgraph_api.deps import ActorDep, ContainerDep

router = APIRouter(prefix="/api/verification", tags=["verification"])


class TextInput(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)


class CitationView(BaseModel):
    raw: str
    kind: str
    start: int
    end: int
    status: str
    acceptable: bool
    issues: list[str]


class QuotationView(BaseModel):
    quote: str
    start: int
    end: int
    status: str
    attributed_to: str | None
    match: str | None
    paragraph_id: str | None
    detail: str


class TextCheckView(BaseModel):
    snapshot_id: int
    citations: list[CitationView]
    quotations: list[QuotationView]
    quotations_not_checked: int
    unpaired_marks: int  # paragraphs whose quotation marks do not pair up
    note: str


NOTE = (
    "Deterministic check against the active corpus snapshot; no model was used. "
    "Existence and quotation fidelity are checked, not whether an authority supports the "
    "proposition it is cited for. An authority outside the corpus is unverified, not false."
)


@router.post("/check-text")
async def check_pasted_text(
    actor: ActorDep, services: ContainerDep, body: TextInput
) -> TextCheckView:
    actor.require(Permission.VIEW_MATTER)
    admit_upload(body.text)  # damaged text would give misleading "not found" results
    snapshot = await services.snapshots.active()
    if snapshot is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no active corpus snapshot")
    lookup = SnapshotDecisionLookup(services.database, snapshot.snapshot_id)
    result = await check_text(body.text, lookup, services.corpus.load_versions)
    return TextCheckView(
        snapshot_id=snapshot.snapshot_id,
        citations=[
            CitationView(
                raw=c.citation.raw,
                kind=c.citation.kind.value,
                start=c.citation.start,
                end=c.citation.end,
                status=c.status.value,
                acceptable=c.acceptable,
                issues=list(c.issues),
            )
            for c in result.citations
        ],
        quotations=[
            QuotationView(
                quote=q.quote,
                start=q.start,
                end=q.end,
                status=q.status.value,
                attributed_to=q.attributed_to,
                match=q.match.value if q.match else None,
                paragraph_id=q.paragraph_id,
                detail=q.detail,
            )
            for q in result.quotations
        ],
        quotations_not_checked=result.quotations_not_checked,
        unpaired_marks=result.unpaired_marks,
        note=NOTE,
    )
