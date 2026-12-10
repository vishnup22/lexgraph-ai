"""Assertion-verification rules with a MOCKED verifier model (scripted JSON replies)."""

import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import date

import pytest

from lexgraph.agents.evidence import EvidenceSet, evidence_from_versions
from lexgraph.agents.verify import AssertionStatus, AssertionVerifier, Claim
from lexgraph.common.errors import AuthorizationError, BudgetExceededError
from lexgraph.documents.model import DocumentVersion
from lexgraph.gateway.client import ChatRequest, ChatResult, ModelCallError
from lexgraph.gateway.config import GatewayConfig, ModelRole, ModelRoute
from lexgraph.gateway.gateway import Budget, ModelGateway
from lexgraph.gateway.prompts import PromptRegistry
from lexgraph.security.passwords import hash_password, validate_password, verify_password
from lexgraph.verification.citations import DecisionLookup, DecisionRecord
from lexgraph.verification.support import SupportingQuote
from lexgraph.workflows.model import StepContext

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class NoDecisions:
    async def find_dockets(self, dockets: Sequence[str]) -> Mapping[str, list[DecisionRecord]]:
        return {}


RECORD = DecisionRecord(
    "gao:b-900010", "gao:b-900010@" + "b" * 16, ("B-900010",), date(2025, 6, 9), "Acme Corp."
)


class OneDecision:
    async def find_dockets(self, dockets: Sequence[str]) -> Mapping[str, list[DecisionRecord]]:
        return {d: [RECORD] for d in dockets if d in RECORD.docket_numbers}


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


def verifier(
    reply: dict[str, object] | Exception, lookup: DecisionLookup | None = None
) -> tuple[AssertionVerifier, Scripted]:
    backend = Scripted(reply)
    route = ModelRoute(base_url="https://models.invalid/v1", model_id="mock")
    routes = {role: route for role in ModelRole}
    routes[ModelRole.EVIDENCE_VERIFIER] = route.model_copy(update={"model_id": "mock-verifier"})
    config = GatewayConfig(routes=routes, invalid_output_retries=0)
    gateway = ModelGateway(config, PromptRegistry.builtin(), backend)
    return AssertionVerifier(gateway, lookup or NoDecisions()), backend


def context(calls: int = 10) -> StepContext:
    return StepContext(
        run_id=uuid.uuid4(),
        tenant_id="t",
        matter_id=uuid.uuid4(),
        snapshot_id=1,
        input={},
        outputs={},
        budget=Budget(calls, 10_000, 10_000),
        authorize=_authorized,
    )


async def _authorized() -> None:
    """Test double: the run's creator stays authorized (revocation is tested live)."""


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
    # LEX-001 F3: a fabricated verifier quotation is not offset by a genuine one.
    mixed, _ = verifier(
        {"verdict": "supported", "rationale": "r", "quotes": [quote.model_dump(), made_up]}
    )
    assert (await mixed.verify(context(), claim, evidence)).status is AssertionStatus.UNVERIFIED
    bare, _ = verifier({"verdict": "supported", "rationale": "r", "quotes": []})
    assert (await bare.verify(context(), claim, evidence)).status is AssertionStatus.UNVERIFIED
    contradicted, _ = verifier(
        {"verdict": "contradicted", "rationale": "r", "quotes": [quote.model_dump()]}
    )
    assert (
        await contradicted.verify(context(), claim, evidence)
    ).status is AssertionStatus.CONTRADICTED


@pytest.mark.parametrize(
    "quotes",
    [[], [{"evidence_id": "x", "quote": "invented"}]],
    ids=["no-quotation", "fabricated-quotation"],
)
async def test_a_negative_verdict_needs_verified_evidence(
    evidence: EvidenceSet, quotes: list[dict[str, str]]
) -> None:
    """LEX-001 final review (adversarial): a model saying "contradicted" with no quotation,
    or a fabricated one, used to make the assertion CONTRADICTED on its say-so alone."""
    quote = genuine(evidence)
    claim = Claim(text="A claim.", kind="rule", support=(quote,))
    mock, _ = verifier({"verdict": "contradicted", "rationale": "r", "quotes": quotes})
    for result in (
        await mock.verify(context(), claim, evidence),
        await mock.assess(context(), Claim(text="A claim.", kind="rule"), evidence),
    ):
        assert result.status is AssertionStatus.UNVERIFIED
        assert "missing or did not all verify" in result.issues[-1]
    # "Not supported" needs no quotation (absence cannot be quoted), but a fabricated one
    # offered for it is not relied on either.
    mock, _ = verifier({"verdict": "not_supported", "rationale": "r", "quotes": quotes})
    expected = AssertionStatus.UNVERIFIED if quotes else AssertionStatus.UNSUPPORTED
    assert (await mock.verify(context(), claim, evidence)).status is expected


def supported_reply(quote: SupportingQuote) -> dict[str, object]:
    return {"verdict": "supported", "rationale": "r", "quotes": [quote.model_dump()]}


async def test_mixed_genuine_and_fabricated_support_is_an_integrity_failure(
    evidence: EvidenceSet,
) -> None:
    """LEX-001 F3: one fabricated quotation sinks the assertion; the verifier is not called.
    Second pass: the result is INTEGRITY_FAILURE (the cited support is unreliable), not the
    semantic verdict UNSUPPORTED: nothing was decided about the proposition itself."""
    quote = genuine(evidence)
    fabricated = SupportingQuote(evidence_id=quote.evidence_id, quote="The agency always wins.")
    outside = SupportingQuote(
        evidence_id="synthetic:b-999999@" + "0" * 16 + "#p1", quote="Invented text."
    )
    for bad in (fabricated, outside):
        mock, backend = verifier(supported_reply(quote))
        claim = Claim(text="A claim.", kind="rule", support=(quote, bad))
        result = await mock.verify(context(), claim, evidence)
        assert result.status is AssertionStatus.INTEGRITY_FAILURE
        assert "1 of 2 cited quotations failed integrity checks" in result.issues[-1]
        assert "not a finding that the assertion is false" in result.issues[-1]
        assert result.verifier_verdict is None
        assert [q.passed for q in result.support] == [True, False]
        assert backend.calls == 0
    only_fabricated = Claim(text="A claim.", kind="rule", support=(fabricated,))
    mock, _ = verifier(supported_reply(quote))
    result = await mock.verify(context(), only_fabricated, evidence)
    assert result.status is AssertionStatus.INTEGRITY_FAILURE
    no_support = await mock.verify(context(), Claim(text="A claim.", kind="rule"), evidence)
    assert no_support.status is AssertionStatus.UNSUPPORTED  # no evidence offered at all


async def test_altered_support_needs_attorney_review(evidence: EvidenceSet) -> None:
    """LEX-001 F1: a meaning-changing alteration is reported for review, never relied on."""
    passage = max(evidence.passages, key=lambda p: len(p.text))
    words = passage.text.split()
    altered = " ".join([*words[:6], "[never]", *words[7:14]])
    mock, backend = verifier(supported_reply(genuine(evidence)))
    claim = Claim(
        text="A claim.",
        kind="rule",
        support=(SupportingQuote(evidence_id=passage.paragraph_id, quote=altered),),
    )
    result = await mock.verify(context(), claim, evidence)
    assert result.support[0].match == "altered"
    assert result.status is AssertionStatus.UNVERIFIED
    assert "attorney must review" in result.issues[-1]
    assert backend.calls == 0


@pytest.fixture
def remedy(alpha_version: DocumentVersion) -> EvidenceSet:
    """Evidence holding the paragraph "We recommend ..., unless .... The protest is sustained." """
    ids = [p.paragraph_id for p in alpha_version.paragraphs if "We recommend" in p.text]
    return evidence_from_versions([alpha_version], ids)


def cite(evidence: EvidenceSet, quote: str) -> SupportingQuote:
    return SupportingQuote(evidence_id=evidence.passages[0].paragraph_id, quote=quote)


async def test_short_fragments_cannot_establish_support_alone(remedy: EvidenceSet) -> None:
    """LEX-001 second pass (adversarial): an exact three-word fragment verifies as a quotation
    but cannot by itself make an assertion SUPPORTED; a short whole sentence still can."""
    fragment = cite(remedy, "protest is sustained")
    mock, backend = verifier(supported_reply(fragment))
    claim = Claim(text="The protest was sustained.", kind="holding", support=(fragment,))
    result = await mock.verify(context(), claim, remedy)
    assert [q.passed for q in result.support + result.verifier_quotes] == [True, True]
    assert result.status is AssertionStatus.UNVERIFIED
    assert "too short to establish support" in result.issues[-1]
    assert backend.calls == 1
    sentence = cite(remedy, "The protest is sustained.")
    mock, _ = verifier(supported_reply(sentence))
    claim = Claim(text="The protest was sustained.", kind="holding", support=(sentence,))
    assert (await mock.verify(context(), claim, remedy)).status is AssertionStatus.SUPPORTED
    mock, _ = verifier(
        {"verdict": "contradicted", "rationale": "r", "quotes": [sentence.model_dump()]}
    )
    claim = Claim(text="The protest was denied.", kind="holding", support=(fragment,))
    negative = await mock.verify(context(), claim, remedy)
    assert negative.status is AssertionStatus.CONTRADICTED  # the gate never raises a status


async def test_support_leaving_out_a_condition_needs_review(remedy: EvidenceSet) -> None:
    """LEX-001 second pass (adversarial): an exact quotation that drops the sentence's
    "unless" clause is TRUNCATED; the assertion is not relied on and no model is called."""
    quote = cite(
        remedy,
        "We recommend that the agency reevaluate proposals and make a new source selection"
        " decision",
    )
    mock, backend = verifier(supported_reply(quote))
    claim = Claim(text="GAO recommended reevaluation.", kind="holding", support=(quote,))
    result = await mock.verify(context(), claim, remedy)
    assert result.support[0].match == "truncated"
    assert "'unless'" in (result.support[0].reason or "")
    assert result.status is AssertionStatus.UNVERIFIED
    assert backend.calls == 0


async def test_revocation_is_checked_before_model_inference(remedy: EvidenceSet) -> None:
    """LEX-001 second pass: the step context is re-authorized before each model call."""

    async def revoked() -> None:
        raise AuthorizationError("run creator is no longer authorized for this matter")

    sentence = cite(remedy, "The protest is sustained.")
    mock, backend = verifier(supported_reply(sentence))
    claim = Claim(text="The protest was sustained.", kind="holding", support=(sentence,))
    ctx = context()
    ctx.authorize = revoked
    with pytest.raises(AuthorizationError):
        await mock.verify(ctx, claim, remedy)
    with pytest.raises(AuthorizationError):
        await mock.assess(ctx, Claim(text="Third-party claim.", kind="rule"), remedy)
    assert backend.calls == 0


@pytest.mark.parametrize(
    ("text", "citation_status"),
    [
        ("Missing Co., B-999999, held so.", "not_in_corpus"),  # fabricated authority
        ("Wrong Co., B-900010, held so.", "name_mismatch"),  # real docket, wrong case
        ("FAR 15.305(a) requires it.", "outside_corpus"),  # existence unknown
        ("Id. at 3.", "unresolved_short_form"),
    ],
)
async def test_unconfirmed_citations_block_a_positive_status(
    evidence: EvidenceSet, text: str, citation_status: str
) -> None:
    """LEX-001 F2: verified quotations cannot make an assertion with an unconfirmed
    authority SUPPORTED, in either verification path."""
    quote = genuine(evidence)
    mock, _ = verifier(supported_reply(quote), OneDecision())
    own = await mock.verify(context(), Claim(text=text, kind="rule", support=(quote,)), evidence)
    third_party = await mock.assess(context(), Claim(text=text, kind="rule"), evidence)
    for result in (own, third_party):
        assert result.status is AssertionStatus.UNVERIFIED
        assert [c.status.value for c in result.citations] == [citation_status]
        assert "not confirmed in the corpus" in result.issues[-1]


async def test_confirmed_citation_and_negative_verdicts_are_unchanged(
    evidence: EvidenceSet,
) -> None:
    quote = genuine(evidence)
    good, _ = verifier(supported_reply(quote), OneDecision())
    claim = Claim(text="Acme Corp., B-900010, held so.", kind="rule", support=(quote,))
    assert (await good.verify(context(), claim, evidence)).status is AssertionStatus.SUPPORTED
    reply = {"verdict": "contradicted", "rationale": "r", "quotes": [quote.model_dump()]}
    against, _ = verifier(reply, OneDecision())
    claim = Claim(text="Missing Co., B-999999, held so.", kind="rule", support=(quote,))
    result = await against.verify(context(), claim, evidence)
    assert result.status is AssertionStatus.CONTRADICTED  # citations never raise a status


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
