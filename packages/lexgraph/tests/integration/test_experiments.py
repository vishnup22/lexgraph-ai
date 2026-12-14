"""Research experiments E6-E8 through the real workflow engine (LEX-011).

MOCK model (``RuleBasedModel``, scripted) on SYNTHETIC decisions: these tests check that
runs, observations, scoring and labelling are wired correctly. The numbers measure the
script, not a model, and are never accuracy results.
"""

import asyncio
import uuid
from dataclasses import replace

import pytest

from lexgraph.agents.experiments import MATTER_MARKER, ResearchHarness, observe
from lexgraph.common.errors import AuthorizationError, PolicyViolationError
from lexgraph.evaluation.benchmark import Benchmark, BenchmarkHeader, ResearchCase, Split
from lexgraph.evaluation.research import Withheld, score_research
from lexgraph.evaluation.runner import EvaluationSettings, evaluate
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.security.model import Actor
from lexgraph.security.store import SecurityRepository
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.model import RunRequest, RunStatus
from lexgraph.workflows.store import WorkflowStore

from .test_agents import RuleBasedModel, build_services, setup

__all__ = ["setup"]  # the fixture, re-exported for pytest
pytestmark = pytest.mark.anyio
Setup = tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel]
QUESTION = "Must an agency document its evaluation?"


async def _harness(setup: Setup) -> ResearchHarness:
    engine, actor, _client_matter, snapshot_id, model = setup
    database = engine._store.database
    security = SecurityRepository(database)
    matter = await security.create_matter(actor, MATTER_MARKER + "synthetic")
    services = build_services(database, model)
    return ResearchHarness(engine, services, security, actor, matter, snapshot_id)


async def _relevant(setup: Setup) -> str:
    """The gold paragraph, found from the corpus text (never from the system's output)."""
    corpus = CorpusRepository(setup[0]._store.database)
    version = await corpus.load_version((await corpus.versions_for_docket("B-900010"))[0])
    assert version is not None
    return next(
        p.paragraph_id for p in version.paragraphs if "must be adequately documented" in p.text
    )


async def _benchmark(setup: Setup, traps: list[str]) -> Benchmark:
    case = ResearchCase(
        case_id="documented",
        split=Split.DEV,
        question=QUESTION,
        relevant={await _relevant(setup): 2},
        traps=traps,
    )
    header = BenchmarkHeader(
        name="t", version="1", is_synthetic=True, labelled_by="test", description="SYNTHETIC"
    )
    return Benchmark(header=header, sha256="0" * 64, cases=[case])


async def _score(setup: Setup, traps: list[str]) -> dict[str, dict[str, float | None]]:
    benchmark = await _benchmark(setup, traps)
    evidence = await (await _harness(setup)).run(benchmark)
    cases = benchmark.select(ResearchCase, allow_test=False)
    return {r.experiment: r.metrics for r in score_research(cases, evidence)}


async def test_a_fabricated_quotation_is_never_accepted_by_any_experiment(setup: Setup) -> None:
    """The script drafts one grounded assertion and one with a fabricated quotation (a trap):
    every experiment rejects the trap, because quotation integrity is deterministic."""
    metrics = await _score(setup, ["always entitled to deference"])
    for name in ("E6", "E7", "E8"):
        assert metrics[name]["trap_acceptance_rate"] == 0.0
        assert metrics[name]["evidence_recall"] == 1.0
        assert metrics[name]["accepted_per_case"] == 1.0


async def test_independent_verification_rejects_what_quotes_alone_accept(setup: Setup) -> None:
    """MOCK verifier says the verbatim quotation does not support the assertion. Quotation
    integrity alone (E6) accepts it; independent verification (E7, E8) does not. The "trap"
    here is a true statement, used only to observe the mechanism."""
    setup[4].verdicts = ["not_supported"]
    metrics = await _score(setup, ["evaluation must be documented"])
    assert metrics["E6"]["trap_acceptance_rate"] == 1.0
    assert metrics["E7"]["trap_acceptance_rate"] == 0.0
    assert metrics["E8"]["trap_acceptance_rate"] == 0.0
    assert metrics["E7"]["evidence_recall"] == 0.0


async def test_the_contrary_recheck_withholds_what_verification_accepted(setup: Setup) -> None:
    """MOCK verifier supports the assertion, then the contrary recheck cannot confirm it:
    E7 accepts it, the full system (E8) flags it for the attorney instead."""
    setup[4].contrary = {"queries": [{"issue": 0, "query": "best value tradeoff basis"}]}
    setup[4].verdicts = ["supported", "contradicted"]  # own evidence, then the recheck
    benchmark = await _benchmark(setup, [])
    evidence = await (await _harness(setup)).run(benchmark)
    seen = evidence.observations["documented"].by_experiment
    assert [a.accepted for a in seen["E7"]] == [True, False]
    assert [a.accepted for a in seen["E8"]] == [False, False]
    assert seen["E8"][0].withheld in (Withheld.CONTRADICTED, Withheld.NO_VERDICT)
    report = await evaluate(
        benchmark,
        None,
        EvaluationSettings(snapshot_id=setup[3], code_version="test"),
        evidence,
    )
    assert "MOCK models" in report.notice
    research = report.manifest.research
    assert research is not None
    assert research.models["evidence_verifier"] == "MOCK:mock-b"
    assert research.workflow_version == 3
    assert "synthesizer@2" in research.prompts
    assert research.retrieval["final_k"] == 8


async def test_a_run_that_fails_is_reported_not_scored(setup: Setup) -> None:
    async def revoke() -> None:
        raise AuthorizationError("MOCK: access revoked mid-run")

    setup[4].before = {"planner": revoke}
    benchmark = await _benchmark(setup, [])
    evidence = await (await _harness(setup)).run(benchmark)
    reason = evidence.observations["documented"].failed
    assert reason is not None
    results = score_research(benchmark.select(ResearchCase, allow_test=False), evidence)
    assert all(r.failed_cases == {"documented": reason} for r in results)
    assert all(r.metrics["evidence_recall"] is None for r in results)
    assert observe("x", "r", {}).failed == "no verify step"


async def test_only_the_evaluation_run_executes_and_nothing_is_left_behind(setup: Setup) -> None:
    """Review regression: the harness claimed the oldest queued run of any matter or tenant,
    spending its budget, and left its own gates in the inbox."""
    engine, actor, client_matter, snapshot_id, _model = setup
    waiting = await engine.start(
        actor,
        RunRequest(
            matter_id=client_matter,
            workflow_type="research",
            payload={"question": QUESTION},
            snapshot_id=snapshot_id,
        ),
    )
    evidence = await (await _harness(setup)).run(await _benchmark(setup, []))
    observed = evidence.observations["documented"]
    assert observed.failed is None
    assert (await engine.get_run(actor, waiting)).status is RunStatus.PENDING
    run_id = uuid.UUID(observed.run_id)
    assert (await engine.get_run(actor, run_id)).status is RunStatus.CANCELLED
    store = WorkflowStore(engine._store.database)
    assert [g["status"] for g in await store.gates(run_id)] == ["invalidated"]
    assert "report" in await store.outputs(run_id)  # the record stays


async def test_evaluation_never_runs_in_a_client_matter(setup: Setup) -> None:
    harness = replace(await _harness(setup), matter_id=setup[2])
    with pytest.raises(PolicyViolationError, match="EVALUATION"):
        await harness.run(await _benchmark(setup, []))
    foreign = replace(harness, matter_id=uuid.uuid4())
    with pytest.raises(PolicyViolationError, match="EVALUATION"):
        await foreign.run(await _benchmark(setup, []))


async def test_a_run_held_by_another_worker_is_bounded_and_cancelled(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another worker holds the run past the time limit: failed, and asked to stop."""
    engine, actor, *_ = setup

    async def held(_run_id: uuid.UUID | None = None) -> uuid.UUID | None:
        return None

    monkeypatch.setattr(engine, "run_next", held)
    monkeypatch.setattr("lexgraph.agents.experiments.POLL_SECONDS", 0.01)
    harness = replace(await _harness(setup), timeout_seconds=0.05)
    observed = (await harness.run(await _benchmark(setup, []))).observations["documented"]
    assert observed.failed == "run pending: did not reach its report in time"
    run = await engine.get_run(actor, uuid.UUID(observed.run_id))
    assert run.status is RunStatus.CANCELLED
    assert run.cancel_requested


async def test_a_context_change_during_the_evaluation_is_not_scored(setup: Setup) -> None:
    """The manifest records one context version; a run that saw another is not comparable."""
    harness = await _harness(setup)
    database = setup[0]._store.database

    async def change_context() -> None:
        async with database.transaction() as conn:
            await conn.execute(
                "UPDATE matters SET context_version = context_version + 1 WHERE matter_id = %s",
                (harness.matter_id,),
            )

    original = harness._setup

    async def stale() -> object:
        described = await original()
        await change_context()
        return described

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ResearchHarness, "_setup", lambda _self: stale())
        evidence = await harness.run(await _benchmark(setup, []))
    failed = evidence.observations["documented"].failed
    assert failed == "the evaluation matter's context changed during the evaluation"


async def test_a_slow_model_cannot_exceed_the_case_time_limit(setup: Setup) -> None:
    """LEX-012 review: the limit was only checked between whole executions of the run."""

    async def hang() -> None:
        await asyncio.sleep(60)

    engine, actor, *_rest, model = setup
    model.before = {"planner": hang}
    harness = replace(await _harness(setup), timeout_seconds=3.0)
    async with asyncio.timeout(20):
        evidence = await harness.run(await _benchmark(setup, []))
    observed = evidence.observations["documented"]
    assert observed.failed is not None
    assert "did not reach its report in time" in observed.failed
    run = await engine.get_run(actor, uuid.UUID(observed.run_id))
    assert run.cancel_requested
