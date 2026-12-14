"""Ontology extraction workflow (LEX-003): extract -> store. Every stored item is provisional.

The extractor proposes interpretive relations for one PUBLIC decision in the run's snapshot,
in batches of paragraphs. Deterministic code then decides what may be stored:

* every quotation must verify against the exact evidence block it cites (``check_support``);
  an altered, truncated, fabricated or out-of-scope quotation rejects the relation;
* the relation must satisfy the ontology schema (types, party rules, evidence), and an
  ``INTERPRETS`` target must name exactly one regulation or statute citation.

Rejected proposals are reported with their reasons and never repaired. Stored items start
``unreviewed`` and are shown as provisional until an attorney approves them. A decision
longer than ``MAX_PARAGRAPHS``, or a batch whose paragraphs exceed the evidence size limit,
is processed partially: only paragraphs actually shown to the model count as examined, and
the output says PARTIAL. Proposals of the same interpretation (same source, relation, target
and party) from several batches become one item with their quotations merged.
"""

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.agents.contracts import OntologyExtraction, ProposedRelation
from lexgraph.agents.evidence import EvidenceSet, evidence_from_versions
from lexgraph.agents.research import AgentServices
from lexgraph.common.errors import LexGraphError
from lexgraph.documents.model import DocumentVersion, ParagraphKind
from lexgraph.ontology.interpretation import (
    ExtractionProvenance,
    Interpretation,
    InterpretationError,
    Quote,
    ResolvedInterpretation,
    SourceVersion,
    merge_quotes,
    resolve,
)
from lexgraph.ontology.repository import OntologyRepository
from lexgraph.ontology.schema import ExtractionMethod
from lexgraph.persistence.snapshots import SnapshotRepository
from lexgraph.verification.support import check_support
from lexgraph.workflows.model import StepContext, StepSpec, WorkflowDefinition

MAX_PARAGRAPHS = 120
BATCH = 15


class OntologyInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version_id: str = Field(min_length=1, max_length=300)


class RejectedProposal(BaseModel):
    relation: str
    target_label: str
    reason: str


class Candidates(BaseModel):
    accepted: list[ResolvedInterpretation]
    rejected: list[RejectedProposal]
    paragraphs_total: int
    paragraphs_examined: int

    @property
    def partial(self) -> bool:
        return self.paragraphs_examined < self.paragraphs_total


class StoredOntology(BaseModel):
    version_id: str
    edge_ids: list[str]  # every accepted interpretation, new or already stored
    already_stored: int  # accepted, but stored by an earlier run (kept with its review)
    rejected: int
    paragraphs_total: int
    paragraphs_examined: int
    partial: bool  # True: part of the decision was not examined (reported, never hidden)
    note: str


class OntologySteps:
    def __init__(self, services: AgentServices) -> None:
        self._s = services

    async def _version(self, ctx: StepContext, version_id: str) -> DocumentVersion:
        await ctx.checkpoint()
        in_snapshot = await SnapshotRepository(self._s.database).version_ids(ctx.snapshot_id)
        versions = await self._s.corpus.load_versions([version_id])  # PUBLIC only
        if version_id not in in_snapshot or not versions:
            raise LexGraphError("the version is not a shared-corpus version of this snapshot")
        return versions[0]

    async def extract(self, ctx: StepContext) -> Candidates:
        request = OntologyInput.model_validate(ctx.input)
        version = await self._version(ctx, request.version_id)
        source = SourceVersion(
            version_id=version.version_id,
            document_id=version.document_id,
            decision_date=version.metadata.decision_date,
        )
        paragraphs = [
            p.paragraph_id for p in version.paragraphs if p.kind is not ParagraphKind.HEADING
        ]
        selected = paragraphs[:MAX_PARAGRAPHS]
        # One entry per interpretation identity; quotations from every batch are merged.
        found: dict[str, tuple[Interpretation, ExtractionProvenance]] = {}
        rejected: list[RejectedProposal] = []
        examined: set[str] = set()
        for start in range(0, len(selected), BATCH):
            evidence = evidence_from_versions([version], selected[start : start + BATCH])
            examined |= evidence.scope  # over-budget paragraphs are omitted: not examined
            if not evidence.passages:
                continue
            proposals, provenance = await self._propose(ctx, version, evidence)
            for proposal in proposals:
                outcome = _validate(proposal, evidence, source, provenance)
                if isinstance(outcome, RejectedProposal):
                    rejected.append(outcome)
                    continue
                item, resolved = outcome
                earlier = found.get(resolved.identity)
                found[resolved.identity] = (
                    (merge_quotes(earlier[0], item), earlier[1]) if earlier else (item, provenance)
                )
        now = datetime.now(UTC)
        return Candidates(
            accepted=[resolve(item, source, prov, now) for item, prov in found.values()],
            rejected=rejected,
            paragraphs_total=len(paragraphs),
            paragraphs_examined=len(examined),
        )

    async def _propose(
        self, ctx: StepContext, version: DocumentVersion, evidence: EvidenceSet
    ) -> tuple[list[ProposedRelation], ExtractionProvenance]:
        gateway = self._s.gateway
        prompt = gateway.prompts.render(
            "ontology_extractor", {"title": version.metadata.title, "evidence": evidence.block()}
        )
        ctx.record(evidence.package(prompt, {"version_id": version.version_id}))
        await ctx.checkpoint()
        result = await ctx.guarded(gateway.generate(prompt, OntologyExtraction, ctx.budget))
        provenance = ExtractionProvenance(
            method=ExtractionMethod.MACHINE_EXTRACTED,
            run_id=ctx.run_id,
            model_id=ctx.budget.records[-1].model_id,
            prompt_version=prompt.key,
        )
        return result.relations, provenance

    async def store(self, ctx: StepContext) -> StoredOntology:
        candidates = ctx.output("extract", Candidates)
        request = OntologyInput.model_validate(ctx.input)
        await ctx.checkpoint()
        result = await OntologyRepository(self._s.database).store(
            ctx.tenant_id, candidates.accepted
        )
        edge_ids = [c.identity for c in candidates.accepted]
        note = (
            f"{len(result.stored)} relations stored for attorney review (provisional,"
            f" unreviewed); {len(result.existing)} already stored;"
            f" {len(candidates.rejected)} proposals rejected by deterministic checks."
        )
        if candidates.partial:
            note += (
                f" PARTIAL: only {candidates.paragraphs_examined} of"
                f" {candidates.paragraphs_total} paragraphs were examined."
            )
        return StoredOntology(
            version_id=request.version_id,
            edge_ids=edge_ids,
            already_stored=len(result.existing),
            rejected=len(candidates.rejected),
            paragraphs_total=candidates.paragraphs_total,
            paragraphs_examined=candidates.paragraphs_examined,
            partial=candidates.partial,
            note=note,
        )


def _validate(
    proposal: ProposedRelation,
    evidence: EvidenceSet,
    source: SourceVersion,
    provenance: ExtractionProvenance,
) -> tuple[Interpretation, ResolvedInterpretation] | RejectedProposal:
    def rejected(reason: str) -> RejectedProposal:
        return RejectedProposal(
            relation=proposal.relation.value, target_label=proposal.target_label, reason=reason
        )

    checks = check_support(proposal.support, evidence.registry, evidence.scope)
    failed = [c for c in checks if not c.passed]
    if failed:
        first = failed[0]
        return rejected(
            f"quotation {first.match.status.value}: {first.reference_error or first.match.detail}"
        )
    item = Interpretation(
        relation=proposal.relation,
        source_type=proposal.source_type,
        source_label=proposal.source_label,
        target_type=proposal.target_type,
        target_label=proposal.target_label,
        party=proposal.party,
        quotes=tuple(Quote(evidence_id=q.evidence_id, quote=q.quote) for q in proposal.support),
    )
    try:
        return item, resolve(item, source, provenance, datetime.now(UTC))
    except InterpretationError as error:
        return rejected(str(error))


def ontology_workflow(services: AgentServices) -> WorkflowDefinition:
    steps = OntologySteps(services)
    return WorkflowDefinition(
        "ontology_extraction",
        1,
        OntologyInput,
        [StepSpec("extract", steps.extract), StepSpec("store", steps.store)],
    )
