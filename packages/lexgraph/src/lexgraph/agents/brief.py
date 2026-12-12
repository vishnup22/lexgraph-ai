"""Brief verification workflow: extract assertions from an uploaded document, then check
each one against the corpus: extract -> verify -> report (gate).

The upload is untrusted. The uploader must declare its classification (there is no
default: an unlabelled upload is refused, never assumed public). Policy is enforced when the
run is started, before the upload is persisted, and again before any model sees it. An
upload is never added to the corpus. Each step rebuilds the same content-addressed
version from the run input, so evidence ids stay stable across steps and resumes.
"""

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.agents.contracts import ExtractedAssertion, ExtractedAssertions
from lexgraph.agents.evidence import EvidenceSet, evidence_from_versions, load_evidence
from lexgraph.agents.research import DISCLAIMER, AgentServices, coverage_note, status_counts
from lexgraph.agents.verify import AssertionVerifier, Claim, VerifiedAssertion
from lexgraph.common.hashing import sha256_text
from lexgraph.documents.builder import SourceDocument, build_document_version
from lexgraph.documents.model import DataClassification, DocumentMetadata, Provenance
from lexgraph.policy.classification import ClassificationPolicy, DataOperation
from lexgraph.retrieval.types import MetadataFilter, SearchCoverage
from lexgraph.verification.lookup import SnapshotDecisionLookup
from lexgraph.verification.quotes import verify_quotation
from lexgraph.workflows.model import StepContext, StepSpec, WorkflowDefinition


class BriefInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=200, max_length=200_000)
    classification: DataClassification  # required: fail closed, never default to PUBLIC


class LocatedAssertion(BaseModel):
    assertion: ExtractedAssertion
    location_valid: bool
    wording: str  # how the assertion text matches its stated location in the upload


class Extraction(BaseModel):
    upload_version_id: str
    assertions: list[LocatedAssertion]


class BriefVerification(BaseModel):
    assertions: list[VerifiedAssertion]
    # Merged over the per-assertion searches (None: no assertion, so no search ran).
    coverage: SearchCoverage | None = None
    examined: int = 0  # passages supplied to the verifier, summed over assertions


class BriefReport(BaseModel):
    title: str
    snapshot_id: int
    coverage_note: str
    status_counts: dict[str, int]
    assertions: list[VerifiedAssertion]
    locations: list[LocatedAssertion]
    disclaimer: str = DISCLAIMER


def upload_evidence(brief: BriefInput) -> EvidenceSet:
    source = SourceDocument(
        source_key=f"upload-{sha256_text(brief.text)[:16]}",
        raw_text=brief.text,
        metadata=DocumentMetadata(
            title=brief.title, tribunal="n/a", jurisdiction="n/a", document_type="upload"
        ),
        provenance=Provenance(
            source_system="upload",
            source_url=None,
            acquired_at=datetime.now(UTC),
            acquisition_method="user-upload",
            license="user-supplied",
            raw_sha256=sha256_text(brief.text),
        ),
        classification=brief.classification,
    )
    version = build_document_version(source)
    return evidence_from_versions([version], [p.paragraph_id for p in version.paragraphs])


class BriefSteps:
    def __init__(self, services: AgentServices, policy: ClassificationPolicy) -> None:
        self._s = services
        self._policy = policy

    def admit(self, brief: BaseModel) -> None:
        classification = BriefInput.model_validate(brief).classification
        self._policy.enforce(classification, DataOperation.MODEL_INFERENCE)

    def _upload(self, ctx: StepContext) -> tuple[BriefInput, EvidenceSet]:
        brief = BriefInput.model_validate(ctx.input)
        self.admit(brief)
        return brief, upload_evidence(brief)

    async def extract(self, ctx: StepContext) -> Extraction:
        _brief, upload = self._upload(ctx)
        if upload.omitted:
            raise ValueError(
                f"upload exceeds the evidence budget ({len(upload.omitted)} "
                "paragraphs would be omitted); split the document"
            )
        gateway = self._s.gateway
        prompt = gateway.prompts.render("assertion_extractor", {"document": upload.block()})
        ctx.record(upload.package(prompt, {"upload": "brief"}))
        await ctx.checkpoint()
        extracted = await gateway.generate(prompt, ExtractedAssertions, ctx.budget)
        located = []
        for item in extracted.assertions:
            check = upload.registry.check_references([item.location_evidence_id], upload.scope)
            wording = (
                verify_quotation(item.text, check.accepted[0].text).status.value
                if check.all_valid
                else "location_invalid"
            )
            located.append(
                LocatedAssertion(assertion=item, location_valid=check.all_valid, wording=wording)
            )
        version_id = upload.passages[0].paragraph_id.split("#")[0] if upload.passages else ""
        return Extraction(upload_version_id=version_id, assertions=located)

    async def verify(self, ctx: StepContext) -> BriefVerification:
        extraction = ctx.output("extract", Extraction)
        verifier = AssertionVerifier(
            self._s.gateway, SnapshotDecisionLookup(self._s.database, ctx.snapshot_id)
        )
        results: list[VerifiedAssertion] = []
        coverage: SearchCoverage | None = None
        returned: set[str] = set()
        documents: set[str] = set()
        examined: set[str] = set()
        for located in extraction.assertions:
            item = located.assertion
            query = " ".join([item.text, *item.cited_authorities])
            await ctx.checkpoint()
            passages, trace = await self._s.retrieval.retrieve(
                [query], ctx.snapshot_id, MetadataFilter(), ctx.tenant_id
            )
            coverage = _merge(coverage, trace.coverage)
            returned |= {p.paragraph_id for p in passages}
            documents |= {p.document_id for p in passages}
            await ctx.checkpoint()
            evidence = await load_evidence(self._s.corpus, [p.paragraph_id for p in passages])
            examined |= evidence.scope
            text = "\n".join([item.text, *item.cited_authorities])
            claim = Claim(text=text, kind=item.kind.value)
            results.append(await verifier.assess(ctx, claim, evidence))
        if coverage is not None:  # distinct over the whole brief, not summed per assertion
            coverage.returned_passages = len(returned)
            coverage.returned_documents = len(documents)
        return BriefVerification(assertions=results, coverage=coverage, examined=len(examined))

    async def report(self, ctx: StepContext) -> BriefReport:
        verification = ctx.output("verify", BriefVerification)
        assertions = verification.assertions
        note = coverage_note(ctx.snapshot_id, verification.coverage, verification.examined)
        return BriefReport(
            title=BriefInput.model_validate(ctx.input).title,
            snapshot_id=ctx.snapshot_id,
            coverage_note=note,
            status_counts=status_counts(assertions),
            assertions=assertions,
            locations=ctx.output("extract", Extraction).assertions,
        )


def _merge(total: SearchCoverage | None, one: SearchCoverage) -> SearchCoverage:
    """Combine one search's coverage with the brief's (same snapshot and filter each time).
    Per-search counts are summed, and a limited graph scan in any search is kept; the
    returned counts are replaced by distinct totals by the caller."""
    if total is None:
        return one.model_copy()
    total.candidates += one.candidates
    total.filtered_hits_dropped += one.filtered_hits_dropped
    total.duplicates_merged += one.duplicates_merged
    total.hops_run = max(total.hops_run, one.hops_run)
    total.graph_scan_limited |= one.graph_scan_limited
    return total


def brief_workflow(services: AgentServices, policy: ClassificationPolicy) -> WorkflowDefinition:
    steps = BriefSteps(services, policy)
    return WorkflowDefinition(
        "brief_verification",
        1,
        BriefInput,
        [
            StepSpec("extract", steps.extract),
            StepSpec("verify", steps.verify),
            StepSpec("report", steps.report, gate="attorney_review"),
        ],
        admit=steps.admit,
    )
