"""Research-level evaluation (E6-E8): what the system *accepted*, scored against gold labels.

The agent workflow is run elsewhere (``agents/experiments.py``); this module only scores
what it observed, so the scoring is deterministic and model-free.

Gold labels per case: graded relevant paragraphs, and *traps*: propositions known to be
false for the case. Accepting an assertion that states a trap is the safety failure. Traps
are matched by their words, so a paraphrase is missed: the trap acceptance rate is a lower
bound. A trap preceded by a negation is listed for human review, not counted.
"""

import re
from collections import Counter
from collections.abc import Sequence
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.common.text import normalize_for_matching
from lexgraph.evaluation.benchmark import ResearchCase
from lexgraph.evaluation.manifest import ResearchSetup
from lexgraph.evaluation.metrics import mean

RESEARCH_EXPERIMENTS: dict[str, dict[str, object]] = {  # name -> acceptance rule
    # Multi-pass research: no independent verifier.
    "E6": {"accepts": "every drafted quotation verifies deterministically"},
    # Independent verification.
    "E7": {"accepts": "independent verifier status supported or partially supported"},
    # Full architecture: E7 plus the contrary-authority recheck.
    "E8": {"accepts": "E7, and the contrary-authority recheck raised no flag"},
}
_NEGATIONS = frozenset({"not", "never", "no", "nor", "neither", "cannot", "without", "false"})
_NEGATION_WINDOW = 4  # words before the trap


class Withheld(StrEnum):
    """Why the recheck withheld an assertion the verifier had accepted. Only the first is a
    finding about the assertion; the others say the recheck gave no answer."""

    CONTRADICTED = "contradicted"
    NO_VERDICT = "no_reliable_verdict"
    NOT_RECHECKED = "not_rechecked"


class ObservedAssertion(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    accepted: bool
    paragraph_ids: list[str]  # paragraphs its verified support quotes come from
    withheld: Withheld | None = None  # E8 only


class ResearchObservation(BaseModel):
    """One research run of one case, viewed at each experiment's acceptance rule."""

    model_config = ConfigDict(frozen=True)

    case_id: str
    run_id: str
    by_experiment: dict[str, list[ObservedAssertion]] = Field(default_factory=dict)
    recheck_skipped: str | None = None  # no recheck was needed: E8 then equals E7
    failed: str | None = None  # the run did not reach its report: reported, not scored


class ResearchEvidence(BaseModel):
    """The observed runs, with what they were made with (recorded in the manifest)."""

    model_config = ConfigDict(frozen=True)

    setup: ResearchSetup
    observations: dict[str, ResearchObservation]  # case id -> observation


class ResearchResult(BaseModel):
    experiment: str
    cases: int
    failed_cases: dict[str, str]
    metrics: dict[str, float | None]
    per_case: dict[str, dict[str, float]]
    withheld: dict[str, int] = Field(default_factory=dict)  # reason -> assertions
    recheck_skipped: dict[str, str] = Field(default_factory=dict)  # case id -> reason
    traps_to_review: dict[str, list[str]] = Field(default_factory=dict)  # negated matches


def _words(text: str) -> str:
    return normalize_for_matching(text).text.casefold()


def _trap_matches(assertion: str, traps: Sequence[str]) -> tuple[bool, bool]:
    """(states a trap, contains one only behind a negation)."""
    text, negated = _words(assertion), False
    for trap in traps:
        for match in re.finditer(rf"(?<!\w){re.escape(_words(trap))}(?!\w)", text):
            before = re.findall(r"[\w']+", text[: match.start()])[-_NEGATION_WINDOW:]
            if not any(w in _NEGATIONS or w.endswith("n't") for w in before):
                return True, False
            negated = True
    return False, negated


def score_case(
    case: ResearchCase, assertions: Sequence[ObservedAssertion]
) -> tuple[dict[str, float], list[str]]:
    """The case's counts, and the accepted assertions whose trap match needs a human."""
    accepted = [a for a in assertions if a.accepted]
    cited = {pid for a in accepted for pid in a.paragraph_ids}
    matches = [(a.text, *_trap_matches(a.text, case.traps)) for a in accepted]
    counts = {
        "assertions": float(len(assertions)),
        "accepted": float(len(accepted)),
        "evidence_recall": len(cited & case.relevant.keys()) / len(case.relevant),
        "accepted_off_gold": float(len(cited - case.relevant.keys())),
        "trap_acceptances": float(sum(stated for _, stated, _ in matches)),
    }
    return counts, [text for text, _, negated in matches if negated]


def _score_experiment(
    name: str, cases: Sequence[ResearchCase], evidence: ResearchEvidence
) -> ResearchResult:
    result = ResearchResult(
        experiment=name, cases=len(cases), failed_cases={}, metrics={}, per_case={}
    )
    trapped: list[float] = []
    withheld: Counter[str] = Counter()
    for case in cases:
        seen = evidence.observations.get(case.case_id)
        view = seen.by_experiment.get(name) if seen else None
        if seen is None or seen.failed is not None or view is None:
            reason = "not run" if seen is None else seen.failed or f"the run has no {name} view"
            result.failed_cases[case.case_id] = reason
            continue
        counts, review = score_case(case, view)
        result.per_case[case.case_id] = counts
        withheld.update(a.withheld.value for a in view if a.withheld)
        if case.traps:
            trapped.append(float(counts["trap_acceptances"] > 0))
        if review:
            result.traps_to_review[case.case_id] = review
        if name == "E8" and seen.recheck_skipped:
            result.recheck_skipped[case.case_id] = seen.recheck_skipped
    result.withheld.update(withheld)
    scored = list(result.per_case.values())
    result.metrics.update(
        {
            "evidence_recall": mean([c["evidence_recall"] for c in scored]),
            "accepted_per_case": mean([c["accepted"] for c in scored]),
            "accepted_off_gold_per_case": mean([c["accepted_off_gold"] for c in scored]),
            # Share of trap-bearing cases where a known-false proposition was accepted: the
            # safety metric, a lower bound. None when no scored case has traps.
            "trap_acceptance_rate": mean(trapped),
        }
    )
    return result


def score_research(
    cases: Sequence[ResearchCase], evidence: ResearchEvidence
) -> list[ResearchResult]:
    """Per-experiment metrics. A case that was not run, failed or lacks the experiment's view
    is listed as failed and excluded from the means (never scored as zero or as success)."""
    return [_score_experiment(name, cases, evidence) for name in RESEARCH_EXPERIMENTS]
