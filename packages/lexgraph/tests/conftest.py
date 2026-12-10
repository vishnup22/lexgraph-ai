"""Shared fixtures. All documents used in tests are SYNTHETIC (datasets/fixtures/synthetic)."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from lexgraph.common.hashing import sha256_text
from lexgraph.documents.builder import SourceDocument, build_document_version
from lexgraph.documents.model import (
    DataClassification,
    DocumentMetadata,
    DocumentVersion,
    Provenance,
)

FIXTURES = Path(__file__).resolve().parents[3] / "datasets" / "fixtures" / "synthetic"

SourceFactory = Callable[..., SourceDocument]


@pytest.fixture(scope="session")
def alpha_text() -> str:
    return (FIXTURES / "decision_alpha.txt").read_text(encoding="utf-8")


@pytest.fixture
def make_source() -> SourceFactory:
    def factory(
        raw_text: str,
        *,
        source_key: str = "B-900001.2",
        classification: DataClassification = DataClassification.PUBLIC,
    ) -> SourceDocument:
        return SourceDocument(
            source_key=source_key,
            raw_text=raw_text,
            metadata=DocumentMetadata(
                title="Example Systems Integration, LLC (SYNTHETIC)",
                tribunal="GAO",
                jurisdiction="US-federal",
                document_type="decision",
                decision_date=date(2026, 3, 3),
                docket_numbers=("B-900001.2",),
            ),
            provenance=Provenance(
                source_system="synthetic",
                source_url=None,
                acquired_at=datetime(2026, 12, 8, tzinfo=UTC),
                acquisition_method="fixture",
                license="CC0-1.0",
                raw_sha256=sha256_text(raw_text),
                is_synthetic=True,
            ),
            classification=classification,
        )

    return factory


@pytest.fixture
def alpha_version(alpha_text: str, make_source: SourceFactory) -> DocumentVersion:
    return build_document_version(make_source(alpha_text))
