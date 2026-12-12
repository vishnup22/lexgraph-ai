"""Live API tests: real PostgreSQL behind the full FastAPI stack, MOCKED model backend.

Skipped with a reason when PostgreSQL is unavailable (``LEXGRAPH_REQUIRE_INTEGRATION=1``
turns that into a failure). The mock model returns minimal schema-valid JSON per prompt
type; nothing here measures model quality.
"""

import asyncio
import hashlib
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from lexgraph.common.hashing import sha256_text
from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.model import DataClassification, DocumentMetadata, Provenance
from lexgraph.gateway.client import ChatRequest, ChatResult
from lexgraph.gateway.config import ModelRoute
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source
from lexgraph.ontology.interpretation import (
    ExtractionProvenance,
    Interpretation,
    Quote,
    SourceVersion,
    resolve,
)
from lexgraph.ontology.repository import OntologyRepository
from lexgraph.ontology.schema import ExtractionMethod, NodeType, RelationType
from lexgraph.security.model import Role
from lexgraph.security.store import NewUser
from lexgraph.workflows.model import MAX_RUN_INPUT_TOKENS, BudgetLimits
from lexgraph_api import routes_auth
from lexgraph_api.app import create_app
from lexgraph_api.container import Container, build_container
from lexgraph_api.deps import RateLimiter
from lexgraph_api.settings import Environment, Settings

FIXTURES = Path(__file__).resolve().parents[3] / "datasets" / "fixtures" / "synthetic"
PASSWORD = "correct horse battery staple"  # noqa: S105 - test-only credential
CSRF = {"X-LexGraph-CSRF": "1"}
LOOP = {"loop_factory": asyncio.SelectorEventLoop}  # psycopg async needs a selector loop


class MinimalModel:
    """MOCK chat backend returning minimal valid JSON for each prompt type."""

    async def complete(self, route: ModelRoute, request: ChatRequest) -> ChatResult:
        if "You plan legal research" in request.system:
            body: dict[str, Any] = {"issues": ["issue"], "queries": ["evaluation documented"]}
        else:
            body = {"assertions": [], "unanswered": ["not determinable from mock"]}
        return ChatResult(
            text=json.dumps(body),
            model_id=route.model_id,
            input_tokens=1,
            output_tokens=1,
            latency_ms=1,
            finish_reason="stop",
            attempts=1,
        )


def _source(name: str, key: str, decided: date) -> SourceDocument:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return SourceDocument(
        source_key=key,
        raw_text=text,
        metadata=DocumentMetadata(
            title=f"{key} (SYNTHETIC)",
            tribunal="GAO",
            jurisdiction="US-federal",
            document_type="decision",
            decision_date=decided,
            docket_numbers=(key,),
        ),
        provenance=Provenance(
            source_system="synthetic",
            source_url=None,
            acquired_at=datetime(2026, 12, 8, tzinfo=UTC),
            acquisition_method="fixture",
            license="CC0-1.0",
            raw_sha256=sha256_text(text),
            is_synthetic=True,
        ),
        classification=DataClassification.PUBLIC,
    )


async def _seed(container: Container) -> None:
    security = container.security
    await security.create_tenant("firm-a", "A")
    await security.create_tenant("firm-b", "B")
    for tenant, email, role in [
        ("firm-a", "atty@a.example", Role.ATTORNEY),
        ("firm-a", "admin@a.example", Role.ADMIN),
        ("firm-b", "atty@b.example", Role.ATTORNEY),
    ]:
        await security.create_user(
            None,
            NewUser(
                tenant_id=tenant, email=email, name=email, role=role, password=SecretStr(PASSWORD)
            ),
        )
    versions = []
    for name, key, decided in [
        ("decision_alpha.txt", "B-900001.2", date(2026, 3, 3)),
        ("decision_beta.txt", "B-900010", date(2025, 6, 9)),
    ]:
        outcome = normalize_source(_source(name, key, decided))
        assert isinstance(outcome, AcceptedDocument)
        await container.corpus.store_accepted(outcome)
        versions.append(outcome.version.version_id)
    snapshot = await container.snapshots.create("api-test", versions)
    await container.snapshots.activate(snapshot.snapshot_id)
    await _seed_interpretation(container, outcome)  # outcome: beta, the last stored


async def _seed_interpretation(container: Container, beta: AcceptedDocument) -> None:
    """One attorney-authored, unreviewed interpretation of beta for firm-a (LEX-003)."""
    paragraph = next(p for p in beta.version.paragraphs if "documented" in p.text)
    item = Interpretation(
        relation=RelationType.HAS_HOLDING,
        source_type=NodeType.DECISION,
        target_type=NodeType.HOLDING,
        target_label="The evaluation record must be documented.",
        quotes=(Quote(evidence_id=f"{paragraph.paragraph_id}:0-10", quote=paragraph.text[:10]),),
    )
    source = SourceVersion(
        version_id=beta.version.version_id,
        document_id=beta.version.document_id,
        decision_date=beta.version.metadata.decision_date,
    )
    human = ExtractionProvenance(method=ExtractionMethod.HUMAN_AUTHORED)
    await OntologyRepository(container.database).store(
        "firm-a", [resolve(item, source, human, datetime.now(UTC))]
    )


@pytest.fixture(autouse=True)
def fresh_login_limiter(monkeypatch: pytest.MonkeyPatch) -> None:
    """The login limiter is process-wide; each test gets its own (same limits) so that the
    number of logins in one test cannot make another fail with 429."""
    monkeypatch.setattr(
        routes_auth, "_login_limiter", RateLimiter(capacity=10, per_second=10 / 300)
    )


@pytest.fixture
def client(database_url: str, tmp_path: Path) -> Iterator[TestClient]:
    routes = tmp_path / "routes.json"
    route = {"base_url": "https://models.invalid/v1", "model_id": "mock-a"}
    roles = [
        "research_planner",
        "assertion_extractor",
        "evidence_verifier",
        "opposing_counsel",
        "synthesizer",
        "ontology_extractor",
    ]
    config = {role: route for role in roles}
    config["evidence_verifier"] = {**route, "model_id": "mock-b"}
    routes.write_text(json.dumps({"routes": config}), encoding="utf-8")
    settings = Settings(
        environment=Environment.TEST,
        database_url=SecretStr(database_url),
        model_routes_path=routes,
        secure_cookies=False,
    )

    async def factory(s: Settings) -> Container:
        container = await build_container(s, chat=MinimalModel())
        await _seed(container)
        return container

    with TestClient(create_app(settings, factory), backend_options=LOOP) as test_client:
        yield test_client


def login(client: TestClient, email: str) -> None:
    response = client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}, headers=CSRF
    )
    assert response.status_code == 200, response.text


def test_readiness_and_authentication(client: TestClient) -> None:
    ready = client.get("/readyz").json()
    assert ready["status"] == "ready"
    assert ready["checks"] == {
        "database": "ok",
        "model_gateway": "ok",
        "graph": "not_configured",
        "dense_retrieval": "not_configured",
    }
    assert client.get("/api/auth/me").status_code == 401
    no_csrf = client.post("/api/auth/login", json={"email": "atty@a.example", "password": PASSWORD})
    assert no_csrf.status_code == 403
    bad = client.post(
        "/api/auth/login",
        json={"email": "atty@a.example", "password": "wrong-password!"},
        headers=CSRF,
    )
    assert bad.status_code == 401
    login(client, "atty@a.example")
    me = client.get("/api/auth/me").json()
    assert me["role"] == "attorney"
    assert "approve_output" in me["permissions"]
    assert client.post("/api/matters", json={"name": "x"}).status_code == 403  # CSRF required
    assert client.post("/api/auth/logout", headers=CSRF).status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_research_run_through_gate(client: TestClient) -> None:
    login(client, "atty@a.example")
    matter = client.post("/api/matters", json={"name": "Synthetic"}, headers=CSRF).json()[
        "matter_id"
    ]
    started = client.post(
        f"/api/matters/{matter}/runs",
        headers=CSRF,
        json={
            "workflow_type": "research",
            "payload": {"question": "Must an evaluation be documented?"},
        },
    )
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    engine = client.app.state.container.engine  # type: ignore[attr-defined]
    assert client.portal.call(engine.run_next) is not None  # type: ignore[union-attr]
    detail = client.get(f"/api/runs/{run_id}").json()
    assert detail["run"]["status"] == "awaiting_approval"
    assert [s["step_name"] for s in detail["steps"]][-1] == "report"
    gate = detail["gates"][0]
    assert gate["subject_sha256"] == detail["steps"][-1]["output_sha256"]
    decision = client.post(
        f"/api/gates/{gate['gate_id']}/decision",
        headers=CSRF,
        json={"approve": True, "subject_sha256": gate["subject_sha256"], "rationale": "Reviewed."},
    )
    assert decision.json() == {"status": "approved"}
    client.portal.call(engine.run_next)  # type: ignore[union-attr]
    assert client.get(f"/api/runs/{run_id}").json()["run"]["status"] == "completed"
    assert [r["run_id"] for r in client.get(f"/api/matters/{matter}/runs").json()] == [run_id]

    client.post("/api/auth/logout", headers=CSRF)
    login(client, "atty@b.example")
    assert client.get(f"/api/runs/{run_id}").status_code == 404  # other tenant
    assert client.get(f"/api/matters/{matter}/runs").status_code == 404


def test_upload_classification_budget_ceiling_and_denial_audit(client: TestClient) -> None:
    """LEX-001 F6, F14 and F15 at the HTTP boundary."""
    login(client, "atty@a.example")
    matter = client.post("/api/matters", json={"name": "Synthetic"}, headers=CSRF).json()[
        "matter_id"
    ]
    brief = {"title": "Synthetic brief", "text": "Synthetic brief text. " * 12}

    def start(payload: dict[str, Any], **extra: Any) -> Any:
        body = {"workflow_type": "brief_verification", "payload": payload, **extra}
        return client.post(f"/api/matters/{matter}/runs", headers=CSRF, json=body)

    unlabelled = start(brief)
    assert unlabelled.status_code == 422, unlabelled.text  # F6: no default classification
    assert "classification" in unlabelled.text
    refused = start({**brief, "classification": 2})
    assert refused.status_code == 422
    assert "CONFIDENTIAL exceeds admitted PUBLIC" in refused.json()["detail"]
    unbounded = start({**brief, "classification": 0}, limits={"max_input_tokens": 10**9})
    assert unbounded.status_code == 422  # F14: rejected, not clamped
    # Second pass: within the hard ceiling but above this deployment's (default 60 calls).
    over_deployment = start({**brief, "classification": 0}, limits={"max_calls": 61})
    assert over_deployment.status_code == 422
    assert "exceeds the deployment limit" in over_deployment.json()["detail"]
    assert client.get(f"/api/matters/{matter}/runs").json() == []  # nothing persisted
    missing = "00000000-0000-0000-0000-000000000000"
    assert client.get(f"/api/matters/{missing}/runs").status_code == 404
    client.post("/api/auth/logout", headers=CSRF)
    wrong = {"email": "atty@a.example", "password": "wrong password!!"}
    assert client.post("/api/auth/login", json=wrong, headers=CSRF).status_code == 401

    login(client, "admin@a.example")
    entries = client.get("/api/admin/audit").json()
    denied = [e for e in entries if e["action"] == "security.denied"]
    reasons = [e["detail"]["reason"] for e in denied]
    assert any(r.startswith("PolicyViolationError: model_inference denied") for r in reasons)
    assert any(r == "AuthorizationError: matter not found" for r in reasons)
    assert any("exceeds the deployment limit" in r for r in reasons)
    assert all(e["actor_id"] and e["correlation_id"] for e in denied)
    assert f"GET /api/matters/{missing}/runs" in [e["target"] for e in denied]
    assert "session.login_failed" in [e["action"] for e in entries]
    login(client, "atty@b.example")  # another tenant's auditors never see these records
    assert client.get("/api/admin/audit").status_code == 403


def test_reader_evidence_search_and_admin(client: TestClient) -> None:
    login(client, "admin@a.example")
    hits = client.get("/api/search", params={"q": "organizational conflict of interest"}).json()
    assert hits["hits"][0]["document_id"] == "synthetic:b-900010"
    version_id = hits["hits"][0]["version_id"]
    document = client.get(f"/api/documents/{version_id}").json()
    assert document["is_synthetic"] is True
    # LEX-002: every hit carries its source offsets and text hash (the offsets themselves are
    # checked against the stored raw text in the library's integration tests).
    top = hits["hits"][0]
    source = next(p for p in document["paragraphs"] if p["paragraph_id"] == top["paragraph_id"])
    assert top["text"] == source["text"]
    assert top["end"] - top["start"] == len(top["text"])
    assert top["text_sha256"] == hashlib.sha256(top["text"].encode()).hexdigest()
    assert hits["trace"]["coverage"]["snapshot_versions"] >= 1
    cited = [c for p in document["paragraphs"] for c in p["citations"]]
    assert any(c["key"] == "far:9.505" for c in cited)
    paragraph = document["paragraphs"][3]
    # Evidence ids contain '#', so clients must percent-encode them in URLs.
    encoded = quote(f"{paragraph['paragraph_id']}:0-10", safe="")
    evidence = client.get(f"/api/evidence/{encoded}").json()
    assert evidence["text"] == paragraph["text"][:10]
    assert client.get("/api/evidence/not-an-id").status_code == 404
    assert client.get("/api/documents/synthetic:missing@0000000000000000").status_code == 404
    assert client.get("/api/graph/neighbors", params={"key": "x"}).status_code == 503

    created = client.post(
        "/api/admin/users",
        headers=CSRF,
        json={"email": "para@a.example", "name": "P", "role": "paralegal", "password": PASSWORD},
    )
    assert created.status_code == 201
    actions = [entry["action"] for entry in client.get("/api/admin/audit").json()]
    assert "user.create" in actions
    assert all(entry["correlation_id"] for entry in client.get("/api/admin/audit").json()[:1])
    assert (
        client.post(
            "/api/matters/00000000-0000-0000-0000-000000000000/runs",
            headers=CSRF,
            json={"workflow_type": "research", "payload": {}},
        ).status_code
        == 403
    )


def test_membership_cancel_rewind_and_not_found(client: TestClient) -> None:
    login(client, "admin@a.example")
    created = client.post(
        "/api/admin/users",
        headers=CSRF,
        json={"email": "para@a.example", "name": "P", "role": "paralegal", "password": PASSWORD},
    )
    paralegal_id = created.json()["user_id"]
    client.post("/api/auth/logout", headers=CSRF)

    login(client, "atty@a.example")
    matter = client.post("/api/matters", json={"name": "M"}, headers=CSRF).json()["matter_id"]
    assert [m["matter_id"] for m in client.get("/api/matters").json()] == [matter]
    added = client.post(
        f"/api/matters/{matter}/members", headers=CSRF, json={"user_id": paralegal_id}
    )
    assert added.status_code == 204
    run_id = client.post(
        f"/api/matters/{matter}/runs",
        headers=CSRF,
        json={
            "workflow_type": "research",
            "payload": {"question": "A sufficiently long question?"},
        },
    ).json()["run_id"]
    assert client.post(f"/api/runs/{run_id}/cancel", headers=CSRF).status_code == 204
    assert client.get(f"/api/runs/{run_id}").json()["run"]["status"] == "cancelled"
    rewind = client.post(f"/api/runs/{run_id}/rewind", headers=CSRF, json={"step_index": 0})
    assert rewind.status_code == 409
    missing = "00000000-0000-0000-0000-000000000001"
    assert client.get(f"/api/runs/{missing}").status_code == 404
    client.post("/api/auth/logout", headers=CSRF)

    login(client, "para@a.example")  # matter member: can view, cannot approve
    assert client.get(f"/api/runs/{run_id}").status_code == 200
    assert "approve_output" not in client.get("/api/auth/me").json()["permissions"]


def test_workflow_routes_without_model_gateway(database_url: str) -> None:
    settings = Settings(
        environment=Environment.TEST, database_url=SecretStr(database_url), secure_cookies=False
    )

    async def factory(s: Settings) -> Container:
        container = await build_container(s)
        await _seed(container)
        return container

    with TestClient(create_app(settings, factory), backend_options=LOOP) as bare:
        assert bare.get("/readyz").json()["checks"]["model_gateway"] == "not_configured"
        login(bare, "atty@a.example")
        matter = bare.post("/api/matters", json={"name": "M"}, headers=CSRF).json()["matter_id"]
        started = bare.post(
            f"/api/matters/{matter}/runs",
            headers=CSRF,
            json={"workflow_type": "research", "payload": {}},
        )
        assert started.status_code == 503
        assert bare.post(f"/api/runs/{matter}/cancel", headers=CSRF).status_code == 503


def test_deployment_budget_ceiling_is_bounded_by_the_hard_ceiling() -> None:
    """LEX-001 second pass: operators set the ceiling; it cannot exceed the hard ceiling."""
    settings = Settings.from_env({"LEXGRAPH_MAX_RUN_CALLS": "100"})
    assert settings.run_budget_ceiling.max_calls == 100
    assert Settings().run_budget_ceiling == BudgetLimits()  # default: the default budget
    with pytest.raises(ValidationError):
        Settings.from_env({"LEXGRAPH_MAX_RUN_INPUT_TOKENS": str(MAX_RUN_INPUT_TOKENS + 1)})


def test_ontology_items_and_attorney_review(client: TestClient) -> None:
    """LEX-003: items are tenant-scoped and provisional until an attorney approves the exact
    content they saw; admins can read but not approve."""
    assert client.get("/api/ontology/items").status_code == 401
    login(client, "atty@b.example")
    assert client.get("/api/ontology/items").json()["items"] == []  # other tenant
    login(client, "admin@a.example")
    (view,) = client.get("/api/ontology/items").json()["items"]
    assert view["provisional"] is True
    assert view["item"]["review_status"] == "unreviewed"
    edge_id, sha = view["item"]["edge_id"], view["item"]["content_sha256"]
    body = {"approve": True, "subject_sha256": sha, "note": "Matches the decision."}
    url = f"/api/ontology/items/{edge_id}/review"
    assert client.post(url, json=body, headers=CSRF).status_code == 403  # admin cannot approve
    login(client, "atty@a.example")
    stale = {**body, "subject_sha256": "0" * 64}
    assert client.post(url, json=stale, headers=CSRF).status_code == 409
    assert client.post(url, json={**body, "subject_sha256": "x"}, headers=CSRF).status_code == 422
    assert client.post(url, json=body).status_code == 403  # CSRF header required
    decided = client.post(url, json=body, headers=CSRF)
    assert decided.status_code == 200, decided.text
    assert decided.json()["provisional"] is False
    approved = client.get("/api/ontology/items", params={"review_status": "approved"}).json()
    assert [v["item"]["edge_id"] for v in approved["items"]] == [edge_id]
    assert (
        client.get("/api/ontology/items", params={"review_status": "rejected"}).json()["items"]
        == []
    )
    unknown = client.post("/api/ontology/items/nope/review", json=body, headers=CSRF)
    assert unknown.status_code == 404


def test_matter_context_and_conversations(client: TestClient) -> None:
    """LEX-004: propose, approve, preview and version matter context; a conversation message
    can start a follow-up research run; other tenants see nothing."""
    login(client, "atty@a.example")
    matter = client.post("/api/matters", json={"name": "Context"}, headers=CSRF).json()["matter_id"]
    item = {"kind": "fact", "subject": "Award date", "text": "The award was made on May 3."}
    created = client.post(f"/api/matters/{matter}/context", json=item, headers=CSRF)
    assert created.status_code == 201, created.text
    proposed = created.json()
    assert proposed["status"] == "proposed"
    bad = {**item, "evidence_ids": ["not an evidence id"]}
    assert client.post(f"/api/matters/{matter}/context", json=bad, headers=CSRF).status_code == 422
    decision = {"approve": True, "subject_sha256": proposed["content_sha256"], "note": "Checked."}
    url = f"/api/context/{proposed['item_id']}/decision"
    assert client.post(url, json=decision, headers=CSRF).json()["status"] == "approved"
    assert client.post(url, json=decision, headers=CSRF).status_code == 409  # already decided

    view = client.get(f"/api/matters/{matter}/context").json()
    assert (view["context_version"], view["conflicts"]) == (2, [])
    earlier = client.get(f"/api/matters/{matter}/context", params={"at_version": 1}).json()
    assert earlier["items"][0]["status"] == "proposed"
    preview = client.get(
        f"/api/matters/{matter}/context/preview", params={"role": "researcher", "query": "award"}
    ).json()
    assert "The award was made on May 3." in preview["rendered"]
    verifier = client.get(
        f"/api/matters/{matter}/context/preview", params={"role": "verifier"}
    ).json()
    assert verifier["context"]["entries"] == []  # facts are not shown to the verifier

    conversation = client.post(
        f"/api/matters/{matter}/conversations", json={"title": "Award"}, headers=CSRF
    ).json()
    messages_url = f"/api/conversations/{conversation['conversation_id']}/messages"
    question = {"text": "Was the protest timely after the award?", "research": True}
    posted = client.post(messages_url, json=question, headers=CSRF)
    assert posted.status_code == 201, posted.text
    run_id = posted.json()["run_id"]
    assert posted.json()["message"]["run_id"] == run_id
    assert posted.json()["message"]["context_version"] == 2
    too_short = client.post(messages_url, json={"text": "Why?", "research": True}, headers=CSRF)
    assert too_short.status_code == 422  # the research question is validated before any run
    # Review regression: an invalid reply link is refused before any run is started.
    runs_before = len(client.get(f"/api/matters/{matter}/runs").json())
    stray = {**question, "in_reply_to": str(uuid.uuid4())}
    assert client.post(messages_url, json=stray, headers=CSRF).status_code == 422
    assert len(client.get(f"/api/matters/{matter}/runs").json()) == runs_before
    page = client.get(messages_url).json()
    assert [m["text"] for m in page["messages"]] == [question["text"]]
    assert page["truncated"] is False
    listed = client.get(f"/api/matters/{matter}/conversations").json()
    assert [c["title"] for c in listed] == ["Award"]

    login(client, "atty@b.example")
    assert client.get(f"/api/matters/{matter}/context").status_code == 404
    assert client.get(messages_url).status_code == 404
    assert client.post(url, json=decision, headers=CSRF).status_code == 404
