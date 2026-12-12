"""End-to-end agent workflows on live PostgreSQL with a MOCKED model.

``RuleBasedModel`` is a deterministic test double: it answers each prompt type with JSON
built from the evidence blocks in the prompt (copying real quotations, or deliberately
fabricating some). It verifies the plumbing and the deterministic safeguards; it says
nothing about the quality of any real model.
"""

import json
import re
import uuid
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from lexgraph.agents import workflow_definitions
from lexgraph.agents.research import AgentServices
from lexgraph.common.errors import PolicyViolationError
from lexgraph.documents.builder import SourceDocument
from lexgraph.gateway.client import ChatRequest, ChatResult
from lexgraph.gateway.config import GatewayConfig, ModelRole, ModelRoute
from lexgraph.gateway.gateway import ModelGateway
from lexgraph.gateway.prompts import PromptRegistry
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.persistence.database import Database
from lexgraph.persistence.snapshots import SnapshotRepository
from lexgraph.policy.classification import ClassificationPolicy
from lexgraph.retrieval.pipeline import RetrievalBackends, RetrievalConfig, RetrievalPipeline
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph.security.model import Actor, Role
from lexgraph.security.store import NewUser, SecurityRepository
from lexgraph.workflows.engine import WorkflowEngine
from lexgraph.workflows.model import RunRequest, RunStatus
from lexgraph.workflows.store import WorkflowStore

pytestmark = pytest.mark.anyio
FIXTURES = Path(__file__).resolve().parents[4] / "datasets" / "fixtures" / "synthetic"
PASSWORD = "correct horse battery staple"  # noqa: S105 - test-only credential
_BLOCK = re.compile(r'<evidence id="([^"]+)">\n(.*?)\n</evidence>', re.DOTALL)
FABRICATED = "The agency is always entitled to deference no matter what."


def _blocks(text: str) -> list[tuple[str, str]]:
    return _BLOCK.findall(text)


def _sentence(text: str) -> str:
    """A passage's first whole sentence. LEX-001 second pass: the mock used to quote raw
    40-60 character slices, which can leave out a qualification from the same sentence and
    are now (correctly) TRUNCATED; a well-behaved model quotes whole sentences."""
    return re.split(r"(?<=[.?!])\s+(?=[A-Z])", text, maxsplit=1)[0]


class RuleBasedModel:
    """MOCK chat backend (see module docstring)."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def complete(self, route: ModelRoute, request: ChatRequest) -> ChatResult:
        system, user = request.system, request.user
        blocks = _blocks(user)
        if "You plan legal research" in system:
            role, body = (
                "planner",
                {
                    "issues": ["Was the evaluation documented?"],
                    "queries": ["evaluation documented record"],
                },
            )
        elif "You draft research findings" in system:
            role, body = "synthesizer", self._findings(blocks)
        elif "independent verifier" in system:
            role, body = "verifier", self._judgment(user, blocks)
        elif "opposing counsel" in system:
            role, body = (
                "opposing",
                {
                    "counterarguments": [
                        {
                            "argument": "The record may be adequate.",
                            "kind": "factual_gap",
                            "support": [
                                {"evidence_id": blocks[0][0], "quote": _sentence(blocks[0][1])}
                            ],
                        },
                        {
                            "argument": "Invented precedent.",
                            "kind": "adverse_authority",
                            "support": [{"evidence_id": blocks[0][0], "quote": FABRICATED}],
                        },
                        {
                            "argument": "Half-invented precedent.",
                            "kind": "adverse_authority",
                            "support": [
                                {"evidence_id": blocks[0][0], "quote": _sentence(blocks[0][1])},
                                {"evidence_id": blocks[0][0], "quote": FABRICATED},
                            ],
                        },
                    ],
                    "unsupported_concerns": ["timeliness"],
                },
            )
        else:
            assertion = {
                "text": "An agency's evaluation must be adequately documented.",
                "kind": "rule",
                "location_evidence_id": blocks[1][0],
                "cited_authorities": ["B-900010"],
            }
            # A brief that repeats its ground yields the same assertion twice (MOCK rule).
            repeats = 2 if "We repeat this ground." in user else 1
            role, body = "extractor", {"assertions": [assertion] * repeats}
        self.calls.append(role)
        return ChatResult(
            text=json.dumps(body),
            model_id=route.model_id,
            input_tokens=100,
            output_tokens=50,
            latency_ms=1,
            finish_reason="stop",
            attempts=1,
        )

    @staticmethod
    def _findings(blocks: list[tuple[str, str]]) -> dict[str, object]:
        evidence_id, text = next((b for b in blocks if "documented" in b[1]), blocks[0])
        return {
            "assertions": [
                {
                    "text": "The evaluation must be documented.",
                    "kind": "rule",
                    "support": [{"evidence_id": evidence_id, "quote": _sentence(text)}],
                },
                {
                    "text": FABRICATED,
                    "kind": "holding",
                    "support": [{"evidence_id": evidence_id, "quote": FABRICATED}],
                },
            ],
            "unanswered": ["remedy"],
        }

    @staticmethod
    def _judgment(user: str, blocks: list[tuple[str, str]]) -> dict[str, object]:
        evidence_id, text = blocks[0]
        return {
            "verdict": "supported",
            "rationale": "The passage states it.",
            "quotes": [{"evidence_id": evidence_id, "quote": _sentence(text)}],
        }


@pytest.fixture
async def setup(
    database: Database, make_source: Callable[..., SourceDocument]
) -> tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel]:
    corpus = CorpusRepository(database)
    versions = []
    for name, key, decided in [
        ("decision_alpha.txt", "B-900001.2", date(2026, 3, 3)),
        ("decision_beta.txt", "B-900010", date(2025, 6, 9)),
    ]:
        source = make_source((FIXTURES / name).read_text(encoding="utf-8"), source_key=key)
        meta = source.metadata.model_copy(
            update={"docket_numbers": (key,), "decision_date": decided}
        )
        outcome = normalize_source(source.model_copy(update={"metadata": meta}))
        assert isinstance(outcome, AcceptedDocument)
        await corpus.store_accepted(outcome)
        versions.append(outcome.version.version_id)
    snapshot = await SnapshotRepository(database).create("agents", versions)

    security = SecurityRepository(database)
    await security.create_tenant("firm-a", "A")
    await security.create_user(
        None,
        NewUser(
            tenant_id="firm-a",
            email="atty@a.example",
            name="Attorney",
            role=Role.ATTORNEY,
            password=SecretStr(PASSWORD),
        ),
    )
    actor = (await security.login("atty@a.example", PASSWORD))[1]
    matter = await security.create_matter(actor, "Synthetic matter")

    model = RuleBasedModel()
    route = ModelRoute(base_url="https://models.invalid/v1", model_id="mock-a")
    routes = {role: route for role in ModelRole}
    routes[ModelRole.EVIDENCE_VERIFIER] = route.model_copy(update={"model_id": "mock-b"})
    gateway = ModelGateway(GatewayConfig(routes=routes), PromptRegistry.builtin(), model)
    retrieval = RetrievalPipeline(
        RetrievalBackends(PostgresRetrieval(database)), RetrievalConfig(dense=False, final_k=8)
    )
    services = AgentServices(gateway, retrieval, corpus, database)
    definitions = workflow_definitions(services, ClassificationPolicy())
    engine = WorkflowEngine(WorkflowStore(database), security, definitions, worker_id="t")
    return engine, actor, matter, snapshot.snapshot_id, model


async def run_to_gate(
    engine: WorkflowEngine, actor: Actor, request: RunRequest
) -> dict[str, object]:
    run_id = await engine.start(actor, request)
    assert await engine.run_next() == run_id
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.AWAITING_APPROVAL, run.error
    outputs = await WorkflowStore(engine._store.database).outputs(run_id)
    return outputs


async def test_research_workflow_end_to_end(
    setup: tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel],
) -> None:
    engine, actor, matter, snapshot_id, model = setup
    request = RunRequest(
        matter_id=matter,
        workflow_type="research",
        snapshot_id=snapshot_id,
        payload={"question": "Must an agency document its evaluation?"},
    )
    outputs = await run_to_gate(engine, actor, request)
    report = outputs["report"]
    statuses = [a["status"] for a in report["assertions"]]
    # The fabricated quotation is caught as an integrity failure (LEX-001 second pass: not
    # the semantic verdict "unsupported").
    assert statuses == ["supported", "integrity_failure"]
    fabricated = report["assertions"][1]
    assert fabricated["support"][0]["match"] == "not_found"
    assert fabricated["verifier_verdict"] is None  # never sent to the verifier
    # LEX-001 F3: a genuine quotation does not rescue a counterargument with a fabricated one.
    assert [c["supported"] for c in report["counterarguments"]] == [True, False, False]
    assert report["unanswered"] == ["remedy"]
    assert "Absence of an authority" in report["coverage_note"]
    # LEX-002 review: searched, returned and examined are stated separately.
    note = report["coverage_note"]
    assert "searched through indexes, not read in full" in note
    assert re.search(r"Retrieval returned \d+ passages from \d+ documents; \d+ passages", note)
    assert report["disclaimer"].startswith("DRAFT")
    assert all(not a["human_validated"] for a in report["assertions"])
    assert model.calls == ["planner", "synthesizer", "verifier", "opposing"]


async def test_brief_workflow_and_policy(
    setup: tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel],
) -> None:
    engine, actor, matter, snapshot_id, _model = setup
    text = (
        "Introduction. This synthetic brief argues a protest ground for testing only.\n\n"
        "An agency's evaluation must be adequately documented. See Placeholder Analytics "
        "Corp., B-900010, June 9, 2025.\n\nConclusion. The protest should be sustained "
        "for the reasons above, in this synthetic test document."
    )
    request = RunRequest(
        matter_id=matter,
        workflow_type="brief_verification",
        snapshot_id=snapshot_id,
        payload={"title": "Synthetic brief", "text": text, "classification": 0},
    )
    outputs = await run_to_gate(engine, actor, request)
    report = outputs["report"]
    assert report["locations"][0]["location_valid"]
    assert report["locations"][0]["wording"] in ("exact", "normalized")
    (assessed,) = report["assertions"]
    assert assessed["status"] == "supported"
    assert [c["status"] for c in assessed["citations"]] == ["verified"]

    # LEX-002 review regression: the coverage of a brief counts distinct passages and
    # documents. Two assertions finding the same passages were counted twice.
    once = outputs["verify"]["coverage"]
    repeated = request.model_copy(
        update={"payload": {**request.payload, "text": text + "\n\nWe repeat this ground."}}
    )
    twice = await run_to_gate(engine, actor, repeated)
    assert len(twice["report"]["assertions"]) == 2
    coverage = twice["verify"]["coverage"]
    assert coverage["returned_passages"] == once["returned_passages"] > 0
    assert coverage["returned_documents"] == once["returned_documents"]
    assert twice["verify"]["examined"] == outputs["verify"]["examined"] > 0
    assert coverage["candidates"] == 2 * once["candidates"]  # per-search work is summed

    # LEX-001 F6: refused when the run is started, before the upload text is persisted.
    database = engine._store.database
    before = await WorkflowStore(database).runs_for_matter(actor.tenant_id, matter, 50)
    for level, reason in [(4, "export-controlled"), (2, "CONFIDENTIAL exceeds admitted PUBLIC")]:
        blocked = request.model_copy(
            update={"payload": {"title": "x", "text": text, "classification": level}}
        )
        with pytest.raises(PolicyViolationError, match=reason):
            await engine.start(actor, blocked)
    unlabelled = request.model_copy(update={"payload": {"title": "x", "text": text}})
    with pytest.raises(ValidationError, match="classification"):
        await engine.start(actor, unlabelled)  # no default: never assumed public
    after = await WorkflowStore(database).runs_for_matter(actor.tenant_id, matter, 50)
    assert after == before


async def test_revoked_creator_stops_before_retrieval_and_inference(
    setup: tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel],
) -> None:
    """LEX-001 F7: the worker re-authorizes the run's creator before every step."""
    engine, actor, matter, snapshot_id, model = setup
    request = RunRequest(
        matter_id=matter,
        workflow_type="research",
        snapshot_id=snapshot_id,
        payload={"question": "Must an agency document its evaluation?"},
    )
    run_id = await engine.start(actor, request)
    database = engine._store.database
    async with database.transaction() as conn:
        await conn.execute(
            "DELETE FROM matter_members WHERE matter_id = %s AND user_id = %s",
            (matter, actor.user_id),
        )
    assert await engine.run_next() == run_id
    assert model.calls == []  # no planning, retrieval or model call happened
    async with database.transaction() as conn:
        run = await (
            await conn.execute(
                "SELECT status, error FROM workflow_runs WHERE run_id = %s", (run_id,)
            )
        ).fetchone()
        denial = await (
            await conn.execute(
                "SELECT tenant_id, actor_id, target FROM audit_log WHERE action = 'security.denied'"
            )
        ).fetchone()
    assert run is not None
    assert (run["status"], run["error"]) == (
        "failed",
        "run creator is no longer authorized for this matter",
    )
    assert denial == {
        "tenant_id": "firm-a",
        "actor_id": actor.user_id,
        "target": f"workflow_run:{run_id}",
    }
    assert await WorkflowStore(database).outputs(run_id) == {}
