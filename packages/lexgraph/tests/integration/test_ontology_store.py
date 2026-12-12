"""LEX-003 interpretive ontology on live PostgreSQL: isolation, review, immutability,
temporal applicability and the ontology retrieval hop. No model is involved: items are
built directly, as an attorney-authored or already-validated extraction would be."""

import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import psycopg
import pytest
from pydantic import SecretStr

from lexgraph.common.errors import ApprovalError, AuthorizationError
from lexgraph.common.hashing import sha256_text
from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.model import DataClassification
from lexgraph.ingestion.pipeline import AcceptedDocument, NormalizationConfig, normalize_source
from lexgraph.ontology.interpretation import (
    ExtractionProvenance,
    Interpretation,
    Quote,
    SourceVersion,
    resolve,
)
from lexgraph.ontology.repository import ItemQuery, OntologyRepository, ReviewDecision
from lexgraph.ontology.schema import ExtractionMethod, NodeType, RelationType, ReviewStatus
from lexgraph.persistence.corpus import CorpusRepository, _insert_acquisition, _insert_version
from lexgraph.persistence.database import Database
from lexgraph.persistence.snapshots import SnapshotRepository
from lexgraph.policy.classification import ClassificationPolicy
from lexgraph.retrieval.pipeline import RetrievalBackends, RetrievalConfig, RetrievalPipeline
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph.retrieval.types import MetadataFilter, RetrievalMethod
from lexgraph.security.model import Actor, Role
from lexgraph.security.store import NewUser, SecurityRepository

pytestmark = pytest.mark.anyio
FIXTURES = Path(__file__).resolve().parents[4] / "datasets" / "fixtures" / "synthetic"
PASSWORD = "correct horse battery staple"  # noqa: S105 - test-only credential
HUMAN = ExtractionProvenance(method=ExtractionMethod.HUMAN_AUTHORED)
ISSUE = "Adequacy of evaluation documentation"
Store = tuple[int, dict[str, AcceptedDocument], dict[str, Actor]]


def _accepted(
    make_source: Callable[..., SourceDocument],
    name: str,
    key: str,
    classification: DataClassification = DataClassification.PUBLIC,
) -> AcceptedDocument:
    source = make_source(
        (FIXTURES / name).read_text(encoding="utf-8"), source_key=key, classification=classification
    )
    meta = source.metadata.model_copy(
        update={"docket_numbers": (key,), "decision_date": date(2025, 6, 9), "title": key}
    )
    permissive = NormalizationConfig(
        policy=ClassificationPolicy(max_classification=DataClassification.PRIVILEGED)
    )
    outcome = normalize_source(source.model_copy(update={"metadata": meta}), permissive)
    assert isinstance(outcome, AcceptedDocument)
    return outcome


async def _user(security: SecurityRepository, tenant: str, email: str, role: Role) -> Actor:
    await security.create_user(
        None,
        NewUser(tenant_id=tenant, email=email, name=email, role=role, password=SecretStr(PASSWORD)),
    )
    return (await security.login(email, PASSWORD))[1]


@pytest.fixture
async def store(database: Database, make_source: Callable[..., SourceDocument]) -> Store:
    corpus = CorpusRepository(database)
    docs = {
        "alpha": _accepted(make_source, "decision_alpha.txt", "B-900001.2"),
        "beta": _accepted(make_source, "decision_beta.txt", "B-900010"),
    }
    for doc in docs.values():
        await corpus.store_accepted(doc)
    # A CONFIDENTIAL version written before LEX-001 (bypassing the repository's refusal).
    secret = _accepted(
        make_source, "decision_beta.txt", "B-900078", DataClassification.CONFIDENTIAL
    )
    async with database.transaction() as conn:
        await conn.execute(
            "INSERT INTO source_documents (document_id, source_system, source_key)"
            " VALUES (%s, 'synthetic', 'b-900078')",
            (secret.version.document_id,),
        )
        await _insert_version(conn, secret)
        await _insert_acquisition(conn, secret.version)
    docs["secret"] = secret
    versions = [d.version.version_id for d in docs.values()]
    snapshot = await SnapshotRepository(database).create("ontology", versions)
    security = SecurityRepository(database)
    actors = {}
    for tenant in ("firm-a", "firm-b"):
        await security.create_tenant(tenant, tenant)
    actors["a"] = await _user(security, "firm-a", "atty@a.example", Role.ATTORNEY)
    actors["viewer"] = await _user(security, "firm-a", "viewer@a.example", Role.VIEWER)
    actors["b"] = await _user(security, "firm-b", "atty@b.example", Role.ATTORNEY)
    return snapshot.snapshot_id, docs, actors


def _first_sentence(doc: AcceptedDocument, contains: str) -> Quote:
    paragraph = next(p for p in doc.version.paragraphs if contains in p.text)
    end = paragraph.text.index(".") + 1
    return Quote(evidence_id=f"{paragraph.paragraph_id}:0-{end}", quote=paragraph.text[:end])


def _holding_and_issue(doc: AcceptedDocument, holding: str, contains: str) -> list[Interpretation]:
    quote = (_first_sentence(doc, contains),)
    return [
        Interpretation(
            relation=RelationType.HAS_HOLDING,
            source_type=NodeType.DECISION,
            target_type=NodeType.HOLDING,
            target_label=holding,
            quotes=quote,
        ),
        Interpretation(
            relation=RelationType.ADDRESSES,
            source_type=NodeType.HOLDING,
            source_label=holding,
            target_type=NodeType.LEGAL_ISSUE,
            target_label=ISSUE,
            quotes=quote,
        ),
    ]


async def _put(
    repo: OntologyRepository, tenant: str, doc: AcceptedDocument, items: list[Interpretation]
) -> list[str]:
    source = SourceVersion(
        version_id=doc.version.version_id,
        document_id=doc.version.document_id,
        decision_date=doc.version.metadata.decision_date,
    )
    now = datetime.now(UTC)
    resolved = [resolve(i, source, HUMAN, now) for i in items]
    await repo.store(tenant, resolved)
    return [r.identity for r in resolved]


async def test_items_are_tenant_snapshot_and_public_scoped(
    database: Database, store: Store
) -> None:
    snapshot_id, docs, _actors = store
    repo = OntologyRepository(database)
    beta = await _put(
        repo, "firm-a", docs["beta"], _holding_and_issue(docs["beta"], "H", "documented")
    )
    assert (
        await _put(
            repo, "firm-a", docs["beta"], _holding_and_issue(docs["beta"], "H", "documented")
        )
        == beta
    )
    await _put(
        repo, "firm-a", docs["secret"], _holding_and_issue(docs["secret"], "S", "documented")
    )

    visible = (await repo.items("firm-a", snapshot_id, ItemQuery())).items
    assert sorted(i.edge_id for i in visible) == sorted(beta)  # idempotent; secret withheld
    assert all(i.provisional for i in visible)
    assert (await repo.items("firm-b", snapshot_id, ItemQuery())).items == []  # other tenant
    other = await SnapshotRepository(database).create(
        "alpha-only", [docs["alpha"].version.version_id]
    )
    assert (
        await repo.items("firm-a", other.snapshot_id, ItemQuery())
    ).items == []  # other snapshot
    by_issue = (
        await repo.items("firm-a", snapshot_id, ItemQuery(node_key=visible[0].target_key))
    ).items
    assert by_issue
    assert (await repo.items("firm-a", snapshot_id, ItemQuery(as_of=date(2020, 1, 1)))).items == []
    assert (
        len((await repo.items("firm-a", snapshot_id, ItemQuery(as_of=date(2026, 1, 1)))).items) == 2
    )


async def test_review_is_attorney_only_hash_bound_and_audited(
    database: Database, store: Store
) -> None:
    snapshot_id, docs, actors = store
    repo = OntologyRepository(database)
    edge_id = (
        await _put(
            repo, "firm-a", docs["beta"], _holding_and_issue(docs["beta"], "H", "documented")
        )
    )[0]
    (item,) = [
        i
        for i in (await repo.items("firm-a", snapshot_id, ItemQuery())).items
        if i.edge_id == edge_id
    ]
    approve = ReviewDecision(approve=True, subject_sha256=item.content_sha256, note="Checked.")
    with pytest.raises(AuthorizationError):
        await repo.review(actors["viewer"], snapshot_id, edge_id, approve)
    with pytest.raises(AuthorizationError, match="not found"):
        await repo.review(actors["b"], snapshot_id, edge_id, approve)  # other tenant
    stale = approve.model_copy(update={"subject_sha256": sha256_text("something else")})
    with pytest.raises(ApprovalError, match="changed"):
        await repo.review(actors["a"], snapshot_id, edge_id, stale)
    reviewed = await repo.review(actors["a"], snapshot_id, edge_id, approve)
    assert reviewed.review_status is ReviewStatus.APPROVED
    assert not reviewed.provisional
    with pytest.raises(ApprovalError, match="already approved"):
        await repo.review(actors["a"], snapshot_id, edge_id, approve)
    async with database.transaction() as conn:
        actions = await (
            await conn.execute(
                "SELECT action FROM audit_log WHERE target = %s ORDER BY created_at", (edge_id,)
            )
        ).fetchall()
    assert [r["action"] for r in actions] == ["ontology.approved"]


async def test_item_content_is_immutable(database: Database, store: Store) -> None:
    _snapshot_id, docs, _actors = store
    edge_id = (
        await _put(
            OntologyRepository(database),
            "firm-a",
            docs["beta"],
            _holding_and_issue(docs["beta"], "H", "documented"),
        )
    )[0]
    # Regression (LEX-003 review): provenance and the paragraph index were not covered.
    for change in (
        "party = 'agency'",
        "model_id = 'other'",
        "paragraph_ids = '{x}'",
        "target_type = 'Argument'",
        "extraction_run_id = gen_random_uuid()",
    ):
        with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="immutable"):
            async with database.transaction() as conn:
                await conn.execute(
                    f"UPDATE ontology_edges SET {change} WHERE edge_id = %s",  # noqa: S608 - test constants
                    (edge_id,),
                )


async def test_listing_pages_and_reports_truncation(database: Database, store: Store) -> None:
    """Regression (LEX-003 review): a list cut at its limit gave no sign that more existed."""
    snapshot_id, docs, _actors = store
    repo = OntologyRepository(database)
    await _put(repo, "firm-a", docs["beta"], _holding_and_issue(docs["beta"], "H", "documented"))
    first = await repo.items("firm-a", snapshot_id, ItemQuery(limit=1))
    second = await repo.items("firm-a", snapshot_id, ItemQuery(limit=1, offset=1))
    assert (len(first.items), first.truncated) == (1, True)
    assert (len(second.items), second.truncated) == (1, False)
    assert first.items[0].edge_id != second.items[0].edge_id


async def test_one_interpretation_is_stored_once_whatever_its_evidence(
    database: Database, store: Store
) -> None:
    """Regression (LEX-003 review): identity included the evidence, so re-quoting the same
    holding stored a duplicate; the same argument by two parties collided into one."""
    snapshot_id, docs, _actors = store
    repo = OntologyRepository(database)
    first = _holding_and_issue(docs["beta"], "H", "documented")
    requoted = [
        i.model_copy(update={"quotes": (_first_sentence(docs["beta"], "."),)}) for i in first
    ]
    ids = await _put(repo, "firm-a", docs["beta"], first)
    assert await _put(repo, "firm-a", docs["beta"], requoted) == ids
    assert len((await repo.items("firm-a", snapshot_id, ItemQuery())).items) == 2
    argument = Interpretation(
        relation=RelationType.ARGUES,
        source_type=NodeType.DECISION,
        target_type=NodeType.ARGUMENT,
        target_label="The evaluation was unreasonable.",
        party="protester",
        quotes=(_first_sentence(docs["beta"], "documented"),),
    )
    both = [argument, argument.model_copy(update={"party": "intervenor"})]
    assert len(set(await _put(repo, "firm-a", docs["beta"], both))) == 2


async def test_ontology_hop_follows_approved_shared_issues_only(
    database: Database, store: Store
) -> None:
    snapshot_id, docs, actors = store
    repo = OntologyRepository(database)
    await _put(repo, "firm-a", docs["alpha"], _holding_and_issue(docs["alpha"], "HA", "."))
    await _put(repo, "firm-a", docs["beta"], _holding_and_issue(docs["beta"], "HB", "documented"))
    items = (await repo.items("firm-a", snapshot_id, ItemQuery())).items
    addresses = [i for i in items if i.relation is RelationType.ADDRESSES]
    assert len({i.target_key for i in addresses}) == 1  # one shared issue node
    seed = next(i for i in addresses if i.document_id == docs["alpha"].version.document_id)
    other = next(i for i in addresses if i.document_id == docs["beta"].version.document_id)
    pg = PostgresRetrieval(database)
    any_filter = MetadataFilter()

    async def hop(tenant: str) -> list[str]:
        hits = await pg.ontology_hop(
            [_paragraph(seed.evidence_ids[0])], tenant, snapshot_id, any_filter, 10
        )
        return [h.paragraph_id for h in hits]

    assert await hop("firm-a") == []  # unreviewed items are never followed
    for item in (seed, other):
        decision = ReviewDecision(approve=True, subject_sha256=item.content_sha256, note="ok")
        await repo.review(actors["a"], snapshot_id, item.edge_id, decision)
    assert await hop("firm-a") == [_paragraph(other.evidence_ids[0])]
    assert await hop("firm-b") == []  # another tenant's approvals are not followed

    pipeline = RetrievalPipeline(
        RetrievalBackends(pg),
        RetrievalConfig(dense=False, citation_lookup=False, ontology_hop=True, expansion_seeds=50),
    )
    _passages, trace = await pipeline.retrieve(
        ["evaluation"], snapshot_id, any_filter, tenant_id="firm-a"
    )
    assert RetrievalMethod.ONTOLOGY in trace.methods_requested
    assert not trace.degraded
    # LEX-005 review regression: without a tenant the hop cannot run, and the trace says so.
    _passages, untenanted = await pipeline.retrieve(["evaluation"], snapshot_id, any_filter)
    assert untenanted.failures[RetrievalMethod.ONTOLOGY] == "not run: no tenant scope"


def _paragraph(evidence_id: str) -> str:
    return evidence_id.rsplit(":", 1)[0]


async def test_unknown_tenant_cannot_store(database: Database, store: Store) -> None:
    _snapshot_id, docs, _actors = store
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await _put(
            OntologyRepository(database),
            f"nobody-{uuid.uuid4().hex[:6]}",
            docs["beta"],
            _holding_and_issue(docs["beta"], "H", "documented"),
        )
