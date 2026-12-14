"""Live PostgreSQL tests for WP03b (corpus storage, ingestion, snapshots)."""

from collections.abc import Callable

import psycopg
import pytest
from psycopg.types.json import Jsonb

from lexgraph.common.errors import IntegrityError, InvalidTextError, PolicyViolationError
from lexgraph.documents.builder import SourceDocument
from lexgraph.documents.model import DataClassification
from lexgraph.ingestion.pipeline import AcceptedDocument, NormalizationConfig, normalize_source
from lexgraph.persistence.corpus import (
    CorpusRepository,
    StoreStatus,
    _insert_acquisition,
    _insert_version,
)
from lexgraph.persistence.database import Database
from lexgraph.persistence.ingest import ingest_sources
from lexgraph.persistence.migrations import apply_migrations
from lexgraph.persistence.snapshots import SnapshotError, SnapshotRepository
from lexgraph.policy.classification import ClassificationPolicy
from lexgraph.retrieval.postgres import PostgresRetrieval
from lexgraph.retrieval.types import MetadataFilter
from lexgraph.verification.lookup import SnapshotDecisionLookup

pytestmark = pytest.mark.anyio
SourceFactory = Callable[..., SourceDocument]


def _accepted(source: SourceDocument) -> AcceptedDocument:
    outcome = normalize_source(source)
    assert isinstance(outcome, AcceptedDocument)
    return outcome


async def _count(db: Database, table: str) -> int:
    async with db.transaction() as conn:
        query = psycopg.sql.SQL("SELECT count(*) AS n FROM {}").format(
            psycopg.sql.Identifier(table)
        )
        row = await (await conn.execute(query)).fetchone()
    assert row is not None
    return int(row["n"])


async def test_migrations_are_idempotent(database: Database) -> None:
    assert await apply_migrations(database) == []


async def test_store_and_reload_round_trip(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    repo = CorpusRepository(database)
    accepted = _accepted(make_source(alpha_text))
    outcome = await repo.store_accepted(accepted)
    assert outcome.status is StoreStatus.STORED
    loaded = await repo.load_version(accepted.version.version_id)
    assert loaded == accepted.version
    assert await _count(database, "citations") == len(accepted.citations)
    assert await repo.load_version("synthetic:none@" + "0" * 16) is None


async def test_restore_is_idempotent_and_records_acquisitions(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    repo = CorpusRepository(database)
    accepted = _accepted(make_source(alpha_text))
    await repo.store_accepted(accepted)
    again = await repo.store_accepted(accepted)
    assert again.status is StoreStatus.ALREADY_PRESENT
    assert await _count(database, "document_versions") == 1
    assert await _count(database, "acquisitions") == 1
    later = accepted.version.provenance.model_copy(
        update={"acquired_at": accepted.version.provenance.acquired_at.replace(year=2027)}
    )
    reacquired = accepted.model_copy(
        update={"version": accepted.version.model_copy(update={"provenance": later})}
    )
    await repo.store_accepted(reacquired)
    assert await _count(database, "acquisitions") == 2
    reloaded = await repo.load_version(accepted.version.version_id)
    assert reloaded is not None
    assert reloaded.provenance == accepted.version.provenance  # earliest acquisition


async def test_source_text_is_immutable_in_the_database(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    repo = CorpusRepository(database)
    accepted = _accepted(make_source(alpha_text))
    await repo.store_accepted(accepted)
    for statement in (
        "UPDATE document_versions SET raw_text = 'tampered'",
        "UPDATE paragraphs SET text = 'tampered'",
    ):
        with pytest.raises(psycopg.errors.IntegrityConstraintViolation, match="immutable"):
            async with database.transaction() as conn:
                await conn.execute(statement.encode())


async def test_hash_collision_is_detected(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    repo = CorpusRepository(database)
    accepted = _accepted(make_source(alpha_text))
    await repo.store_accepted(accepted)
    async with database.transaction() as conn:
        await conn.execute(
            "ALTER TABLE document_versions DISABLE TRIGGER document_versions_immutable"
        )
        await conn.execute("UPDATE document_versions SET content_sha256 = repeat('0', 64)")
        await conn.execute(
            "ALTER TABLE document_versions ENABLE TRIGGER document_versions_immutable"
        )
    with pytest.raises(IntegrityError, match="hash collision"):
        await repo.store_accepted(accepted)


async def test_exact_duplicates_are_recorded(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    repo = CorpusRepository(database)
    first = await repo.store_accepted(_accepted(make_source(alpha_text)))
    second = await repo.store_accepted(_accepted(make_source(alpha_text, source_key="B-900099")))
    assert second.duplicate_of == (first.version_id,)
    assert await _count(database, "content_duplicates") == 1


async def test_ingest_report_and_resumability(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    repo = CorpusRepository(database)
    batch = [
        make_source(alpha_text),
        make_source("too short", source_key="B-900002"),
        make_source(
            alpha_text, source_key="B-900003", classification=DataClassification.EXPORT_CONTROLLED
        ),
        make_source(alpha_text, source_key="bad#key"),
    ]
    report = await ingest_sources(batch, repo)
    assert len(report.stored) == 1
    assert report.quarantined == ["B-900002", "bad#key"]
    assert report.rejected == ["B-900003"]
    assert report.complete
    async with database.transaction() as conn:
        rejection = await (await conn.execute("SELECT * FROM ingestion_rejections")).fetchone()
    assert rejection is not None
    assert set(rejection) == {"rejection_id", "source_system", "source_key", "reason", "created_at"}

    rerun = await ingest_sources(batch, repo)
    assert rerun.stored == []
    assert rerun.already_present == report.stored
    assert await _count(database, "quarantine") == 2  # quarantine is idempotent too


async def test_ingest_records_failures_and_continues(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    repo = CorpusRepository(database)
    await repo.store_accepted(_accepted(make_source(alpha_text)))
    async with database.transaction() as conn:
        await conn.execute(
            "ALTER TABLE document_versions DISABLE TRIGGER document_versions_immutable"
        )
        await conn.execute("UPDATE document_versions SET content_sha256 = repeat('0', 64)")
    report = await ingest_sources(
        [make_source(alpha_text), make_source(alpha_text, source_key="B-900004")], repo
    )
    assert [f.source_key for f in report.failed] == ["B-900001.2"]
    assert "hash collision" in report.failed[0].error
    assert len(report.stored) == 1
    assert not report.complete


async def test_docket_lookup(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    repo = CorpusRepository(database)
    stored = await repo.store_accepted(_accepted(make_source(alpha_text)))
    assert await repo.versions_for_docket("b-900001.2") == [stored.version_id]
    assert await repo.versions_for_docket("B-999999") == []


async def test_snapshot_activation_and_rollback(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    repo, snapshots = CorpusRepository(database), SnapshotRepository(database)
    v1 = (await repo.store_accepted(_accepted(make_source(alpha_text)))).version_id
    v2 = (
        await repo.store_accepted(_accepted(make_source(alpha_text + "\n\nAddendum paragraph.")))
    ).version_id
    assert await snapshots.active() is None
    first = await snapshots.create("2026-12-a", [v1, v1])
    second = await snapshots.create("2026-12-b", [v1, v2])
    assert await snapshots.version_ids(second.snapshot_id) == sorted([v1, v2])
    with pytest.raises(SnapshotError, match="no previous"):
        await snapshots.rollback()
    await snapshots.activate(first.snapshot_id)
    await snapshots.activate(second.snapshot_id)
    assert (await snapshots.activate(second.snapshot_id)).is_active  # re-activation is a no-op
    active = await snapshots.active()
    assert active is not None
    assert active.label == "2026-12-b"
    restored = await snapshots.rollback()
    assert restored.label == "2026-12-a"
    assert (await snapshots.active()) == restored


async def test_snapshot_validation(database: Database) -> None:
    snapshots = SnapshotRepository(database)
    with pytest.raises(SnapshotError, match="at least one"):
        await snapshots.create("empty", [])
    with pytest.raises(SnapshotError, match="unknown versions"):
        await snapshots.create("ghost", ["synthetic:x@" + "0" * 16])
    with pytest.raises(SnapshotError, match="unknown snapshot"):
        await snapshots.activate(999)


async def test_shared_corpus_is_public_only(
    database: Database, alpha_text: str, make_source: SourceFactory
) -> None:
    """LEX-001 F7: the cross-tenant corpus refuses non-public documents and never serves one,
    even a row written before the rule existed."""
    repo = CorpusRepository(database)
    permissive = NormalizationConfig(
        policy=ClassificationPolicy(max_classification=DataClassification.PRIVILEGED)
    )
    secret = normalize_source(
        make_source(alpha_text, classification=DataClassification.CONFIDENTIAL), permissive
    )
    assert isinstance(secret, AcceptedDocument)
    with pytest.raises(PolicyViolationError, match="PUBLIC documents only"):
        await repo.store_accepted(secret)
    assert await _count(database, "document_versions") == 0

    # A row stored before LEX-001 (written directly, bypassing the repository's refusal).
    async with database.transaction() as conn:
        await conn.execute(
            "INSERT INTO source_documents (document_id, source_system, source_key)"
            " VALUES (%s, 'synthetic', 'b-900001.2')",
            (secret.version.document_id,),
        )
        await _insert_version(conn, secret)
        await _insert_acquisition(conn, secret.version)
    version_id = secret.version.version_id
    assert await repo.load_version(version_id) is None
    assert await repo.load_versions([version_id]) == []
    assert await repo.latest_version_ids() == []
    assert await repo.versions_for_docket("B-900001.2") == []

    snapshot = await SnapshotRepository(database).create("legacy", [version_id])
    retrieval = PostgresRetrieval(database)
    flt = MetadataFilter()
    assert await retrieval.lexical("evaluation documented", snapshot.snapshot_id, flt, 10) == []
    assert await retrieval.citation_lookup("B-900001.2", snapshot.snapshot_id, flt, 10) == []
    paragraph_ids = [p.paragraph_id for p in secret.version.paragraphs]
    passages, _stale = await retrieval.load_passages(paragraph_ids, snapshot.snapshot_id)
    assert passages == {}
    lookup = SnapshotDecisionLookup(database, snapshot.snapshot_id)
    assert await lookup.find_dockets(["B-900001.2"]) == {}


async def test_a_nul_in_json_never_reaches_the_server(database: Database) -> None:
    """LEX-012 smoke test: PostgreSQL quotes the document it rejects in its own log, so the
    check must come first. The literal text backslash-u0000 is not a NUL."""
    async with database.transaction() as conn:
        with pytest.raises(InvalidTextError):
            await conn.execute("SELECT %s::jsonb", (Jsonb({"deep": ["privileged \x00"]}),))
        # The transaction is still usable: the server never saw an error.
        for text in ("\\u0000", "\\\\u0000"):
            row = await (
                await conn.execute("SELECT %s::jsonb AS value", (Jsonb({"t": text}),))
            ).fetchone()
            assert row is not None
            assert row["value"] == {"t": text}
        with pytest.raises(InvalidTextError):
            await conn.execute("SELECT %s::jsonb", (Jsonb("\\\x00"),))
