"""LEX-003 interpretation rules: entity resolution, party versus tribunal, authority targets."""

import uuid
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from lexgraph.ontology.interpretation import (
    ExtractionProvenance,
    Interpretation,
    InterpretationError,
    Quote,
    SourceVersion,
    normalize_label,
    resolve,
)
from lexgraph.ontology.schema import (
    Edge,
    EdgeProvenance,
    ExtractionMethod,
    NodeType,
    RelationType,
    ReviewStatus,
)

NOW = datetime(2026, 12, 12, tzinfo=UTC)
V1 = SourceVersion(
    version_id="synthetic:b-900010@" + "a" * 16,
    document_id="synthetic:b-900010",
    decision_date=date(2025, 6, 9),
)
V2 = SourceVersion(
    version_id="synthetic:b-900011@" + "b" * 16,
    document_id="synthetic:b-900011",
    decision_date=None,
)
MACHINE = ExtractionProvenance(
    method=ExtractionMethod.MACHINE_EXTRACTED,
    run_id=uuid.uuid4(),
    model_id="m",
    prompt_version="p@1",
)


def _quote(version: SourceVersion = V1) -> tuple[Quote, ...]:
    return (Quote(evidence_id=f"{version.version_id}#p2:0-20", quote="A verbatim sentence."),)


def _item(**overrides: object) -> Interpretation:
    data: dict[str, object] = {
        "relation": RelationType.HAS_HOLDING,
        "source_type": NodeType.DECISION,
        "target_type": NodeType.HOLDING,
        "target_label": "The record must document the evaluation.",
        "quotes": _quote(),
    }
    data.update(overrides)
    return Interpretation.model_validate(data)


def test_holding_resolves_to_a_version_scoped_unreviewed_edge() -> None:
    resolved = resolve(_item(), V1, MACHINE, NOW)
    edge = resolved.edge
    assert edge.source == V1.document_id
    assert edge.target.startswith(f"holding:{V1.version_id}:")
    assert edge.provenance.review_status is ReviewStatus.UNREVIEWED
    assert edge.provenance.extraction_run_id == str(MACHINE.run_id)
    # Same interpretation, differently spaced and cased: same node, edge and content hash.
    again = resolve(
        _item(target_label="  the record must   document the evaluation "), V1, MACHINE, NOW
    )
    assert again.edge.edge_id == edge.edge_id
    # A different version never shares a document-specific node.
    other = resolve(_item(quotes=_quote(V2)), V2, MACHINE, NOW)
    assert other.edge.target != edge.target


def test_legal_issues_are_shared_across_decisions_only_when_labels_match() -> None:
    def issue(label: str, version: SourceVersion) -> str:
        item = _item(
            relation=RelationType.ADDRESSES,
            source_type=NodeType.HOLDING,
            source_label="A holding",
            target_type=NodeType.LEGAL_ISSUE,
            target_label=label,
            quotes=_quote(version),
        )
        return resolve(item, version, MACHINE, NOW).edge.target

    assert issue("Evaluation documentation.", V1) == issue("evaluation  documentation", V2)
    assert issue("Evaluation documentation", V1) != issue("Documentation of the evaluation", V1)


def test_party_relations_name_the_party_and_findings_cannot() -> None:
    argues = _item(relation=RelationType.ARGUES, target_type=NodeType.ARGUMENT, target_label="X")
    with pytest.raises(InterpretationError, match="must name the party"):
        resolve(argues, V1, MACHINE, NOW)
    edge = resolve(argues.model_copy(update={"party": "Protester"}), V1, MACHINE, NOW).edge
    assert edge.party == "protester"
    claim = _item(relation=RelationType.RAISES_CLAIM, target_type=NodeType.CLAIM, target_label="Y")
    with pytest.raises(InterpretationError, match="must name the party"):
        resolve(claim, V1, MACHINE, NOW)
    with pytest.raises(InterpretationError, match="cannot name a party"):
        resolve(_item(party="agency"), V1, MACHINE, NOW)  # a holding is the tribunal's


def test_interprets_targets_exactly_one_cited_provision() -> None:
    def interprets(label: str) -> Interpretation:
        return _item(
            relation=RelationType.INTERPRETS,
            source_type=NodeType.HOLDING,
            source_label="A holding",
            target_type=NodeType.REGULATION,
            target_label=label,
        )

    resolved = resolve(interprets("FAR 15.305(a)"), V1, MACHINE, NOW)
    assert resolved.edge.target == "far:15.305(a)"
    assert any(n.key == "far:15.305(a)" and n.version_id is None for n in resolved.nodes)
    for bad in ("the evaluation rules", "FAR 15.305(a) and FAR 15.308"):
        with pytest.raises(InterpretationError, match="exactly one"):
            resolve(interprets(bad), V1, MACHINE, NOW)
    statute = interprets("31 U.S.C. § 3554(b)(1)").model_copy(
        update={"target_type": NodeType.STATUTE}
    )
    assert resolve(statute, V1, MACHINE, NOW).edge.target.startswith("usc:")


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"source_label": "x"}, "give no label"),
        (
            {
                "relation": RelationType.ADDRESSES,
                "source_type": NodeType.HOLDING,
                "target_type": NodeType.LEGAL_ISSUE,
            },
            "needs a label",
        ),
        ({"target_type": NodeType.DECISION}, "cannot be created"),
        ({"target_label": " . "}, "non-empty label"),
        ({"quotes": _quote(V2)}, "interpreted version"),
        ({"relation": RelationType.HAS_OUTCOME}, "cannot connect"),
    ],
)
def test_invalid_interpretations_are_rejected(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(InterpretationError, match=message):
        resolve(_item(**overrides), V1, MACHINE, NOW)


def test_provenance_rules() -> None:
    with pytest.raises(InterpretationError, match="never deterministic"):
        resolve(_item(), V1, ExtractionProvenance(method=ExtractionMethod.DETERMINISTIC), NOW)
    with pytest.raises(InterpretationError, match="run id, model id and prompt version"):
        resolve(_item(), V1, ExtractionProvenance(method=ExtractionMethod.MACHINE_EXTRACTED), NOW)
    human = resolve(_item(), V1, ExtractionProvenance(method=ExtractionMethod.HUMAN_AUTHORED), NOW)
    assert human.edge.provenance.model_id is None
    with pytest.raises(ValidationError):
        _item(quotes=())  # at least one quotation


def test_new_relations_follow_the_schema() -> None:
    evidence = (f"{V1.version_id}#p2:0-5",)
    prov = EdgeProvenance(
        method=ExtractionMethod.HUMAN_AUTHORED,
        review_status=ReviewStatus.UNREVIEWED,
        evidence_ids=evidence,
        created_at=NOW,
    )
    for relation, source, target in [
        (RelationType.RESOLVES, NodeType.HOLDING, NodeType.CLAIM),
        (RelationType.STATES_PROPOSITION, NodeType.DECISION, NodeType.PROPOSITION),
        (RelationType.HAS_OUTCOME, NodeType.DECISION, NodeType.OUTCOME),
        (RelationType.ORDERS_REMEDY, NodeType.DECISION, NodeType.REMEDY),
    ]:
        Edge(
            source="s",
            source_type=source,
            relation=relation,
            target="t",
            target_type=target,
            provenance=prov,
        )
    with pytest.raises(ValidationError, match="requires evidence"):
        Edge(
            source="s",
            source_type=NodeType.DECISION,
            relation=RelationType.HAS_OUTCOME,
            target="t",
            target_type=NodeType.OUTCOME,
            provenance=prov.model_copy(update={"evidence_ids": ()}),
        )


def test_normalize_label() -> None:
    assert normalize_label("  Timeliness of the Protest.\n") == "timeliness of the protest"
