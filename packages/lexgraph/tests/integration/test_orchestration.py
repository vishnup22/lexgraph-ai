"""Research v2 (LEX-006) on live PostgreSQL with the MOCKED ``RuleBasedModel``: loop bounds
under adversarial planner output, resume after a failed pass, cancellation of an in-flight
call, budget exhaustion in parallel branches, a degraded branch, and v1 runs still resuming.
These test orchestration and its safeguards, not the quality of any model."""

import asyncio
import time
import uuid
from collections.abc import Sequence

import pytest

from lexgraph.agents.issues import FOLLOW_UP_PASSES, MAX_ISSUES, MAX_QUERIES_PER_ISSUE
from lexgraph.common.errors import AuthorizationError
from lexgraph.retrieval.pipeline import RetrievalPipeline
from lexgraph.retrieval.types import MetadataFilter, Passage, RetrievalMethod, RetrievalTrace
from lexgraph.security.model import Actor
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.model import BudgetLimits, RunRequest, RunStatus
from lexgraph.workflows.store import WorkflowStore

from .test_agents import RuleBasedModel, run_to_gate, setup

pytestmark = pytest.mark.anyio
Setup = tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel]
QUESTION = "Must an agency document its evaluation?"
NOTHING = "zebra quantum lighthouse"  # finds nothing in the synthetic corpus
__all__ = ["setup"]  # the fixture, re-exported for pytest


def _request(matter: uuid.UUID, snapshot_id: int, limits: BudgetLimits | None = None) -> RunRequest:
    return RunRequest(
        matter_id=matter,
        workflow_type="research",
        snapshot_id=snapshot_id,
        payload={"question": QUESTION},
        limits=limits,
    )


def _issue(text: str, *queries: str) -> dict[str, object]:
    return {"issue": text, "queries": list(queries) or [text]}


@pytest.fixture
def searches(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every retrieval call's queries (MOCK backends): a query containing "outage" finds
    nothing with the dense index down; "crash" raises (PostgreSQL unreachable)."""
    seen: list[list[str]] = []
    original = RetrievalPipeline.retrieve

    async def retrieve(
        self: RetrievalPipeline,
        queries: Sequence[str],
        snapshot_id: int,
        flt: MetadataFilter,
        tenant_id: str | None = None,
    ) -> tuple[list[Passage], RetrievalTrace]:
        seen.append(list(queries))
        if any("crash" in q for q in queries):
            raise RuntimeError("backend at 10.0.0.7 unavailable")
        if any("revoked" in q for q in queries):
            raise AuthorizationError("access revoked")  # must stop the run, not one branch
        passages, trace = await original(self, queries, snapshot_id, flt, tenant_id)
        if any("outage" in q for q in queries):
            trace.failures[RetrievalMethod.DENSE] = "unavailable"
            return [], trace
        return passages, trace

    monkeypatch.setattr(RetrievalPipeline, "retrieve", retrieve)
    return seen


async def test_adversarial_plans_are_bounded_by_configuration(
    setup: Setup, searches: list[list[str]]
) -> None:
    engine, actor, matter, snapshot_id, model = setup
    repeated = "evaluation documented record"
    model.plan = {
        "issues": [
            _issue(QUESTION, repeated, repeated, repeated.upper()),
            _issue(QUESTION.lower(), repeated),  # the same issue again
            *[_issue(f"{NOTHING} issue {n}", repeated, f"{NOTHING} {n}") for n in range(6)],
        ]
    }
    model.contrary = {
        "queries": [{"issue": 0, "query": f"adverse {n}"} for n in range(10)]
        + [{"issue": 7, "query": "adverse to an issue never researched"}]
    }
    model.follow_ups = [[repeated, f"{NOTHING} 0"]] * 20  # only repeats: exhausted at once
    outputs = await run_to_gate(engine, actor, _request(matter, snapshot_id))
    report = outputs["report"]
    assert len(report["issues"]) == MAX_ISSUES
    assert len(report["not_researched"]) == 3
    assert "repeats an earlier issue" in report["not_researched"][0]
    tried = [q for i in report["issues"] for q in i["queries"]]
    assert len(tried) == len({q.casefold() for q in tried})  # no query searched twice
    assert all(len(q) <= MAX_QUERIES_PER_ISSUE for q in searches)
    contrary = outputs["contrary"]
    assert contrary["queries"] == {"0": ["adverse 0", "adverse 1"]}
    assert contrary["failures"] == ["query for unknown issue 7 ignored"]
    # Insufficient issues get follow-ups; repeats exhaust them, so no second follow-up call.
    insufficient = [i for i in report["issues"] if not i["sufficient"]]
    assert insufficient
    assert model.calls.count("follow_up") == len(insufficient)
    assert all(i["exhausted"] for i in insufficient)
    assert outputs[f"follow_up_{FOLLOW_UP_PASSES}"]["skipped_reason"] is not None
    assert report["passes"] <= 1 + FOLLOW_UP_PASSES
    assert any("not researched (limit)" in f for f in report["quality_flags"])


async def test_insufficient_issues_get_at_most_the_configured_passes(
    setup: Setup, searches: list[list[str]]
) -> None:
    engine, actor, matter, snapshot_id, model = setup
    model.plan = {"issues": [_issue(f"{NOTHING} question")]}
    model.follow_ups = [[f"{NOTHING} {n}", f"{NOTHING} again {n}"] for n in range(10)]
    outputs = await run_to_gate(engine, actor, _request(matter, snapshot_id))
    issue = outputs["report"]["issues"][0]
    assert model.calls.count("follow_up") == FOLLOW_UP_PASSES  # never more, whatever the model
    assert outputs["report"]["passes"] == 1 + FOLLOW_UP_PASSES
    assert not issue["sufficient"]
    assert "only 0 passages" in issue["reason"]
    assert len(searches) == 1 + 1 + FOLLOW_UP_PASSES  # research, contrary, each follow-up
    assert any("insufficiently researched" in f for f in outputs["report"]["quality_flags"])
    assert any("no supported finding" in f for f in outputs["report"]["quality_flags"])


async def test_a_degraded_branch_does_not_stop_the_others(
    setup: Setup, searches: list[list[str]]
) -> None:
    engine, actor, matter, snapshot_id, model = setup
    model.plan = {"issues": [_issue(QUESTION, "evaluation documented record"), _issue("outage")]}
    model.follow_ups = []
    outputs = await run_to_gate(engine, actor, _request(matter, snapshot_id))
    healthy, degraded = outputs["report"]["issues"]
    assert healthy["sufficient"]
    assert degraded["failures"] == ["dense"]
    assert "degraded: dense" in degraded["reason"]
    assert not degraded["sufficient"]
    # Review regression: branch degradation reaches the report's retrieval failures.
    assert outputs["report"]["retrieval_failures"] == {"dense": "unavailable"}


async def test_a_raised_search_error_is_retried_never_reported_as_empty(
    setup: Setup, searches: list[list[str]]
) -> None:
    """Review regression: a search exception used to become an empty, degraded issue."""
    engine, actor, matter, snapshot_id, model = setup
    model.plan = {"issues": [_issue(QUESTION), _issue("crash")]}
    run_id = await engine.start(actor, _request(matter, snapshot_id))
    await engine.run_next()
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.PENDING  # the step will be retried
    assert (run.error or "").startswith("research: RuntimeError")
    await engine.run_next()
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.FAILED  # bounded: two attempts
    outputs = await WorkflowStore(engine._store.database).outputs(run_id)
    assert set(outputs) == {"plan"}


async def test_a_failed_proposal_degrades_only_its_branch(setup: Setup) -> None:
    """Review regression: one invalid follow-up or contrary answer failed the whole run."""
    engine, actor, matter, snapshot_id, model = setup
    model.plan = {"issues": [_issue(f"{NOTHING} one"), _issue(f"{NOTHING} two")]}
    model.contrary = {"x": 1}  # schema-invalid on both attempts
    model.follow_ups = [None, None, [f"{NOTHING} new"], [], []]
    outputs = await run_to_gate(engine, actor, _request(matter, snapshot_id))
    report = outputs["report"]
    assert outputs["contrary"]["failures"] == [
        "contrary_researcher@1 failed: InvalidModelOutputError"
    ]
    assert "The contrary-authority search was degraded." in report["quality_flags"]
    failed = [i for i in report["issues"] if i["failures"]]
    assert len(failed) == 1
    assert failed[0]["failures"] == ["follow_up_planner@1 failed: InvalidModelOutputError"]
    assert failed[0]["exhausted"]
    async with engine._store.database.transaction() as conn:
        keys = [
            r["prompt_key"]
            for r in await (
                await conn.execute(
                    "SELECT p.prompt_key FROM context_packages p"
                    " JOIN workflow_runs r USING (run_id) WHERE r.matter_id = %s",
                    (matter,),
                )
            ).fetchall()
        ]
    # Review regression: proposing calls record what they were shown.
    assert keys.count("contrary_researcher@1") == 1
    assert keys.count("follow_up_planner@1") >= 2


async def test_a_failed_pass_resumes_without_repeating_completed_passes(
    setup: Setup, searches: list[list[str]]
) -> None:
    engine, actor, matter, snapshot_id, model = setup

    async def crash() -> None:
        raise RuntimeError("worker lost mid-pass")

    model.before["contrary"] = crash
    run_id = await engine.start(actor, _request(matter, snapshot_id))
    await engine.run_next()
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.PENDING
    assert "contrary" in (run.error or "")
    before = len(searches)
    await engine.run_next()
    assert (await engine.get_run(actor, run_id)).status is RunStatus.AWAITING_APPROVAL
    assert model.calls.count("planner") == 1  # plan and research passes were not repeated
    assert len(searches) == before + 1  # only the contrary search ran again


async def test_cancellation_abandons_an_in_flight_model_call(setup: Setup) -> None:
    engine, actor, matter, snapshot_id, model = setup
    run_id = await engine.start(actor, _request(matter, snapshot_id))

    async def cancel_then_hang() -> None:
        await engine.cancel(actor, run_id)
        await asyncio.sleep(60)  # a slow provider call that must not be awaited to the end

    model.before["contrary"] = cancel_then_hang
    started = time.monotonic()
    await engine.run_next()
    assert time.monotonic() - started < 15
    assert (await engine.get_run(actor, run_id)).status is RunStatus.CANCELLED
    outputs = await WorkflowStore(engine._store.database).outputs(run_id)
    assert set(outputs) == {"plan", "research"}  # the cancelled pass stored nothing


async def test_budget_exhaustion_in_parallel_follow_ups_fails_the_run(setup: Setup) -> None:
    engine, actor, matter, snapshot_id, model = setup
    model.plan = {"issues": [_issue(f"{NOTHING} one"), _issue(f"{NOTHING} two")]}
    model.follow_ups = [[f"{NOTHING} {n}"] for n in range(10)]
    limits = BudgetLimits(max_calls=3)  # planner, contrary, one of two follow-ups
    run_id = await engine.start(actor, _request(matter, snapshot_id, limits))
    await engine.run_next()
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.FAILED
    assert "follow_up_1" in (run.error or "")
    assert "budget" in (run.error or "").lower()


async def test_version_2_research_runs_resume_without_the_recheck(setup: Setup) -> None:
    engine, actor, matter, snapshot_id, model = setup
    model.contrary = {"queries": [{"issue": 0, "query": "best value tradeoff basis"}]}
    run_id = await engine.start(actor, _request(matter, snapshot_id))
    async with engine._store.database.transaction() as conn:
        await conn.execute(
            "UPDATE workflow_runs SET workflow_version = 2 WHERE run_id = %s", (run_id,)
        )
    await engine.run_next()
    assert (await engine.get_run(actor, run_id)).status is RunStatus.AWAITING_APPROVAL
    outputs = await WorkflowStore(engine._store.database).outputs(run_id)
    assert "recheck" not in outputs
    assert outputs["report"]["contrary_recheck"] is None


async def test_contrary_recheck_flags_but_never_changes_an_assertion(setup: Setup) -> None:
    """LEX-007: a supported assertion re-assessed against contrary candidates only."""
    engine, actor, matter, snapshot_id, model = setup
    model.contrary = {"queries": [{"issue": 0, "query": "best value tradeoff basis"}]}
    model.verdicts = ["supported", "contradicted"]  # own evidence, then the recheck
    outputs = await run_to_gate(engine, actor, _request(matter, snapshot_id))
    report = outputs["report"]
    recheck = report["contrary_recheck"]
    assert [c["status"] for c in recheck["checks"]] == ["contradicted"]
    assert recheck["checks"][0]["assertion"] == 0
    assert all(q["passed"] for q in recheck["checks"][0]["verifier_quotes"])
    found = {f["paragraph_id"] for f in outputs["contrary"]["findings"]}
    assert {q["evidence_id"] for q in recheck["checks"][0]["verifier_quotes"]} <= found
    assert report["assertions"][0]["status"] == "supported"  # its own status stands
    assert any("Assertion 1 may be contradicted" in f for f in report["quality_flags"])


async def test_the_recheck_never_spends_the_budget_later_steps_need(setup: Setup) -> None:
    """Review regression: an advisory recheck could exhaust the budget and fail the run."""
    engine, actor, matter, snapshot_id, model = setup
    model.contrary = {"queries": [{"issue": 0, "query": "best value tradeoff basis"}]}
    limits = BudgetLimits(max_calls=6)  # planner, contrary, synthesis, verifier, challenge
    run_id = await engine.start(actor, _request(matter, snapshot_id, limits))
    await engine.run_next()
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.AWAITING_APPROVAL, run.error
    outputs = await WorkflowStore(engine._store.database).outputs(run_id)
    recheck = outputs["recheck"]
    assert recheck["checks"] == []
    assert recheck["not_rechecked"] == [0]
    assert recheck["not_rechecked_reason"] == "the remaining model budget"
    flags = outputs["report"]["quality_flags"]
    assert any("Assertions 1 were not rechecked" in f for f in flags)
    assert "verifier" not in model.calls[model.calls.index("synthesizer") + 2 :]


async def test_the_recheck_is_skipped_with_a_reason(setup: Setup) -> None:
    engine, actor, matter, snapshot_id, _model = setup
    outputs = await run_to_gate(engine, actor, _request(matter, snapshot_id))
    assert outputs["recheck"]["skipped_reason"] == "no contrary candidates"
    assert outputs["recheck"]["checks"] == []


async def test_version_1_research_runs_still_resume(setup: Setup) -> None:
    engine, actor, matter, snapshot_id, model = setup
    run_id = await engine.start(actor, _request(matter, snapshot_id))
    async with engine._store.database.transaction() as conn:
        await conn.execute(
            "UPDATE workflow_runs SET workflow_version = 1 WHERE run_id = %s", (run_id,)
        )
    await engine.run_next()
    assert (await engine.get_run(actor, run_id)).status is RunStatus.AWAITING_APPROVAL
    outputs = await WorkflowStore(engine._store.database).outputs(run_id)
    assert "research" not in outputs
    assert "issues" not in outputs["report"]
    assert model.calls == ["planner", "synthesizer", "verifier", "opposing"]


async def test_contrary_candidates_are_reported_separately_and_traced(
    setup: Setup, searches: list[list[str]]
) -> None:
    engine, actor, matter, snapshot_id, model = setup
    model.contrary = {"queries": [{"issue": 0, "query": "best value tradeoff basis"}]}
    outputs = await run_to_gate(engine, actor, _request(matter, snapshot_id))
    found = outputs["contrary"]["findings"]
    issue_paragraphs = set(outputs["report"]["issues"][0]["paragraph_ids"])
    assert found
    assert all(f["issue"] == 0 for f in found)
    assert not {f["paragraph_id"] for f in found} & issue_paragraphs  # only new passages
    assert outputs["report"]["contrary_candidates"] == found
    assert {f["paragraph_id"] for f in found} <= set(outputs["retrieve"]["paragraph_ids"])
    research = outputs["follow_up_2"]["trace"]["coverage"]["candidates"]
    coverage = outputs["retrieve"]["trace"]["coverage"]
    assert coverage["candidates"] > research  # contrary searches are counted
    # Review regression: distinct totals over every search, not the first search's.
    distinct = issue_paragraphs | {f["paragraph_id"] for f in found}
    assert coverage["returned_passages"] == len(distinct)
    assert f"Retrieval returned {len(distinct)} passages" in outputs["report"]["coverage_note"]


async def test_a_fatal_error_in_one_branch_stops_the_run(
    setup: Setup, searches: list[list[str]]
) -> None:
    engine, actor, matter, snapshot_id, model = setup
    model.plan = {"issues": [_issue(QUESTION, "evaluation documented record"), _issue("revoked")]}
    run_id = await engine.start(actor, _request(matter, snapshot_id))
    await engine.run_next()
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.FAILED
    assert run.error == "run creator is no longer authorized for this matter"
    outputs = await WorkflowStore(engine._store.database).outputs(run_id)
    assert set(outputs) == {"plan"}
