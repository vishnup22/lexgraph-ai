"""End-to-end agent workflows on live PostgreSQL with a MOCKED model.

``RuleBasedModel`` is a deterministic test double: it answers each prompt type with JSON
built from the evidence blocks in the prompt (copying real quotations, or deliberately
fabricating some). It verifies the plumbing and the deterministic safeguards; it says
nothing about the quality of any real model.
"""

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from lexgraph.agents import workflow_definitions
from lexgraph.agents.research import AgentServices
from lexgraph.common.errors import PolicyViolationError
from lexgraph.context.conversations import ConversationStore, NewMessage
from lexgraph.context.model import ContextKind, Decision, NewItem
from lexgraph.context.store import MatterContextStore
from lexgraph.documents.builder import SourceDocument
from lexgraph.gateway.client import ChatRequest, ChatResult
from lexgraph.gateway.config import GatewayConfig, ModelRole, ModelRoute
from lexgraph.gateway.gateway import ModelGateway
from lexgraph.gateway.prompts import PromptRegistry
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source
from lexgraph.ontology.repository import ItemQuery, OntologyRepository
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
    are now (correctly) TRUNCATED; a well-behaved model quotes whole sentences. LEX-012: it
    also stopped at "RFP No. EX-0099", which is now TRUNCATED for the same reason."""
    return re.split(r"(?<=[.?!])(?<!No\.)\s+(?=[A-Z])", text, maxsplit=1)[0]


def _relations(blocks: list[tuple[str, str]]) -> dict[str, object]:
    """MOCK ontology extraction. Valid: a holding (proposed twice, from two passages: one item
    with both quotations), its issue, and the same argument made by two parties (two items).
    Rejected by deterministic checks: an argument naming no party; a fabricated quotation."""
    evidence_id, text = next((b for b in blocks if "documented" in b[1]), blocks[0])
    quote = [{"evidence_id": evidence_id, "quote": _sentence(text)}]
    other_id, other_text = next((b for b in blocks if b[0] != evidence_id), blocks[0])
    holding = "The evaluation record must document the agency's judgments."
    argument = {
        "relation": "ARGUES",
        "source_type": "Decision",
        "target_type": "Argument",
        "target_label": "The evaluation was unreasonable.",
        "support": quote,
    }
    return {
        "relations": [
            {
                "relation": "HAS_HOLDING",
                "source_type": "Decision",
                "target_type": "Holding",
                "target_label": holding.upper(),  # same holding, differently cased
                "support": [{"evidence_id": other_id, "quote": _sentence(other_text)}],
            },
            {**argument, "party": "protester"},
            {**argument, "party": "intervenor"},
            {
                "relation": "HAS_HOLDING",
                "source_type": "Decision",
                "target_type": "Holding",
                "target_label": holding,
                "support": quote,
            },
            {
                "relation": "ADDRESSES",
                "source_type": "Holding",
                "source_label": holding,
                "target_type": "LegalIssue",
                "target_label": "Adequacy of evaluation documentation",
                "support": quote,
            },
            {
                "relation": "ARGUES",
                "source_type": "Decision",
                "target_type": "Argument",
                "target_label": "The record is inadequate.",
                "support": quote,
            },
            {
                "relation": "HAS_OUTCOME",
                "source_type": "Decision",
                "target_type": "Outcome",
                "target_label": "Protest sustained",
                "support": [{"evidence_id": evidence_id, "quote": FABRICATED}],
            },
        ]
    }


_FLAT_PLAN = {  # research v1 planner (MOCK)
    "issues": ["Was the evaluation documented?"],
    "queries": ["evaluation documented record"],
}


def _extraction(user: str, blocks: list[tuple[str, str]]) -> dict[str, object]:
    assertion = {
        "text": "An agency's evaluation must be adequately documented.",
        "kind": "rule",
        "location_evidence_id": blocks[1][0],
        "cited_authorities": ["B-900010"],
    }
    # A brief that repeats its ground yields the same assertion twice (MOCK rule).
    repeats = 2 if "We repeat this ground." in user else 1
    return {"assertions": [assertion] * repeats}


class RuleBasedModel:
    """MOCK chat backend (see module docstring)."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.planner_prompts: list[str] = []
        # Research v2 (MOCK): the issue plan, contrary queries and follow-up queries per call.
        self.plan: dict[str, object] = {
            "issues": [
                {
                    "issue": "Was the evaluation documented?",
                    "queries": ["evaluation documented record"],
                }
            ]
        }
        self.contrary: dict[str, object] = {
            "queries": [{"issue": 0, "query": "evaluation adequately documented despite gaps"}]
        }
        self.follow_ups: list[list[str] | None] = [["agency evaluation record contemporaneous"]]
        # Called before a synthesis call: lets a test change state while a run is mid-flight.
        self.before_synthesis: Callable[[], Awaitable[None]] | None = None
        # Called once before answering a call of that role (e.g. "contrary"), mid-run.
        self.before: dict[str, Callable[[], Awaitable[None]]] = {}
        # Verifier verdicts, one per call in order (MOCK); "supported" once exhausted.
        self.verdicts: list[str] = []
        # Summaries (LEX-009, MOCK): add an unknown id, a duplicate and a fabricated quotation.
        self.summary_faults = False
        # Schema-invalid answers still to give, per role (MOCK): exercises corrective retries.
        self.invalid: dict[str, int] = {}

    def _summary(
        self, system: str, blocks: list[tuple[str, str]]
    ) -> tuple[str, dict[str, object]] | None:
        """Paragraph and document summaries (LEX-009, MOCK): first sentences, cited."""
        if "You summarize paragraphs" in system:
            rows: list[dict[str, str]] = [
                {"paragraph_id": pid, "one_sentence": _sentence(text), "short": text[:1200]}
                for pid, text in blocks
            ]
            if self.summary_faults:
                invented = 'The tribunal said "an agency may never be questioned".'
                rows[-1] = rows[-1] | {"short": invented}
                rows += [
                    rows[0],
                    {"paragraph_id": "invented-id", "one_sentence": "x", "short": "x"},
                ]
            return "paragraph_summarizer", {"summaries": rows}
        if "You write a structured summary" in system:
            first = blocks[0][0]
            quoted = f'The tribunal stated "{_sentence(blocks[0][1])}"'
            return "document_summarizer", {
                "executive_summary": [
                    {
                        "text": "The decision concerns an evaluation.",
                        "paragraph_ids": [first, first],
                    }
                ],
                "key_facts": [{"text": "Uncited fact.", "paragraph_ids": []}],
                "issues": [{"text": "Out of scope.", "paragraph_ids": ["invented-id"]}],
                "arguments": [],
                "holdings": [{"text": quoted, "paragraph_ids": [first]}],
                "outcome": [{"text": 'It said "nothing like this".', "paragraph_ids": [first]}],
            }
        return None

    def _maybe_invalid(self, role: str, body: object) -> object:
        if self.invalid.get(role, 0) > 0:
            self.invalid[role] -= 1
            return {"not": "the requested schema"}
        return body

    def _follow_up(self) -> dict[str, object]:
        queries = self.follow_ups.pop(0) if self.follow_ups else []
        # None: a schema-invalid answer (MOCK failure of the follow-up planner).
        return {"queries": queries} if queries is not None else {"x": 1}

    async def complete(self, route: ModelRoute, request: ChatRequest) -> ChatResult:
        system, user = request.system, request.user
        blocks = _blocks(user)
        if "You plan legal research" in system:
            self.planner_prompts.append(user)
            role, body = "planner", self.plan if "for each issue" in system else _FLAT_PLAN
        elif "You search for authority adverse" in system:
            role, body = "contrary", self.contrary
        elif "You refine legal research" in system:
            role, body = "follow_up", self._follow_up()
        elif "You draft research findings" in system:
            if self.before_synthesis is not None:
                await self.before_synthesis()
            role, body = "synthesizer", self._findings(blocks)
        elif "independent verifier" in system:
            verdict = self.verdicts.pop(0) if self.verdicts else "supported"
            role, body = "verifier", self._judgment(user, blocks, verdict)
        elif "You extract interpretive legal relations" in system:
            role, body = "ontology_extractor", _relations(blocks)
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
        else:  # summaries (LEX-009) or assertion extraction
            role, body = self._summary(system, blocks) or ("extractor", _extraction(user, blocks))
        hook = self.before.pop(role, None)
        if hook is not None:
            await hook()
        self.calls.append(role)
        return ChatResult(
            text=json.dumps(self._maybe_invalid(role, body)),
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
    def _judgment(
        user: str, blocks: list[tuple[str, str]], verdict: str = "supported"
    ) -> dict[str, object]:
        evidence_id, text = blocks[0]
        quotes = [{"evidence_id": evidence_id, "quote": _sentence(text)}]
        if verdict.endswith("+fabricated"):  # a genuine and a fabricated quotation (MOCK)
            verdict = verdict.removesuffix("+fabricated")
            quotes.append({"evidence_id": evidence_id, "quote": FABRICATED})
        return {"verdict": verdict, "rationale": "The passage states it.", "quotes": quotes}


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
    services = build_services(database, model)
    definitions = workflow_definitions(services, ClassificationPolicy())
    engine = WorkflowEngine(WorkflowStore(database), security, definitions, worker_id="t")
    return engine, actor, matter, snapshot.snapshot_id, model


def build_services(database: Database, model: RuleBasedModel) -> AgentServices:
    route = ModelRoute(base_url="https://models.invalid/v1", model_id="mock-a")
    routes = {role: route for role in ModelRole}
    routes[ModelRole.EVIDENCE_VERIFIER] = route.model_copy(update={"model_id": "mock-b"})
    gateway = ModelGateway(GatewayConfig(routes=routes), PromptRegistry.builtin(), model)
    retrieval = RetrievalPipeline(
        RetrievalBackends(PostgresRetrieval(database)), RetrievalConfig(dense=False, final_k=8)
    )
    return AgentServices(gateway, retrieval, CorpusRepository(database), database)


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
    # Research v2 (LEX-006): one issue, sufficient after the first pass, so no follow-up.
    assert model.calls == ["planner", "contrary", "synthesizer", "verifier", "opposing"]
    assert [i["sufficient"] for i in report["issues"]] == [True]
    assert report["passes"] == 1
    assert report["not_researched"] == []
    assert outputs["follow_up_1"]["skipped_reason"] is not None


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


async def test_ontology_extraction_stores_only_verified_provisional_relations(
    setup: tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel],
) -> None:
    """LEX-003: machine-extracted relations are stored only if every quotation verifies and
    the schema admits them; they start unreviewed (provisional). MOCK model."""
    engine, actor, matter, snapshot_id, model = setup
    database = engine._store.database
    versions = await SnapshotRepository(database).version_ids(snapshot_id)
    beta = next(v for v in versions if "b-900010" in v)

    async def extract(version_id: str) -> uuid.UUID:
        return await engine.start(
            actor,
            RunRequest(
                matter_id=matter,
                workflow_type="ontology_extraction",
                snapshot_id=snapshot_id,
                payload={"version_id": version_id},
            ),
        )

    run_id = await extract(beta)
    assert await engine.run_next() == run_id
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.COMPLETED, run.error
    stored = (await WorkflowStore(database).outputs(run_id))["store"]
    # HAS_HOLDING (two proposals, one item), ADDRESSES, ARGUES by two parties.
    assert len(stored["edge_ids"]) == 4
    assert stored["rejected"] == 2  # ARGUES without a party; a fabricated quotation
    assert (stored["already_stored"], stored["partial"]) == (0, False)
    assert "provisional" in stored["note"]
    assert model.calls == ["ontology_extractor"]

    items = (
        await OntologyRepository(database).items(actor.tenant_id, snapshot_id, ItemQuery())
    ).items
    assert sorted(i.relation.value for i in items) == [
        "ADDRESSES",
        "ARGUES",
        "ARGUES",
        "HAS_HOLDING",
    ]
    assert {i.party for i in items if i.relation.value == "ARGUES"} == {"protester", "intervenor"}
    assert all(i.provisional and i.review_status.value == "unreviewed" for i in items)
    assert all(i.method == "machine_extracted" and i.model_id == "mock-a" for i in items)
    assert all(i.prompt_version == "ontology_extractor@1" for i in items)
    holding = next(i for i in items if i.relation.value == "HAS_HOLDING")
    assert len(holding.quotes) == 2  # both passages' quotations, one item
    assert holding.source_label == "Example Systems Integration, LLC (SYNTHETIC)"  # stored title
    assert holding.applies_from == date(2025, 6, 9)  # the decision date

    # Re-running stores nothing new: same identities, reported as already stored.
    rerun = await extract(beta)
    await engine.run_next()
    again = (await WorkflowStore(database).outputs(rerun))["store"]
    assert sorted(again["edge_ids"]) == sorted(stored["edge_ids"])
    assert again["already_stored"] == 4
    page = await OntologyRepository(database).items(actor.tenant_id, snapshot_id, ItemQuery())
    assert len(page.items) == 4

    # A version outside the run's snapshot is refused before any model call.
    outside = await extract("synthetic:b-999999@0000000000000000")
    calls = len(model.calls)
    await engine.run_next()
    await engine.run_next()  # bounded retry, then failed
    failed = await engine.get_run(actor, outside)
    assert failed.status is RunStatus.FAILED
    assert "not a shared-corpus version of this snapshot" in (failed.error or "")
    assert len(model.calls) == calls


async def test_ontology_extraction_reports_paragraphs_it_could_not_show(
    setup: tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LEX-003 review regression: paragraphs omitted from a batch for size were counted as
    examined, so a partial extraction was reported as complete."""
    engine, actor, matter, snapshot_id, _model = setup
    monkeypatch.setattr("lexgraph.agents.evidence.MAX_EVIDENCE_CHARS", 600)
    versions = await SnapshotRepository(engine._store.database).version_ids(snapshot_id)
    beta = next(v for v in versions if "b-900010" in v)
    run_id = await engine.start(
        actor,
        RunRequest(
            matter_id=matter,
            workflow_type="ontology_extraction",
            snapshot_id=snapshot_id,
            payload={"version_id": beta},
        ),
    )
    await engine.run_next()
    stored = (await WorkflowStore(engine._store.database).outputs(run_id))["store"]
    assert stored["partial"] is True
    assert 0 < stored["paragraphs_examined"] < stored["paragraphs_total"]
    assert "PARTIAL" in stored["note"]


async def test_research_uses_approved_matter_context_and_conversation_history(
    setup: tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel],
) -> None:
    """LEX-004: the planner is shown the matter's approved context and the conversation's
    earlier questions (not the run's own); the package records exactly what was shown; a
    later change to a shown item invalidates the run's approval gate. MOCK model."""
    engine, actor, matter, snapshot_id, model = setup
    database = engine._store.database
    security = SecurityRepository(database)
    store = MatterContextStore(database, security)
    talk = ConversationStore(database, security)

    async def approved(new: NewItem) -> uuid.UUID:
        item = await store.add_item(actor, matter, new)
        decision = Decision(approve=True, subject_sha256=item.content_sha256, note="ok")
        await store.decide(actor, item.item_id, decision)
        return item.item_id

    shown = await approved(
        NewItem(kind=ContextKind.FACT, subject="evaluation", text="The evaluation lacked notes.")
    )
    instruction = await approved(
        NewItem(kind=ContextKind.INSTRUCTION, subject="scope", text="Consider GAO decisions only.")
    )
    proposed = await store.add_item(
        actor, matter, NewItem(kind=ContextKind.FACT, subject="other", text="UNAPPROVED FACT")
    )
    conversation = await talk.create(actor, matter, "Evaluation")
    await talk.add_message(
        actor, conversation.conversation_id, NewMessage(text="Earlier question?")
    )
    question = "Must an agency document its evaluation?"
    run_id = await engine.start(
        actor,
        RunRequest(
            matter_id=matter,
            workflow_type="research",
            snapshot_id=snapshot_id,
            payload={"question": question, "conversation_id": str(conversation.conversation_id)},
        ),
    )
    await talk.add_message(actor, conversation.conversation_id, NewMessage(text=question), run_id)
    later = NewMessage(text="LATER QUESTION?")  # written after the run started
    await talk.add_message(actor, conversation.conversation_id, later)
    assert await engine.run_next() == run_id
    run = await engine.get_run(actor, run_id)
    assert run.status is RunStatus.AWAITING_APPROVAL, run.error

    prompt = model.planner_prompts[-1]
    assert "The evaluation lacked notes." in prompt
    assert "Consider GAO decisions only." in prompt
    assert "Earlier question?" in prompt
    assert "UNAPPROVED FACT" not in prompt
    assert "LATER QUESTION?" not in prompt  # review regression: history is bounded by the run
    assert prompt.count(question) == 1  # its own message is not repeated as history
    async with database.transaction() as conn:
        package = await (
            await conn.execute(
                "SELECT content FROM context_packages WHERE run_id = %s AND step_index = 0",
                (run_id,),
            )
        ).fetchone()
    assert package is not None
    recorded = package["content"]["matter_context"]
    assert recorded["context_version"] == 5
    assert set(recorded["entries"]) >= {str(shown), str(instruction)}
    assert str(proposed.item_id) not in recorded["entries"]
    report = (await WorkflowStore(database).outputs(run_id))["report"]
    assert "matter context version 5" in report["matter_context"]

    # Review regression: approving a correction of a fact the run was shown invalidates the
    # pending approval (the fact stays approved but is withheld from now on).
    await approved(
        NewItem(kind=ContextKind.CORRECTION, subject="Evaluation", text="The notes exist.")
    )
    async with database.transaction() as conn:
        gate = await (
            await conn.execute("SELECT status FROM approval_gates WHERE run_id = %s", (run_id,))
        ).fetchone()
    assert gate is not None
    assert gate["status"] == "invalidated"


async def test_context_changed_mid_run_means_the_gate_is_born_invalidated(
    setup: tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel],
) -> None:
    """Review regression: an item withdrawn after planning but before the gate existed left
    the gate approvable. MOCK model."""
    engine, actor, matter, snapshot_id, model = setup
    database = engine._store.database
    store = MatterContextStore(database, SecurityRepository(database))
    item = await store.add_item(
        actor, matter, NewItem(kind=ContextKind.FACT, subject="s", text="A shown fact.")
    )
    await store.decide(
        actor, item.item_id, Decision(approve=True, subject_sha256=item.content_sha256, note="ok")
    )

    async def withdraw() -> None:
        model.before_synthesis = None
        decision = Decision(approve=False, subject_sha256=item.content_sha256, note="Wrong.")
        await store.decide(actor, item.item_id, decision)

    model.before_synthesis = withdraw
    run_id = await engine.start(
        actor,
        RunRequest(
            matter_id=matter,
            workflow_type="research",
            snapshot_id=snapshot_id,
            payload={"question": "Must an agency document its evaluation?"},
        ),
    )
    await engine.run_next()
    async with database.transaction() as conn:
        gate = await (
            await conn.execute("SELECT status FROM approval_gates WHERE run_id = %s", (run_id,))
        ).fetchone()
    assert gate is not None
    assert gate["status"] == "invalidated"


async def test_plan_packages_are_kept_per_run_and_bad_conversations_fail_as_input(
    setup: tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel],
) -> None:
    """Review regressions: identical plan packages of two runs collided and the second run's
    audit record was dropped; a conversation from elsewhere failed the run as a security
    denial instead of as invalid input. MOCK model."""
    engine, actor, matter, snapshot_id, _model = setup
    database = engine._store.database

    async def research(payload: dict[str, object]) -> uuid.UUID:
        run_id = await engine.start(
            actor,
            RunRequest(
                matter_id=matter, workflow_type="research", snapshot_id=snapshot_id, payload=payload
            ),
        )
        await engine.run_next()
        return run_id

    question = {"question": "Must an agency document its evaluation?"}
    runs = [await research(question), await research(question)]
    async with database.transaction() as conn:
        rows = await (
            await conn.execute(
                "SELECT run_id FROM context_packages WHERE step_index = 0 AND run_id = ANY(%s)",
                (runs,),
            )
        ).fetchall()
    assert sorted(r["run_id"] for r in rows) == sorted(runs)

    stray = await research({**question, "conversation_id": str(uuid.uuid4())})
    await engine.run_next()  # bounded retry, then failed
    failed = await engine.get_run(actor, stray)
    assert failed.status is RunStatus.FAILED
    assert "not in this run's matter" in (failed.error or "")


@pytest.mark.parametrize("workflow", ["brief_verification", "ontology_extraction"])
async def test_cancellation_abandons_the_extraction_call_in_flight(
    setup: tuple[WorkflowEngine, Actor, uuid.UUID, int, RuleBasedModel], workflow: str
) -> None:
    """LEX-012 review: these two calls were awaited to the end after a cancellation."""
    engine, actor, matter, snapshot_id, model = setup
    versions = await SnapshotRepository(engine._store.database).version_ids(snapshot_id)
    brief = {"title": "Synthetic", "text": "Synthetic brief text.\n\n" * 10, "classification": 0}
    payload = brief if workflow == "brief_verification" else {"version_id": versions[0]}
    run_id = await engine.start(
        actor,
        RunRequest(
            matter_id=matter, workflow_type=workflow, snapshot_id=snapshot_id, payload=payload
        ),
    )

    async def cancel_then_hang() -> None:
        await engine.cancel(actor, run_id)
        await asyncio.sleep(60)

    model.before = {"extractor": cancel_then_hang, "ontology_extractor": cancel_then_hang}
    async with asyncio.timeout(15):
        await engine.run_next()
    assert (await engine.get_run(actor, run_id)).status is RunStatus.CANCELLED
