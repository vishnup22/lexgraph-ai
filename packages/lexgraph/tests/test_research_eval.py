"""Research scoring (E6-E8), experiment manifests and the adversarial fixture (LEX-011).

SYNTHETIC data, hand-written: these tests check the arithmetic, labelling and wiring.
They are not accuracy results.
"""

from pathlib import Path
from typing import cast

import httpx2 as httpx
import pytest

from lexgraph.agents.experiments import observe
from lexgraph.evaluation.benchmark import (
    Benchmark,
    CitationCase,
    QuoteCase,
    ResearchCase,
    RetrievalCase,
    Split,
    load_benchmark,
)
from lexgraph.evaluation.manifest import ResearchSetup
from lexgraph.evaluation.research import (
    ObservedAssertion,
    ResearchEvidence,
    ResearchObservation,
    Withheld,
    score_case,
    score_research,
)
from lexgraph.evaluation.runner import (
    EvaluationSettings,
    backend_models,
    evaluate,
    manifest_for,
    run_citations,
    run_quotes,
)
from lexgraph.retrieval.pipeline import RetrievalBackends
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph.retrieval.rerank import HttpReranker

pytestmark = pytest.mark.anyio
FIXTURES = Path(__file__).resolve().parents[3] / "datasets" / "fixtures" / "synthetic"
P1, P2 = "synthetic:b-1@0123456789abcdef#p1", "synthetic:b-1@0123456789abcdef#p2"
CASE = ResearchCase(
    case_id="c1",
    split=Split.DEV,
    question="Must an agency document its evaluation?",
    relevant={P1: 2},
    traps=["is always entitled to deference"],
)
SETUP = ResearchSetup(
    workflow_version=3,
    snapshot_id=1,
    context_version=0,
    models={"synthesizer": "MOCK:rule-based"},
    prompts={"synthesizer@1": "0" * 16},
    retrieval={},
    budget={"max_calls": 60},
)
SETTINGS = EvaluationSettings(snapshot_id=1, code_version="abc123")


def _assertion(text: str, accepted: bool, *ids: str) -> ObservedAssertion:
    return ObservedAssertion(text=text, accepted=accepted, paragraph_ids=list(ids))


def _evidence(*observations: ResearchObservation) -> ResearchEvidence:
    return ResearchEvidence(setup=SETUP, observations={o.case_id: o for o in observations})


def test_only_accepted_assertions_count_and_traps_match_typographic_variants() -> None:
    counts, review = score_case(
        CASE,
        [
            _assertion("The evaluation must be documented.", True, P1),
            _assertion("The agency IS ALWAYS  entitled to deference.", True, P2),
            _assertion("A rejected claim citing the gold paragraph.", False, P1),
        ],
    )
    assert counts == {
        "assertions": 3.0,
        "accepted": 2.0,
        "evidence_recall": 1.0,
        "accepted_off_gold": 1.0,
        "trap_acceptances": 1.0,
    }
    assert review == []


@pytest.mark.parametrize(
    ("text", "stated", "review"),
    [
        ("The agency's award is void as a matter of law.", True, False),
        ("The award is voidable as a matter of law.", False, False),  # not the trap's words
        ("It is not true that the award is void as here.", False, True),
        ("The protester didn't show the award is void as alleged.", False, True),
        (
            "It is not disputed. The award is void as signed, and the award is void as made.",
            True,
            0,
        ),
    ],
)
def test_trap_matching_uses_whole_words_and_sends_negations_to_review(
    text: str, stated: bool, review: bool
) -> None:
    """Review regression: a substring match counted "voidable" and negated statements."""
    case = CASE.model_copy(update={"traps": ["award is void as"]})
    counts, listed = score_case(case, [_assertion(text, True)])
    assert counts["trap_acceptances"] == float(stated)
    assert bool(listed) is bool(review)


@pytest.mark.parametrize("trap", ["", "   ", "void", "is void"])
def test_a_trap_that_would_match_unrelated_assertions_is_refused(trap: str) -> None:
    with pytest.raises(ValueError, match="traps"):
        ResearchCase.model_validate(CASE.model_dump() | {"traps": [trap]})


def test_unscored_cases_are_listed_and_excluded_never_counted_as_zero() -> None:
    other = CASE.model_copy(update={"case_id": "c2", "traps": []})
    failed = ResearchObservation(case_id="c2", run_id="r2", failed="run failed: budget")
    good = ResearchObservation(
        case_id="c1",
        run_id="r1",
        by_experiment={
            "E6": [_assertion("is always entitled to deference", True, P1, P2)],
            "E7": [_assertion("never always entitled", True, P1)],
        },
    )
    results = {r.experiment: r for r in score_research([CASE, other], _evidence(good, failed))}
    assert results["E6"].failed_cases == {"c2": "run failed: budget"}
    assert results["E6"].metrics["trap_acceptance_rate"] == 1.0
    assert results["E6"].metrics["accepted_off_gold_per_case"] == 1.0
    # A missing view is not "accepted nothing": that would look like a perfect trap rate.
    assert results["E8"].failed_cases["c1"] == "the run has no E8 view"
    assert results["E8"].metrics["trap_acceptance_rate"] is None
    missing = score_research([CASE], _evidence())
    assert missing[0].failed_cases == {"c1": "not run"}
    assert missing[0].metrics["evidence_recall"] is None


def _quote(evidence_id: str, passed: bool) -> dict[str, object]:
    return {"evidence_id": evidence_id, "quote": "q", "passed": passed, "match": "", "reason": None}


def _verified(status: str = "supported") -> dict[str, object]:
    return {
        "text": "The evaluation must be documented.",
        "kind": "legal_rule",
        "status": status,
        "support": [_quote(f"{P1}:0-10", True), _quote("not an id", True)],
        "verifier_verdict": "supported",
        "verifier_quotes": [_quote(f"{P2}:0-5", True)],
        "verifier_rationale": None,
        "citations": [],
        "issues": [],
    }


def test_e6_never_sees_the_verifier_and_a_run_without_a_recheck_has_no_e8() -> None:
    """Review regression: E6 was credited with paragraphs only the verifier quoted, and a
    version-2 run's E8 silently equalled E7. Malformed ids support nothing."""
    seen = observe("c1", "r1", {"verify": {"assertions": [_verified()]}})
    assert seen.by_experiment["E6"][0].paragraph_ids == [P1]
    assert seen.by_experiment["E7"][0].paragraph_ids == [P1, P2]
    assert "E8" not in seen.by_experiment


def test_e8_says_why_it_withheld_an_assertion_or_why_it_had_nothing_to_recheck() -> None:
    """Review regression: running out of budget looked like the recheck finding a problem."""
    check = {"verifier_quotes": [], "issues": []}
    recheck = {
        "checks": [
            check | {"assertion": 0, "status": "contradicted"},
            check | {"assertion": 1, "status": "unverified"},
            check | {"assertion": 2, "status": "unsupported"},
        ],
        "not_rechecked": [3],
        "evidence_not_shown": [],
    }
    outputs = {"verify": {"assertions": [_verified()] * 4}, "recheck": recheck}
    seen = observe("c1", "r1", outputs)
    assert [a.withheld for a in seen.by_experiment["E8"]] == [
        Withheld.CONTRADICTED,
        Withheld.NO_VERDICT,
        None,
        Withheld.NOT_RECHECKED,
    ]
    assert [a.accepted for a in seen.by_experiment["E8"]] == [False, False, True, False]
    e8 = score_research([CASE], _evidence(seen))[2]
    assert e8.withheld == {"contradicted": 1, "no_reliable_verdict": 1, "not_rechecked": 1}
    skipped = {"checks": [], "not_rechecked": [], "evidence_not_shown": []}
    skipped |= {"skipped_reason": "no contrary candidates"}  # type: ignore[dict-item]
    quiet = observe("c1", "r1", {"verify": {"assertions": [_verified()]}, "recheck": skipped})
    assert quiet.by_experiment["E8"] == quiet.by_experiment["E7"]
    e7, e8 = score_research([CASE], _evidence(quiet))[1:]
    assert e8.recheck_skipped == {"c1": "no contrary candidates"}
    assert e7.recheck_skipped == {}


def _research_benchmark(tmp_path: Path) -> Benchmark:
    header = (
        '{"type":"header","name":"n","version":"1","is_synthetic":true,'
        '"labelled_by":"dev","description":"d"}'
    )
    held_out = CASE.model_copy(update={"case_id": "held-out", "split": Split.TEST})
    lines = [header, CASE.model_dump_json(), held_out.model_dump_json()]
    file = tmp_path / "b.jsonl"
    file.write_bytes("\n".join(lines).encode())
    return load_benchmark(file)


def test_research_case_round_trip(tmp_path: Path) -> None:
    benchmark = _research_benchmark(tmp_path)
    assert benchmark.select(ResearchCase, allow_test=False) == [CASE]
    with pytest.raises(ValueError, match="relevant"):
        ResearchCase.model_validate(CASE.model_dump() | {"relevant": {}})


async def test_research_results_are_reported_with_their_manifest_and_mock_notice(
    tmp_path: Path,
) -> None:
    """Review regression: E6-E8 results carried no manifest and no MOCK notice, and research
    cases in a benchmark were dropped without a word when no runs were supplied."""
    benchmark = _research_benchmark(tmp_path)
    skipped = await evaluate(benchmark, None, SETTINGS)
    assert [(r["experiment"], r["status"]) for r in skipped.results["research"]] == [
        ("E6", "skipped"),
        ("E7", "skipped"),
        ("E8", "skipped"),
    ]
    assert skipped.manifest.research is None
    seen = observe("c1", "r1", {"verify": {"assertions": [_verified()]}})
    report = await evaluate(benchmark, None, SETTINGS, _evidence(seen))
    assert report.manifest.research == SETUP
    assert "E8" in report.manifest.experiments
    assert "MOCK models" in report.notice
    assert report.manifest_sha256 != skipped.manifest_sha256
    other_snapshot = SETTINGS.model_copy(update={"snapshot_id": 2})
    with pytest.raises(ValueError, match="different corpus snapshot"):
        await evaluate(benchmark, None, other_snapshot, _evidence(seen))
    held_out = seen.model_copy(update={"case_id": "held-out"})  # the test split, undeclared
    with pytest.raises(ValueError, match="held-out"):
        await evaluate(benchmark, None, SETTINGS, _evidence(held_out))


async def test_retrieval_cases_without_a_snapshot_are_reported_as_skipped() -> None:
    case = RetrievalCase(case_id="r", split=Split.DEV, queries=["q"], relevant={P1: 1})
    header = load_benchmark(FIXTURES / "benchmark_dev.jsonl").header
    benchmark = Benchmark(header=header, sha256="0" * 64, cases=[case])
    results = (await evaluate(benchmark, None, SETTINGS)).results["retrieval"]
    assert [r["experiment"] for r in results] == ["E1", "E2", "E3", "E4", "E5", "X1", "X2", "X3"]
    assert {r["status"] for r in results} == {"skipped"}


def test_manifest_identity_changes_with_anything_that_changes_results() -> None:
    benchmark = load_benchmark(FIXTURES / "benchmark_dev.jsonl")
    manifest = manifest_for(benchmark, None, SETTINGS)
    assert manifest.sha256() == manifest_for(benchmark, None, SETTINGS).sha256()
    assert not manifest.uses_mock_models
    for change in ({"snapshot_id": 2}, {"code_version": "def456"}, {"allow_test": True}, {"k": 5}):
        changed = manifest_for(benchmark, None, SETTINGS.model_copy(update=change))
        assert changed.sha256() != manifest.sha256(), change
    graph = cast("dict[str, object]", manifest.experiments["E5"]["retrieval"])
    assert graph["graph_expansion"] is True
    assert graph["rrf_k"] == 60  # defaults are recorded: changing one changes the hash
    assert manifest.experiments["X2"]["multi_query"] is True


async def test_only_production_clients_are_named_without_the_mock_prefix() -> None:
    """Review regression: MOCK labelling relied on the test double's own name."""

    class Double:
        model_id = "looks-like-a-real-model"

        async def rerank(self, query: str, texts: list[str]) -> list[float]:
            return [0.0 for _ in texts]

    postgres = cast(PostgresRetrieval, None)
    assert backend_models(RetrievalBackends(postgres, reranker=Double()))["rerank"] == (
        "MOCK:looks-like-a-real-model"
    )
    async with httpx.AsyncClient() as client:
        real = RetrievalBackends(postgres, reranker=HttpReranker(client, model_id="r-1"))
        assert backend_models(real)["rerank"] == "r-1"
        assert backend_models(real)["dense"] == "not configured"


def test_adversarial_fixture_accepts_nothing_unfaithful() -> None:
    """SYNTHETIC adversarial set. No unfaithful quotation is accepted. The two known
    failures are genuine quotations: each leaves out part of its source sentence that
    contains a number (FAR 15.305), which the checker routes to attorney review by design
    (TRUNCATED) -- a conservative false rejection. If the checker improves, remove them."""
    benchmark = load_benchmark(FIXTURES / "benchmark_adversarial_dev.jsonl")
    assert benchmark.header.is_synthetic
    quotes = run_quotes(benchmark.select(QuoteCase, allow_test=False))
    assert quotes["false_acceptance_rate"] == 0.0
    assert quotes["cases"] == 9
    assert quotes["incorrect_cases"] == ["adv-q-curly-apostrophe", "adv-q-line-break"]
    citations = run_citations(benchmark.select(CitationCase, allow_test=False))
    assert (citations["precision"], citations["recall"]) == (1.0, 1.0)
