"""Hierarchical document summaries (LEX-009): for one corpus decision, a one-sentence and a
short summary of every substantive paragraph, then a structured document summary (executive
summary, key facts, issues, arguments, holdings, outcome) whose every item cites the
paragraphs it rests on.

Safeguards, all deterministic:
* Summaries are derived text, stored in the run's own outputs, never in the corpus: the
  original paragraph is untouched and every summary links to it. Each carries the
  paragraph's text hash, the prompt version, the configured model and the label
  ``AI-generated, unreviewed``; the report waits at an attorney gate.
* The model may only use the ids it was given. Summaries of ids outside the batch, and
  document-summary items that cite no valid paragraph, are rejected and counted.
* Any quotation in a summary must appear verbatim (after whitespace and typographic
  normalization) in the cited original text, and its quotation marks must pair up;
  otherwise the summary is rejected. Two summaries for one paragraph reject both.
* Known limit: a summary that misdescribes its paragraph without quoting it cannot be
  caught deterministically; that is what the attorney review is for.
* Paragraphs too short to need a summary are read in full; paragraphs beyond the
  per-document limit, the remaining budget, or a failed batch are listed as not summarized,
  with the reason. A partial result says so.
"""

import json
import uuid
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from functools import partial
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.agents.orchestration import bounded
from lexgraph.agents.research import AgentServices
from lexgraph.common.errors import (
    AuthorizationError,
    BudgetExceededError,
    LexGraphError,
    RunCancelledError,
    UnknownEvidenceError,
)
from lexgraph.common.hashing import sha256_text
from lexgraph.common.quoting import quoted_passages
from lexgraph.common.text import normalize_for_matching
from lexgraph.documents.model import DocumentVersion, Paragraph, ParagraphKind
from lexgraph.gateway.prompts import EvidenceItem, RenderedPrompt, evidence_block
from lexgraph.persistence.database import Database
from lexgraph.workflows.model import ContextPackage, StepContext, StepSpec, WorkflowDefinition

LABEL = "AI-generated, unreviewed"
BATCH = 12  # paragraphs per model call
MAX_PARAGRAPHS = 600  # summarized per document; the rest are listed as not summarized
MIN_CHARS = 200  # shorter paragraphs are read in full
MAX_ID_CHARS = 200
Id = Annotated[str, Field(min_length=1, max_length=MAX_ID_CHARS)]
_FATAL = (AuthorizationError, RunCancelledError)


class SummaryInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version_id: str = Field(min_length=1, max_length=200)


class DraftParagraphSummary(BaseModel):
    paragraph_id: Id
    one_sentence: str = Field(min_length=1, max_length=400)
    short: str = Field(min_length=1, max_length=1500)


class DraftParagraphSummaries(BaseModel):
    summaries: list[DraftParagraphSummary] = Field(max_length=2 * BATCH)


class SummaryItem(BaseModel):
    text: str = Field(min_length=1, max_length=800)
    paragraph_ids: list[Id] = Field(max_length=10)


class DraftDocumentSummary(BaseModel):
    executive_summary: list[SummaryItem] = Field(max_length=5)
    key_facts: list[SummaryItem] = Field(max_length=10)
    issues: list[SummaryItem] = Field(max_length=10)
    arguments: list[SummaryItem] = Field(max_length=10)
    holdings: list[SummaryItem] = Field(max_length=10)
    outcome: list[SummaryItem] = Field(max_length=3)


SECTIONS = ("executive_summary", "key_facts", "issues", "arguments", "holdings", "outcome")


class ParagraphSummary(BaseModel):
    paragraph_id: str
    ordinal: int
    source_text_sha256: str  # the original paragraph this summary was made from
    one_sentence: str
    short: str


class NotSummarized(BaseModel):
    paragraph_id: str
    reason: str


class ParagraphPass(BaseModel):
    version_id: str
    title: str
    paragraphs_total: int
    summaries: list[ParagraphSummary]
    read_in_full: list[str]  # too short to need a summary
    not_summarized: list[NotSummarized]
    rejected: list[str]  # model output refused (unknown id, duplicate, unverified quotation)
    prompt_key: str | None
    model_id: str | None


class DocumentSummary(BaseModel):
    sections: dict[str, list[SummaryItem]]
    rejected_items: int  # items without a valid citation or with an unverified quotation
    prompt_key: str | None
    model_id: str | None
    skipped_reason: str | None = None
    originals_not_shown: int = 0  # short paragraphs beyond the limit, not shown to the model


class SummaryReport(BaseModel):
    version_id: str
    title: str
    label: str = LABEL
    paragraphs_total: int
    partial: bool
    partial_reasons: list[str]
    document: DocumentSummary
    paragraphs: list[ParagraphSummary]
    read_in_full: list[str]
    not_summarized: list[NotSummarized]
    rejected: list[str]
    disclaimer: str = (
        "AI-generated summaries, unreviewed. Read the original paragraphs before relying on"
        " any summary; summaries are not legal advice."
    )


def quotations_hold(text: str, sources: Sequence[str]) -> bool:
    """Every quoted passage in ``text`` appears verbatim in one of ``sources``. Text whose
    quotation marks do not pair up fails: its quotations cannot be checked."""
    passages = quoted_passages(text)
    if passages is None:
        return False
    originals = [normalize_for_matching(s).text for s in sources]
    wanted = [normalize_for_matching(p).text for p in passages]
    return all(any(q in o for o in originals) for q in wanted if q)


def _package(prompt: RenderedPrompt, items: Sequence[EvidenceItem]) -> ContextPackage:
    return ContextPackage(
        prompt_key=prompt.key,
        evidence_ids=tuple(i.evidence_id for i in items),
        content={
            "prompt_hash": prompt.content_hash,
            "rendered_sha256": sha256_text(prompt.system + prompt.user),
            "items": [{"id": i.evidence_id, "text_sha256": sha256_text(i.text)} for i in items],
        },
    )


class _Batch(BaseModel):
    summaries: list[ParagraphSummary]
    missing: list[NotSummarized]
    rejected: list[str]


def _accept(batch: Sequence[Paragraph], draft: DraftParagraphSummaries) -> _Batch:
    by_id = {p.paragraph_id: p for p in batch}
    # Two summaries for one paragraph are the clearest sign of a summary credited to the
    # wrong paragraph: every entry for that id is rejected, whatever the order.
    returned = Counter(item.paragraph_id for item in draft.summaries)
    kept: dict[str, ParagraphSummary] = {}
    rejected: list[str] = []
    for item in draft.summaries:
        source = by_id.get(item.paragraph_id)
        text = f"{item.one_sentence}\n{item.short}"
        duplicate = returned[item.paragraph_id] > 1
        if source is None or duplicate or not quotations_hold(text, [source.text]):
            rejected.append(item.paragraph_id)
            continue
        kept[item.paragraph_id] = ParagraphSummary(
            paragraph_id=source.paragraph_id,
            ordinal=source.ordinal,
            source_text_sha256=source.text_sha256,
            one_sentence=item.one_sentence.strip(),
            short=item.short.strip(),
        )
    missing = [
        NotSummarized(paragraph_id=p.paragraph_id, reason="no valid summary was returned")
        for p in batch
        if p.paragraph_id not in kept
    ]
    return _Batch(summaries=list(kept.values()), missing=missing, rejected=rejected)


def _skipped(batch: Sequence[Paragraph], reason: str) -> _Batch:
    missing = [NotSummarized(paragraph_id=p.paragraph_id, reason=reason) for p in batch]
    return _Batch(summaries=[], missing=missing, rejected=[])


def _select(version: DocumentVersion) -> tuple[list[Paragraph], list[str]]:
    """Paragraphs to summarize, and those read in full (headings and short paragraphs)."""
    substantive = [
        p
        for p in version.paragraphs
        if p.kind is not ParagraphKind.HEADING and len(p.text) >= MIN_CHARS
    ]
    chosen = {p.paragraph_id for p in substantive}
    return substantive, [p.paragraph_id for p in version.paragraphs if p.paragraph_id not in chosen]


class SummarySteps:
    def __init__(self, services: AgentServices) -> None:
        self._s = services
        self._gateway = services.gateway

    async def _version(self, ctx: StepContext) -> DocumentVersion:
        version_id = SummaryInput.model_validate(ctx.input).version_id
        await ctx.checkpoint()
        version = await self._s.corpus.load_version(version_id)
        if version is None:
            raise UnknownEvidenceError(f"unknown document version {version_id!r}")
        return version

    async def _summarize(self, ctx: StepContext, title: str, batch: Sequence[Paragraph]) -> _Batch:
        items = [EvidenceItem(evidence_id=p.paragraph_id, text=p.text) for p in batch]
        prompt = self._gateway.prompts.render(
            "paragraph_summarizer",
            {"title": json.dumps(title), "paragraphs": evidence_block(items)},
        )
        ctx.record(_package(prompt, items))
        try:
            await ctx.checkpoint()
            draft = await ctx.guarded(
                self._gateway.generate(prompt, DraftParagraphSummaries, ctx.budget)
            )
        except _FATAL:
            raise
        except BudgetExceededError:
            return _skipped(batch, "the model budget was exhausted")
        except LexGraphError as error:  # invalid output or model failure: this batch only
            return _skipped(batch, f"summarization failed ({type(error).__name__})")
        return _accept(batch, draft)

    async def paragraphs(self, ctx: StepContext) -> ParagraphPass:
        version = await self._version(ctx)
        substantive, read_in_full = _select(version)
        within, beyond = substantive[:MAX_PARAGRAPHS], substantive[MAX_PARAGRAPHS:]
        batches = [within[i : i + BATCH] for i in range(0, len(within), BATCH)]
        # Each batch may use every corrective retry, and the document summary keeps as many:
        # a retried batch can never spend the document summary's calls.
        attempts = self._gateway.attempts_per_call
        budget = ctx.budget
        remaining = budget.max_calls - budget.calls - budget.in_flight - attempts
        affordable = max(0, remaining // attempts)
        run, unaffordable = batches[:affordable], batches[affordable:]
        title = version.metadata.title
        results = await bounded([partial(self._summarize, ctx, title, b) for b in run])
        results += [_skipped(b, "the model budget was exhausted") for b in unaffordable]
        results.append(_skipped(beyond, f"beyond the {MAX_PARAGRAPHS}-paragraph limit"))
        template = self._gateway.prompts.get("paragraph_summarizer")
        return ParagraphPass(
            version_id=version.version_id,
            title=title,
            paragraphs_total=len(version.paragraphs),
            summaries=sorted((s for r in results for s in r.summaries), key=lambda s: s.ordinal),
            read_in_full=read_in_full,
            not_summarized=[m for r in results for m in r.missing],
            rejected=[x for r in results for x in r.rejected],
            prompt_key=template.key if run else None,
            model_id=self._gateway.model_id(template.role) if run else None,
        )

    async def document(self, ctx: StepContext) -> DocumentSummary:
        done = ctx.output("paragraphs", ParagraphPass)
        version = await self._version(ctx)
        texts = {p.paragraph_id: p.text for p in version.paragraphs}
        # Short paragraphs (often the operative order) are shown as original text.
        shown = [i for i in done.read_in_full if texts[i].strip()][:MAX_PARAGRAPHS]
        hidden = len([i for i in done.read_in_full if texts[i].strip()]) - len(shown)
        if not done.summaries and not shown:
            return _no_document("no paragraph summaries to build on")
        items = [EvidenceItem(evidence_id=s.paragraph_id, text=s.short) for s in done.summaries]
        originals = [EvidenceItem(evidence_id=i, text=texts[i]) for i in shown]
        prompt = self._gateway.prompts.render(
            "document_summarizer",
            {
                "title": json.dumps(done.title),
                "summaries": evidence_block(items),
                "originals": evidence_block(originals),
            },
        )
        ctx.record(_package(prompt, [*items, *originals]))
        try:
            draft = await ctx.guarded(
                self._gateway.generate(prompt, DraftDocumentSummary, ctx.budget)
            )
        except _FATAL:
            raise
        except BudgetExceededError:
            return _no_document("the model budget was exhausted")
        except LexGraphError as error:
            return _no_document(f"summarization failed ({type(error).__name__})")
        scope = {s.paragraph_id for s in done.summaries} | set(shown)
        sections, rejected = _cited(draft, texts, scope)
        return DocumentSummary(
            sections=sections,
            rejected_items=rejected,
            prompt_key=prompt.key,
            model_id=self._gateway.model_id(prompt.role),
            originals_not_shown=hidden,
        )

    async def report(self, ctx: StepContext) -> SummaryReport:
        done = ctx.output("paragraphs", ParagraphPass)
        document = ctx.output("document", DocumentSummary)
        reasons = sorted({m.reason for m in done.not_summarized})
        if done.rejected:
            reasons.append(f"{len(done.rejected)} paragraph summaries were rejected")
        if document.skipped_reason:
            reasons.append(f"no document summary: {document.skipped_reason}")
        if document.rejected_items:
            reasons.append(f"{document.rejected_items} document-summary items were rejected")
        if document.originals_not_shown:
            reasons.append(
                f"{document.originals_not_shown} short paragraphs were not shown to the"
                " document summary"
            )
        return SummaryReport(
            version_id=done.version_id,
            title=done.title,
            paragraphs_total=done.paragraphs_total,
            partial=bool(reasons),
            partial_reasons=reasons,
            document=document,
            paragraphs=done.summaries,
            read_in_full=done.read_in_full,
            not_summarized=done.not_summarized,
            rejected=done.rejected,
        )


def _no_document(reason: str) -> DocumentSummary:
    return DocumentSummary(
        sections={name: [] for name in SECTIONS},
        rejected_items=0,
        prompt_key=None,
        model_id=None,
        skipped_reason=reason,
    )


def _cited(
    draft: DraftDocumentSummary, texts: dict[str, str], scope: set[str]
) -> tuple[dict[str, list[SummaryItem]], int]:
    """Keep items whose citations are all in scope (at least one) and whose quotations are
    found in the cited original paragraphs; count the rest."""
    sections: dict[str, list[SummaryItem]] = {}
    rejected = 0
    for name in SECTIONS:
        kept = []
        for item in getattr(draft, name):
            cited = list(dict.fromkeys(item.paragraph_ids))
            valid = bool(cited) and all(c in scope for c in cited)
            if valid and quotations_hold(item.text, [texts[c] for c in cited]):
                kept.append(SummaryItem(text=item.text.strip(), paragraph_ids=cited))
            else:
                rejected += 1
        sections[name] = kept
    return sections, rejected


def summary_workflow(services: AgentServices) -> WorkflowDefinition:
    steps = SummarySteps(services)
    return WorkflowDefinition(
        workflow_type="document_summary",
        version=1,
        input_model=SummaryInput,
        steps=[
            StepSpec("paragraphs", steps.paragraphs),
            StepSpec("document", steps.document),
            StepSpec("report", steps.report, gate="attorney_review"),
        ],
    )


class StoredSummary(BaseModel):
    """The latest summary of a document in a matter, with its attorney review state."""

    run_id: uuid.UUID
    run_status: str
    review_status: str  # pending, approved, rejected or invalidated (the report's gate)
    created_at: datetime
    report: SummaryReport


async def latest_summary(
    database: Database, tenant_id: str, matter_id: uuid.UUID, version_id: str
) -> StoredSummary | None:
    """The matter's most recent summary run of ``version_id`` that produced a report. The
    caller authorizes the matter."""
    async with database.transaction() as conn:
        row = await (
            await conn.execute(
                "SELECT r.run_id, r.status, r.created_at, s.output, g.status AS gate_status"
                " FROM workflow_runs r"
                " JOIN workflow_steps s ON s.run_id = r.run_id AND s.step_name = 'report'"
                "  AND NOT s.superseded"
                " JOIN LATERAL (SELECT status FROM approval_gates WHERE run_id = r.run_id"
                "  ORDER BY created_at DESC LIMIT 1) g ON true"
                " WHERE r.tenant_id = %s AND r.matter_id = %s"
                "  AND r.workflow_type = 'document_summary' AND r.input->>'version_id' = %s"
                " ORDER BY r.created_at DESC LIMIT 1",
                (tenant_id, matter_id, version_id),
            )
        ).fetchone()
    if row is None:
        return None
    return StoredSummary(
        run_id=row["run_id"],
        run_status=row["status"],
        review_status=row["gate_status"],
        created_at=row["created_at"],
        report=SummaryReport.model_validate(row["output"]),
    )
