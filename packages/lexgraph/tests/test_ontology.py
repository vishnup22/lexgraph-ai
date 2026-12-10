from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from lexgraph.documents.builder import SourceDocument
from lexgraph.ingestion.pipeline import AcceptedDocument, normalize_source
from lexgraph.ontology.deterministic import decision_graph
from lexgraph.ontology.schema import (
    Edge,
    EdgeProvenance,
    ExtractionMethod,
    NodeType,
    RelationType,
    ReviewStatus,
)

NOW = datetime(2026, 12, 8, tzinfo=UTC)
EVIDENCE = "synthetic:b-900001.2@" + "a" * 16 + "#p3:0-10"
SourceFactory = Callable[..., SourceDocument]


def prov(method: ExtractionMethod, status: ReviewStatus, **extra: object) -> EdgeProvenance:
    data: dict[str, object] = {
        "method": method,
        "review_status": status,
        "evidence_ids": (EVIDENCE,),
        "created_at": NOW,
    }
    data.update(extra)
    return EdgeProvenance.model_validate(data)


MACHINE = {"extraction_run_id": "run-1", "model_id": "model-x", "prompt_version": "holdings@1"}


class TestEdgeRules:
    def test_valid_machine_extracted_holding(self) -> None:
        edge = Edge(
            source="synthetic:b-900001.2",
            source_type=NodeType.DECISION,
            relation=RelationType.HAS_HOLDING,
            target="holding-1",
            target_type=NodeType.HOLDING,
            provenance=prov(ExtractionMethod.MACHINE_EXTRACTED, ReviewStatus.UNREVIEWED, **MACHINE),
        )
        assert len(edge.edge_id) == 32

    @pytest.mark.parametrize(
        ("relation", "source_type", "target_type", "provenance", "message"),
        [
            (
                RelationType.CITES,
                NodeType.DECISION,
                NodeType.REGULATION,
                prov(ExtractionMethod.DETERMINISTIC, ReviewStatus.NOT_REQUIRED),
                "cannot connect",
            ),
            (
                RelationType.CITES,
                NodeType.PARAGRAPH,
                NodeType.REGULATION,
                prov(ExtractionMethod.MACHINE_EXTRACTED, ReviewStatus.UNREVIEWED, **MACHINE),
                "cannot be produced",
            ),
            (
                RelationType.HAS_HOLDING,
                NodeType.DECISION,
                NodeType.HOLDING,
                prov(ExtractionMethod.DETERMINISTIC, ReviewStatus.NOT_REQUIRED),
                "cannot be produced",
            ),
            (
                RelationType.HAS_HOLDING,
                NodeType.DECISION,
                NodeType.HOLDING,
                prov(ExtractionMethod.MACHINE_EXTRACTED, ReviewStatus.NOT_REQUIRED, **MACHINE),
                "must be reviewed",
            ),
            (
                RelationType.HAS_HOLDING,
                NodeType.DECISION,
                NodeType.HOLDING,
                prov(ExtractionMethod.MACHINE_EXTRACTED, ReviewStatus.UNREVIEWED),
                "run id",
            ),
            (
                RelationType.CITES,
                NodeType.PARAGRAPH,
                NodeType.STATUTE,
                prov(ExtractionMethod.DETERMINISTIC, ReviewStatus.UNREVIEWED),
                "not_required",
            ),
            (
                RelationType.CITES,
                NodeType.PARAGRAPH,
                NodeType.STATUTE,
                prov(ExtractionMethod.DETERMINISTIC, ReviewStatus.NOT_REQUIRED, evidence_ids=()),
                "requires evidence",
            ),
            (
                RelationType.CITES,
                NodeType.PARAGRAPH,
                NodeType.STATUTE,
                prov(
                    ExtractionMethod.DETERMINISTIC,
                    ReviewStatus.NOT_REQUIRED,
                    evidence_ids=("made-up",),
                ),
                "malformed evidence id",
            ),
            (
                RelationType.ARGUES,
                NodeType.DECISION,
                NodeType.ARGUMENT,
                prov(ExtractionMethod.HUMAN_AUTHORED, ReviewStatus.APPROVED),
                "name the party",
            ),
        ],
    )
    def test_invalid_edges_are_rejected(
        self,
        relation: RelationType,
        source_type: NodeType,
        target_type: NodeType,
        provenance: EdgeProvenance,
        message: str,
    ) -> None:
        with pytest.raises(ValidationError, match=message):
            Edge(
                source="a",
                source_type=source_type,
                relation=relation,
                target="b",
                target_type=target_type,
                provenance=provenance,
            )

    def test_authority_status_is_not_a_relation(self) -> None:
        names = {r.value for r in RelationType}
        assert not names & {"OVERRULES", "BINDING_ON", "CONTROLS", "SUPERSEDES"}


class TestDecisionGraph:
    def _graph(
        self, alpha_text: str, make_source: SourceFactory, resolve: Callable[[str], str | None]
    ) -> tuple[AcceptedDocument, list[object], list[Edge]]:
        accepted = normalize_source(make_source(alpha_text))
        assert isinstance(accepted, AcceptedDocument)
        nodes, edges = decision_graph(accepted.version, accepted.citations, resolve, NOW)
        return accepted, list(nodes), edges

    def test_structure_and_citations(self, alpha_text: str, make_source: SourceFactory) -> None:
        resolved = {"gao:b-900010": "gao_corpus:b-900010"}
        accepted, _nodes, edges = self._graph(alpha_text, make_source, resolved.get)
        has_paragraph = [e for e in edges if e.relation is RelationType.HAS_PARAGRAPH]
        assert len(has_paragraph) == len(accepted.version.paragraphs)
        cites = [(e.target, e.target_type) for e in edges if e.relation is RelationType.CITES]
        assert cites == [
            ("far:15", NodeType.REGULATION),
            ("gao_corpus:b-900010", NodeType.DECISION),
            ("gao_corpus:b-900010", NodeType.DECISION),  # "Id. at 5" follows its antecedent
            ("far:15.305(a)", NodeType.REGULATION),
            ("far:15.308", NodeType.REGULATION),
            ("usc:31/3554(b)(1)", NodeType.STATUTE),
            ("rptr:fed-cl/123/456", NodeType.UNRESOLVED_AUTHORITY),
            ("rptr:f3d/789/1012", NodeType.UNRESOLVED_AUTHORITY),
            ("gao:b-900020", NodeType.UNRESOLVED_AUTHORITY),
        ]

    def test_cites_evidence_points_at_the_citation_text(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        accepted, _nodes, edges = self._graph(alpha_text, make_source, lambda _key: None)
        paragraphs = {p.paragraph_id: p for p in accepted.version.paragraphs}
        usc = next(e for e in edges if e.target == "usc:31/3554(b)(1)")
        evidence = usc.provenance.evidence_ids[0]
        paragraph_id, span = evidence.rsplit(":", 1)
        start, end = (int(x) for x in span.split("-"))
        assert paragraphs[paragraph_id].text[start:end] == "31 U.S.C. § 3554(b)(1)"

    def test_self_citation_and_record_cites_produce_no_edges(
        self, alpha_text: str, make_source: SourceFactory
    ) -> None:
        # Regression: the caption must be recognized by docket number even when unresolvable.
        for resolve in ({"gao:b-900001.2": "synthetic:b-900001.2"}.get, lambda _key: None):
            _accepted, nodes, edges = self._graph(alpha_text, make_source, resolve)
            targets = {e.target for e in edges if e.relation is RelationType.CITES}
            assert not targets & {"synthetic:b-900001.2", "gao:b-900001.2"}
        assert not any(t.startswith("record:") for t in targets)
        assert len({n.key for n in nodes}) == len(nodes)  # type: ignore[attr-defined]
