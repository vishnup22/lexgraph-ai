"""LEX-004 context assembly: role policy, whole-item budgeting, conflicts (deterministic)."""

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from lexgraph.context.assembler import (
    AssemblyRequest,
    Message,
    assemble,
    detect_conflicts,
    estimate_tokens,
)
from lexgraph.context.model import (
    ConflictKind,
    ContextItem,
    ContextKind,
    ContextRole,
    ContextSource,
    ItemStatus,
    NewItem,
    OmissionReason,
    Section,
)

VERSION = "synthetic:b-900010@" + "a" * 16
MATTER = uuid.uuid4()
QUALIFIED = (
    "The agency documented its evaluation, except for the past-performance factor, which "
    "it did not document at all."
)


def item(
    kind: ContextKind = ContextKind.FACT,
    subject: str = "evaluation record",
    text: str = QUALIFIED,
    status: ItemStatus = ItemStatus.APPROVED,
    **extra: object,
) -> ContextItem:
    data: dict[str, object] = {
        "item_id": uuid.uuid4(),
        "matter_id": MATTER,
        "kind": kind,
        "subject": subject,
        "text": text,
        "evidence_ids": (),
        "source": ContextSource.ATTORNEY,
        "source_run_id": None,
        "supersedes": None,
        "depends_on": (),
        "content_sha256": "0" * 64,
        "created_by": uuid.uuid4(),
        "created_at": datetime(2026, 12, 12, tzinfo=UTC),
        "status": status,
        "status_version": 1,
        "note": None,
    }
    data.update(extra)
    return ContextItem.model_validate(data)


def request(
    role: ContextRole = ContextRole.RESEARCHER, budget: int = 3000, query: str = ""
) -> AssemblyRequest:
    return AssemblyRequest(
        role=role, query=query, budget_tokens=budget, snapshot_versions={VERSION}
    )


def test_only_approved_items_are_shown() -> None:
    shown = item()
    hidden = [item(status=s, subject=s.value) for s in ItemStatus if s is not ItemStatus.APPROVED]
    assembled = assemble(request(), 7, [shown, *hidden])
    assert [e.entry_id for e in assembled.entries] == [str(shown.item_id)]
    assert assembled.omitted == ()  # unapproved items are not part of the context at all
    assert assembled.context_version == 7
    assert assembled.item_ids() == [shown.item_id]


def test_role_policy_withholds_sections_and_reports_them() -> None:
    fact, instruction, authority = (
        item(),
        item(ContextKind.INSTRUCTION, "scope", "Focus on GAO decisions."),
        item(ContextKind.AUTHORITY, "standard", "FAR 15.305(a) governs."),
    )
    verifier = assemble(request(ContextRole.VERIFIER), 1, [fact, instruction, authority])
    assert [e.entry_id for e in verifier.entries] == [str(authority.item_id)]
    assert {o.entry_id: o.reason for o in verifier.omitted} == {
        str(fact.item_id): OmissionReason.ROLE,
        str(instruction.item_id): OmissionReason.ROLE,
    }
    history = [Message(message_id=uuid.uuid4(), text="What about timeliness?")]
    summarizer = assemble(request(ContextRole.SUMMARIZER), 1, [fact], history)
    assert all(e.section is not Section.HISTORY for e in summarizer.entries)


def test_budget_omits_whole_items_and_never_drops_a_qualification() -> None:
    items = [item(subject=f"fact {n}") for n in range(30)]
    tight = assemble(request(budget=200), 1, items)
    assert tight.tokens <= 200
    assert tight.entries  # some fit
    for entry in tight.entries:
        assert entry.text.endswith(QUALIFIED)  # whole, including the "except" qualification
    budget_omitted = [o for o in tight.omitted if o.reason is OmissionReason.BUDGET]
    assert len(tight.entries) + len(budget_omitted) == 30  # every item is accounted for
    nothing = assemble(request(budget=10), 1, items)
    assert nothing.entries == ()
    assert len(nothing.omitted) == 30
    assert nothing.render() == "(no approved matter context)"


def test_unused_share_goes_to_other_sections() -> None:
    facts = [item(subject="fact") for _ in range(6)]
    tokens = estimate_tokens(f"- [{facts[0].item_id}] fact: {QUALIFIED}")
    # The researcher's fact share (25%) of this budget holds exactly one item; the shares
    # of the empty sections go to the remaining facts, so four fit in all.
    assembled = assemble(request(budget=4 * tokens), 1, facts)
    assert len(assembled.entries) == 4
    assert [o.reason for o in assembled.omitted] == [OmissionReason.BUDGET] * 2


def test_relevance_decides_which_items_fit() -> None:
    relevant = item(
        subject="timeliness", text="The protest was filed within ten days of the debriefing."
    )
    others = [item(subject=f"other {n}", text="Unrelated background " * 8) for n in range(8)]
    tokens = estimate_tokens(f"- [{relevant.item_id}] timeliness: {relevant.text}")
    assembled = assemble(
        request(budget=tokens * 4, query="Was the protest timely filed?"), 1, [*others, relevant]
    )
    assert str(relevant.item_id) in [e.entry_id for e in assembled.entries]


def test_corrections_override_and_disagreements_are_withheld() -> None:
    fact = item(subject="award date", text="The award was made on May 1.")
    correction = item(ContextKind.CORRECTION, "Award date.", "The award was made on May 3.")
    first = item(ContextKind.ISSUE, "standing", "Whether the protester is an interested party.")
    second = item(ContextKind.ISSUE, "standing", "Whether the protester had standing at award.")
    assembled = assemble(request(), 1, [fact, correction, first, second])
    shown = {e.entry_id for e in assembled.entries}
    assert shown == {str(correction.item_id)}
    reasons = {o.entry_id: o.reason for o in assembled.omitted}
    assert reasons == dict.fromkeys(
        [str(fact.item_id), str(first.item_id), str(second.item_id)], OmissionReason.CONFLICT
    )
    kinds = {c.kind for c in assembled.conflicts}
    assert kinds == {ConflictKind.CORRECTED, ConflictKind.DISAGREEMENT}
    # The same fact restated identically (modulo spacing and case) is not a conflict.
    same = item(subject="Award Date", text="the award was made on  May 3")
    assert detect_conflicts([correction, same], {VERSION}) == []


def test_items_citing_evidence_outside_the_snapshot_are_withheld() -> None:
    inside = item(subject="a", evidence_ids=(f"{VERSION}#p2",))
    outside = item(subject="b", evidence_ids=("synthetic:b-999999@" + "c" * 16 + "#p1",))
    assembled = assemble(request(), 1, [inside, outside])
    assert [e.entry_id for e in assembled.entries] == [str(inside.item_id)]
    assert assembled.omitted[0].reason is OmissionReason.EVIDENCE
    assert assembled.conflicts[0].kind is ConflictKind.EVIDENCE


def test_render_and_summary_are_reproducible() -> None:
    items = [item(), item(ContextKind.CORRECTION, "other", "A correction.")]
    history = [Message(message_id=uuid.uuid4(), text="Earlier question?")]
    first = assemble(request(), 3, items, history)
    second = assemble(request(), 3, list(reversed(items)), history)
    assert first.render() == second.render()
    assert first.summary() == second.summary()
    rendered = first.render()
    assert rendered.index("Attorney corrections") < rendered.index("Approved facts")
    assert "Earlier questions in this conversation" in rendered
    assert first.summary()["context_version"] == 3


def test_disagreeing_corrections_are_withheld() -> None:
    """Review regression: two approved corrections of one subject that differ were both
    shown as overriding."""
    first = item(ContextKind.CORRECTION, "award date", "March 3.")
    second = item(ContextKind.CORRECTION, "award date", "March 5.")
    assembled = assemble(request(), 1, [first, second])
    assert assembled.entries == ()
    assert {o.reason for o in assembled.omitted} == {OmissionReason.CONFLICT}


def test_evidence_is_not_checked_without_a_snapshot() -> None:
    outside = item(evidence_ids=("synthetic:b-999999@" + "c" * 16 + "#p1",))
    assert detect_conflicts([outside], None) == []
    assert detect_conflicts([outside], set())[0].kind is ConflictKind.EVIDENCE


def test_new_item_rejects_duplicate_and_self_defeating_references() -> None:
    """Review regressions: a duplicated dependency caused a database error (HTTP 500); an
    item depending on what it supersedes made itself stale when approved."""
    target = uuid.uuid4()
    base = {"kind": "fact", "subject": "s", "text": "t"}
    with pytest.raises(ValidationError, match="more than once"):
        NewItem.model_validate({**base, "depends_on": [str(target), str(target)]})
    with pytest.raises(ValidationError, match="supersedes"):
        NewItem.model_validate({**base, "depends_on": [str(target)], "supersedes": str(target)})
