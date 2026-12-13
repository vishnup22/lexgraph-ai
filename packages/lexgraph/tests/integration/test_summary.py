"""Hierarchical document summaries (LEX-009) on live PostgreSQL with the MOCKED
``RuleBasedModel``. These tests exercise the safeguards (scope, citations, quotations,
budget, partial results, labels), not the quality of any summary."""

import math
import uuid
from typing import Any

import pytest

from lexgraph.agents import summary
from lexgraph.agents.summary import BATCH, LABEL, latest_summary
from lexgraph.common.errors import AuthorizationError, BudgetExceededError, RunCancelledError
from lexgraph.gateway.client import ModelCallError
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.security.model import Actor
from lexgraph.workflows.approvals import ApprovalService
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.model import BudgetLimits, RunRequest, RunStatus

from .test_agents import RuleBasedModel, run_to_gate, setup

pytestmark = pytest.mark.anyio
Setup = tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel]
__all__ = ["setup"]  # the fixture, re-exported for pytest


async def _version_id(engine: WorkflowEngine, docket: str = "B-900001.2") -> str:
    corpus = CorpusRepository(engine._store.database)
    return (await corpus.versions_for_docket(docket))[0]


def _request(setup: Setup, version_id: str, limits: BudgetLimits | None = None) -> RunRequest:
    _engine, _actor, matter, snapshot_id, _model = setup
    return RunRequest(
        matter_id=matter,
        workflow_type="document_summary",
        snapshot_id=snapshot_id,
        payload={"version_id": version_id},
        limits=limits,
    )


async def _summarize(setup: Setup, limits: BudgetLimits | None = None) -> dict[str, Any]:
    engine, actor = setup[0], setup[1]
    outputs = await run_to_gate(engine, actor, _request(setup, await _version_id(engine), limits))
    return outputs["report"]  # type: ignore[return-value]


async def test_every_summary_is_labelled_attributable_and_cited(setup: Setup) -> None:
    engine, actor, matter, _snapshot, model = setup
    version_id = await _version_id(engine)
    version = await CorpusRepository(engine._store.database).load_version(version_id)
    assert version is not None
    substantive, read_in_full = summary._select(version)
    report = await _summarize(setup)

    assert report["label"] == LABEL
    assert report["read_in_full"] == read_in_full
    hashes = {p.paragraph_id: p.text_sha256 for p in version.paragraphs}
    assert [p["paragraph_id"] for p in report["paragraphs"]] == [
        p.paragraph_id for p in substantive
    ]
    assert all(p["source_text_sha256"] == hashes[p["paragraph_id"]] for p in report["paragraphs"])
    assert model.calls.count("paragraph_summarizer") == math.ceil(len(substantive) / BATCH)
    assert model.calls.count("document_summarizer") == 1

    sections = report["document"]["sections"]
    first = substantive[0].paragraph_id
    # Kept: cited items (duplicate citations collapsed) and a verbatim quotation.
    assert sections["executive_summary"][0]["paragraph_ids"] == [first]
    assert len(sections["holdings"]) == 1
    # Rejected: uncited, out of scope, and a quotation not in the cited paragraph.
    assert sections["key_facts"] == sections["issues"] == sections["outcome"] == []
    assert report["document"]["rejected_items"] == 3
    assert report["partial"] is True
    assert "3 document-summary items were rejected" in report["partial_reasons"]
    assert report["document"]["prompt_key"] == "document_summarizer@1"
    assert report["document"]["model_id"] == "mock-a"

    stored = await latest_summary(engine._store.database, "firm-a", matter, version_id)
    assert stored is not None
    assert stored.review_status == "pending"
    assert stored.run_status == RunStatus.AWAITING_APPROVAL
    gate = (await engine._store.gates(stored.run_id))[0]
    approvals = ApprovalService(engine._store.database, engine._security)
    await approvals.decide(
        actor, gate["gate_id"], approve=True, subject_sha256=gate["subject_sha256"], rationale="ok"
    )
    stored = await latest_summary(engine._store.database, "firm-a", matter, version_id)
    assert stored is not None
    assert stored.review_status == "approved"
    assert await latest_summary(engine._store.database, "firm-a", matter, "v-none") is None


async def test_out_of_scope_duplicate_and_misquoting_summaries_are_rejected(
    setup: Setup,
) -> None:
    setup[4].summary_faults = True
    report = await _summarize(setup)
    assert "invented-id" in report["rejected"]
    missing = {m["paragraph_id"]: m["reason"] for m in report["not_summarized"]}
    assert missing
    assert set(missing.values()) == {"no valid summary was returned"}
    summarized = {p["paragraph_id"] for p in report["paragraphs"]}
    assert summarized.isdisjoint(missing)
    assert report["partial"] is True


async def test_budget_and_limits_are_reported_never_hidden(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The synthetic decision has three substantive paragraphs: one is beyond the limit, one
    is beyond the budget, one is summarized. Every call may be retried once, and the
    document summary keeps its two calls: 4 calls afford one batch."""
    monkeypatch.setattr(summary, "BATCH", 1)
    monkeypatch.setattr(summary, "MAX_PARAGRAPHS", 2)
    report = await _summarize(setup, BudgetLimits(max_calls=4))
    reasons = sorted(m["reason"] for m in report["not_summarized"])
    assert reasons == ["beyond the 2-paragraph limit", "the model budget was exhausted"]
    assert len(report["paragraphs"]) == 1
    assert report["document"]["skipped_reason"] is None
    assert report["partial"] is True


async def _failing(model: RuleBasedModel, role: str, error: Exception | None = None) -> None:
    async def fail() -> None:
        raise error or ModelCallError("MOCK provider failure")

    model.before = {role: fail}


async def test_a_failed_batch_is_reported_not_summarized(setup: Setup) -> None:
    await _failing(setup[4], "paragraph_summarizer")
    report = await _summarize(setup)
    reasons = {m["reason"] for m in report["not_summarized"]}
    assert reasons == {"summarization failed (ModelCallError)"}
    _assert_built_on_short_originals_only(report)


async def test_a_failed_document_summary_is_reported(setup: Setup) -> None:
    await _failing(setup[4], "document_summarizer")
    report = await _summarize(setup)
    assert report["paragraphs"]
    assert report["document"]["skipped_reason"] == "summarization failed (ModelCallError)"
    assert (
        "no document summary: summarization failed (ModelCallError)" in (report["partial_reasons"])
    )


def _assert_built_on_short_originals_only(report: dict[str, Any]) -> None:
    """With no paragraph summaries, the document summary rests on short originals only."""
    assert report["paragraphs"] == []
    assert report["document"]["skipped_reason"] is None
    cited = {
        i
        for items in report["document"]["sections"].values()
        for x in items
        for i in x["paragraph_ids"]
    }
    assert cited
    assert cited <= set(report["read_in_full"])
    assert report["partial"] is True


async def test_with_no_paragraph_budget_only_short_originals_are_used(setup: Setup) -> None:
    report = await _summarize(setup, BudgetLimits(max_calls=2))
    _assert_built_on_short_originals_only(report)
    assert setup[4].calls == ["document_summarizer"]


async def test_nothing_to_build_on_means_no_document_summary(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every paragraph sent for summary, and every batch failed: no model call is made."""
    monkeypatch.setattr(summary, "_select", lambda version: (list(version.paragraphs), []))
    await _failing(setup[4], "paragraph_summarizer")
    report = await _summarize(setup, BudgetLimits(max_calls=4))
    assert report["document"]["skipped_reason"] == "no paragraph summaries to build on"
    assert "document_summarizer" not in setup[4].calls


async def test_retries_never_spend_the_document_summary_calls(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review regression: a schema-invalid batch is retried (two calls); the document
    summary still has its own two calls and is written."""
    monkeypatch.setattr(summary, "BATCH", 1)
    setup[4].invalid = {"paragraph_summarizer": 3}
    report = await _summarize(setup, BudgetLimits(max_calls=6))
    assert report["document"]["skipped_reason"] is None
    assert setup[4].calls.count("document_summarizer") == 1


async def test_an_unknown_version_fails_the_run(setup: Setup) -> None:
    engine, actor = setup[0], setup[1]
    run_id = await engine.start(actor, _request(setup, "no-such-version"))
    await engine.run_next()  # the step is retried once (max_attempts 2), then fails
    await engine.run_next()
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.FAILED
    assert run.error is not None


@pytest.mark.parametrize(
    ("role", "error", "status"),
    [
        ("paragraph_summarizer", AuthorizationError("revoked"), RunStatus.FAILED),
        ("document_summarizer", RunCancelledError("cancelled"), RunStatus.CANCELLED),
    ],
)
async def test_revocation_and_cancellation_still_stop_the_run(
    setup: Setup, role: str, error: Exception, status: RunStatus
) -> None:
    """Failures are contained per batch, but never revocation or cancellation."""
    engine, actor = setup[0], setup[1]
    await _failing(setup[4], role, error)
    run_id = await engine.start(actor, _request(setup, await _version_id(engine)))
    await engine.run_next()
    assert (await engine.get_run(actor, run_id)).status is status


@pytest.mark.parametrize("role", ["paragraph_summarizer", "document_summarizer"])
async def test_a_budget_exhausted_mid_call_is_reported(setup: Setup, role: str) -> None:
    """E.g. the token budget runs out during a call: reported, the run still reaches review."""
    await _failing(setup[4], role, BudgetExceededError("input token budget exhausted"))
    report = await _summarize(setup)
    reasons = {m["reason"] for m in report["not_summarized"]}
    skipped = report["document"]["skipped_reason"]
    assert "the model budget was exhausted" in reasons | {skipped}
    assert report["partial"] is True
