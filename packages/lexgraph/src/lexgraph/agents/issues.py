"""Deterministic parts of issue-based research (research v2, LEX-006).

Bounds come from these constants, never from model output: how many issues are researched,
how many follow-up passes run, how many queries a pass may add and how much evidence is
consolidated. Sufficiency, coverage and the quality review are computed here, not judged by
a model.
"""

from pydantic import BaseModel, Field

from lexgraph.agents.contracts import IssuePlan
from lexgraph.agents.verify import AssertionStatus, VerifiedAssertion
from lexgraph.common.ids import parse_evidence_id
from lexgraph.retrieval.types import RetrievalTrace

MAX_ISSUES = 5
MAX_QUERIES_PER_ISSUE = 4
MAX_PARALLEL = 3
FOLLOW_UP_PASSES = 2
MAX_EVIDENCE_PARAGRAPHS = 40
# An issue is sufficiently covered when this much distinct evidence was found for it.
SUFFICIENT_PASSAGES = 3
SUFFICIENT_DOCUMENTS = 2


class IssueState(BaseModel):
    index: int
    issue: str
    queries: list[str]  # every query tried for this issue, in order
    paragraph_ids: list[str] = Field(default_factory=list)  # distinct, in first-found order
    documents: list[str] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)  # degraded methods or failed branches
    sufficient: bool = False
    reason: str = ""
    exhausted: bool = False  # a follow-up pass found no new query to try


class IssueResearch(BaseModel):
    """The state after a pass; persisted by each research step, so every pass is resumable."""

    issues: list[IssueState]
    not_researched: list[str]  # planned issues beyond MAX_ISSUES: reported, not dropped
    passes: int
    skipped_reason: str | None = None
    trace: RetrievalTrace | None = None  # merged over every search of every pass


class ContraryFinding(BaseModel):
    issue: int
    paragraph_id: str
    document_id: str
    title: str


class ContrarySearch(BaseModel):
    """Candidates found only by contrary-authority queries: possible adverse authority,
    not verified as adverse."""

    queries: dict[int, list[str]]
    findings: list[ContraryFinding]
    failures: list[str]
    trace: RetrievalTrace | None = None  # merged over the contrary searches


def normalized(query: str) -> str:
    return " ".join(query.split()).casefold()


def plan_issues(plan: IssuePlan) -> IssueResearch:
    """The issues to research: the first MAX_ISSUES distinct issues, each searched with its
    own text plus its planned queries not already used by an earlier issue, at most
    MAX_QUERIES_PER_ISSUE. Repeated and surplus issues are reported as not researched."""
    seen: set[str] = set()
    issues: list[IssueState] = []
    not_researched: list[str] = []
    for planned in plan.issues:
        if normalized(planned.issue) in seen:
            not_researched.append(f"{planned.issue} (repeats an earlier issue or query)")
            continue
        if len(issues) == MAX_ISSUES:
            not_researched.append(planned.issue)
            continue
        queries: list[str] = []
        for query in [planned.issue, *planned.queries]:
            if normalized(query) not in seen and len(queries) < MAX_QUERIES_PER_ISSUE:
                seen.add(normalized(query))
                queries.append(query)
        issues.append(IssueState(index=len(issues), issue=planned.issue, queries=queries))
    return IssueResearch(issues=issues, not_researched=not_researched, passes=0)


def add_found(state: IssueState, found: list[tuple[str, str]], failures: list[str]) -> None:
    """Record (paragraph id, document id) pairs found for an issue, keeping first order."""
    for paragraph_id, document_id in found:
        if paragraph_id not in state.paragraph_ids:
            state.paragraph_ids.append(paragraph_id)
        if document_id not in state.documents:
            state.documents.append(document_id)
    state.failures.extend(f for f in failures if f not in state.failures)


def assess(state: IssueState) -> None:
    """Deterministic sufficiency: enough distinct passages from enough documents."""
    passages, documents = len(state.paragraph_ids), len(state.documents)
    state.sufficient = passages >= SUFFICIENT_PASSAGES and documents >= SUFFICIENT_DOCUMENTS
    if state.sufficient:
        state.reason = f"{passages} passages from {documents} documents"
        return
    state.reason = (
        f"only {passages} passages from {documents} documents (needs {SUFFICIENT_PASSAGES} "
        f"from {SUFFICIENT_DOCUMENTS})"
    )
    if state.failures:
        state.reason += f"; degraded: {', '.join(state.failures)}"


def consolidate(research: IssueResearch, contrary: ContrarySearch) -> tuple[list[str], list[str]]:
    """Evidence for synthesis: issue passages taken round-robin (so every issue is
    represented), then contrary candidates, up to MAX_EVIDENCE_PARAGRAPHS. Returns (kept,
    omitted); nothing is dropped silently."""
    ordered: list[str] = []
    lists = [s.paragraph_ids for s in research.issues] + [
        [f.paragraph_id for f in contrary.findings]
    ]
    for rank in range(max((len(x) for x in lists), default=0)):
        for paragraphs in lists:
            if rank < len(paragraphs) and paragraphs[rank] not in ordered:
                ordered.append(paragraphs[rank])
    return ordered[:MAX_EVIDENCE_PARAGRAPHS], ordered[MAX_EVIDENCE_PARAGRAPHS:]


class IssueFindings(BaseModel):
    issue: int
    supported: int  # supported or partially supported assertions citing this issue's evidence


class QualityReview(BaseModel):
    findings: list[IssueFindings]
    flags: list[str]


def quality_review(
    research: IssueResearch,
    contrary: ContrarySearch,
    assertions: list[VerifiedAssertion],
    supported_counterarguments: int,
    recheck_flags: list[str],
) -> QualityReview:
    """Flags for the attorney, from exact rules. A flag is a prompt to look, not a verdict."""
    positive = (AssertionStatus.SUPPORTED, AssertionStatus.PARTIALLY_SUPPORTED)
    cited = [
        {parse_evidence_id(q.evidence_id).paragraph_id for q in a.support if q.passed}
        for a in assertions
        if a.status in positive
    ]
    findings = [
        IssueFindings(issue=s.index, supported=sum(1 for c in cited if c & set(s.paragraph_ids)))
        for s in research.issues
    ]
    flags = [f"Issue {f.issue + 1} has no supported finding." for f in findings if f.supported == 0]
    flags += [
        f"Issue {s.index + 1} remains insufficiently researched: {s.reason}."
        for s in research.issues
        if not s.sufficient
    ]
    if research.not_researched:
        flags.append(f"{len(research.not_researched)} planned issues were not researched (limit).")
    failed = sum(1 for a in assertions if a.status is AssertionStatus.INTEGRITY_FAILURE)
    if failed:
        flags.append(
            f"{failed} assertions failed integrity checks (fabricated or altered support)."
        )
    if contrary.findings and supported_counterarguments == 0:
        flags.append(
            "Possible contrary authority was retrieved but no counterargument was supported: "
            "review the contrary candidates."
        )
    if contrary.failures:
        flags.append("The contrary-authority search was degraded.")
    flags += recheck_flags  # research v3: from agents.recheck
    return QualityReview(findings=findings, flags=flags)
