"""Single-assertion verification (LEX-007) on live PostgreSQL with the MOCKED
``RuleBasedModel``: statuses follow the deterministic rules of ``agents.verify``, whatever
the verifier says. Tests the safeguards, not any model's judgment."""

import uuid

import pytest

from lexgraph.security.model import Actor
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.model import RunRequest

from .test_agents import RuleBasedModel, run_to_gate, setup

pytestmark = pytest.mark.anyio
Setup = tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel]
__all__ = ["setup"]  # the fixture, re-exported for pytest
CLAIM = "An agency's evaluation must be adequately documented in the record."


async def _verify(setup: Setup, assertion: str = CLAIM) -> dict[str, object]:
    engine, actor, matter, snapshot_id, _model = setup
    request = RunRequest(
        matter_id=matter,
        workflow_type="assertion_verification",
        snapshot_id=snapshot_id,
        payload={"assertion": assertion},
    )
    outputs = await run_to_gate(engine, actor, request)
    return outputs["report"]  # type: ignore[return-value]


async def test_a_supported_assertion_is_explained_from_verified_quotations(setup: Setup) -> None:
    report = await _verify(setup)
    model = setup[4]
    assert model.calls == ["verifier"]  # one independent call; nothing else
    assert report["status"] == "supported"
    assert report["explanation"][0].startswith("The independent verifier judged")
    assert "1 verifier quotation(s) were found verbatim" in report["explanation"][1]
    assert report["examined"]
    assert report["disclaimer"].startswith("DRAFT")
    assert report["result"]["human_validated"] is False


@pytest.mark.parametrize(
    ("verdict", "status", "explained"),
    [
        ("contradicted", "contradicted", "contradict the assertion"),
        ("not_supported", "unsupported", "not a finding that the assertion is false"),
        ("supported+fabricated", "unverified", "could not be found and were not relied on"),
        ("contradicted+fabricated", "unverified", "could not be found and were not relied on"),
    ],
)
async def test_statuses_follow_the_rules_not_the_verifier(
    setup: Setup, verdict: str, status: str, explained: str
) -> None:
    setup[4].verdicts = [verdict]
    report = await _verify(setup)
    assert report["status"] == status
    assert any(explained in line for line in report["explanation"])


async def test_no_evidence_means_unverified_without_a_model_call(setup: Setup) -> None:
    report = await _verify(setup, "Zebra quantum lighthouse obligations bind every agency.")
    assert setup[4].calls == []
    assert report["status"] == "unverified"
    assert "Issue: no evidence was retrieved for this assertion." in report["explanation"]


async def test_a_fabricated_citation_in_the_assertion_blocks_a_positive_status(
    setup: Setup,
) -> None:
    report = await _verify(setup, f"{CLAIM} Imaginary Holdings, Inc., B-999999, Jan. 1, 2024.")
    assert report["status"] == "unverified"
    assert "Citation B-999999, Jan. 1, 2024: not in corpus." in report["explanation"]
