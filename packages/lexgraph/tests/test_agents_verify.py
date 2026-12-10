"""Assertion-verification rules with a MOCKED verifier model (scripted JSON replies)."""

import json
import uuid
from collections.abc import Mapping, Sequence

import pytest

from lexgraph.agents.evidence import EvidenceSet, evidence_from_versions
from lexgraph.agents.verify import AssertionStatus, AssertionVerifier, Claim
from lexgraph.common.errors import BudgetExceededError
from lexgraph.documents.model import DocumentVersion
from lexgraph.gateway.client import ChatRequest, ChatResult, ModelCallError
from lexgraph.gateway.config import GatewayConfig, ModelRole, ModelRoute
from lexgraph.gateway.gateway import Budget, ModelGateway
from lexgraph.gateway.prompts import PromptRegistry
from lexgraph.security.passwords import hash_password, validate_password, verify_password
from lexgraph.verification.citations import DecisionRecord
from lexgraph.verification.support import SupportingQuote
from lexgraph.workflows.model import StepContext

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class NoDecisions:
    async def find_dockets(self, dockets: Sequence[str]) -> Mapping[str, list[DecisionRecord]]:
        return {}


class Scripted:
    """MOCK backend: replies with a fixed payload, or raises."""

    def __init__(self, reply: dict[str, object] | Exception) -> None:
        self.reply = reply
        self.calls = 0

    async def complete(self, route: ModelRoute, request: ChatRequest) -> ChatResult:
        self.calls += 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return ChatResult(
            text=json.dumps(self.reply),
            model_id=route.model_id,
            input_tokens=1,
            output_tokens=1,
            latency_ms=1,
            finish_reason="stop",
            attempts=1,
        )


def verifier(reply: dict[str, object] | Exception) -> tuple[AssertionVerifier, Scripted]:
    backend = Scripted(reply)
    route = ModelRoute(base_url="https://models.invalid/v1", model_id="mock")
    routes = {role: route for role in ModelRole}
    routes[ModelRole.EVIDENCE_VERIFIER] = route.model_copy(update={"model_id": "mock-verifier"})
    config = GatewayConfig(routes=routes, invalid_output_retries=0)
    gateway = ModelGateway(config, PromptRegistry.builtin(), backend)
    return AssertionVerifier(gateway, NoDecisions()), backend


def context(calls: int = 10) -> StepContext:
    return StepContext(
        run_id=uuid.uuid4(),
        tenant_id="t",
        matter_id=uuid.uuid4(),
        snapshot_id=1,
        input={},
        outputs={},
        budget=Budget(calls, 10_000, 10_000),
    )


@pytest.fixture
def evidence(alpha_version: DocumentVersion) -> EvidenceSet:
    return evidence_from_versions(
        [alpha_version], [p.paragraph_id for p in alpha_version.paragraphs[:6]]
    )


def genuine(evidence: EvidenceSet) -> SupportingQuote:
    passage = evidence.passages[-1]
    return SupportingQuote(evidence_id=passage.paragraph_id, quote=passage.text[:40])


async def test_supported_requires_verifier_quotes_to_verify(evidence: EvidenceSet) -> None:
    quote = genuine(evidence)
    claim = Claim(text="A claim.", kind="rule", support=(quote,))
    good, _ = verifier({"verdict": "supported", "rationale": "r", "quotes": [quote.model_dump()]})
    assert (await good.verify(context(), claim, evidence)).status is AssertionStatus.SUPPORTED
    made_up = {"evidence_id": quote.evidence_id, "quote": "words that are not in the text"}
    bad, _ = verifier({"verdict": "supported", "rationale": "r", "quotes": [made_up]})
    result = await bad.verify(context(), claim, evidence)
    assert result.status is AssertionStatus.UNVERIFIED
    assert "not relied on" in result.issues[-1]
    contradicted, _ = verifier({"verdict": "contradicted", "rationale": "r", "quotes": []})
    assert (
        await contradicted.verify(context(), claim, evidence)
    ).status is AssertionStatus.CONTRADICTED


async def test_verifier_failures_are_unverified_but_budget_stops(evidence: EvidenceSet) -> None:
    claim = Claim(text="A claim.", kind="rule", support=(genuine(evidence),))
    broken, _ = verifier(ModelCallError("down"))
    result = await broken.verify(context(), claim, evidence)
    assert result.status is AssertionStatus.UNVERIFIED
    assert "verifier failed: ModelCallError" in result.issues[-1]
    idle, backend = verifier({"verdict": "supported", "rationale": "r", "quotes": []})
    with pytest.raises(BudgetExceededError):
        await idle.verify(context(calls=0), claim, evidence)
    assert backend.calls == 0


async def test_assess_without_evidence_and_with_evidence(evidence: EvidenceSet) -> None:
    claim = Claim(text="Third-party claim.", kind="rule")
    mock, backend = verifier({"verdict": "not_supported", "rationale": "r", "quotes": []})
    empty = evidence.subset([])
    assert (await mock.assess(context(), claim, empty)).status is AssertionStatus.UNVERIFIED
    assert backend.calls == 0
    assert (await mock.assess(context(), claim, evidence)).status is AssertionStatus.UNSUPPORTED


def test_evidence_set_reports_omissions(alpha_version: DocumentVersion) -> None:
    ids = [p.paragraph_id for p in alpha_version.paragraphs]
    missing = "synthetic:b-999999@" + "0" * 16 + "#p1"
    built = evidence_from_versions([alpha_version], [*ids, missing])
    assert built.omitted == (missing,)
    assert built.subset([ids[0], missing]).omitted == (missing,)


def test_evidence_budget_omits_instead_of_truncating(
    alpha_version: DocumentVersion, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("lexgraph.agents.evidence.MAX_EVIDENCE_CHARS", 300)
    ids = [p.paragraph_id for p in alpha_version.paragraphs]
    built = evidence_from_versions([alpha_version], ids)
    assert sum(len(p.text) for p in built.passages) <= 300
    assert len(built.passages) + len(built.omitted) == len(ids)


def test_passwords() -> None:
    stored = hash_password("a sufficiently long passphrase")
    assert verify_password("a sufficiently long passphrase", stored)
    assert not verify_password("a different long passphrase", stored)
    assert not verify_password("x", "md5$abc")
    assert not verify_password("y" * 2000, stored)
    with pytest.raises(ValueError, match="characters"):
        validate_password("short")
