"""Deterministic context assembly: role policy, conflicts, relevance and token allocation.

Assembly never cuts inside an item, so a qualification in an item is never dropped: an item
either appears whole or is omitted and reported. Items in conflict, or citing evidence
outside the run's snapshot, are withheld and reported, never silently resolved.
"""

import math
import re
import uuid
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from lexgraph.common.hashing import sha256_text
from lexgraph.common.ids import parse_evidence_id
from lexgraph.context.model import (
    AssembledContext,
    Conflict,
    ConflictKind,
    ContextItem,
    ContextKind,
    ContextRole,
    Entry,
    ItemStatus,
    Omission,
    OmissionReason,
    Section,
)

# Share of the token budget per section, by role. A section a role does not list is not
# shown to it: verification judges evidence alone, so it never sees attorney instructions.
POLICIES: dict[ContextRole, dict[Section, float]] = {
    ContextRole.RESEARCHER: {
        Section.CORRECTION: 0.15,
        Section.INSTRUCTION: 0.15,
        Section.FACT: 0.25,
        Section.ISSUE: 0.15,
        Section.AUTHORITY: 0.15,
        Section.HISTORY: 0.15,
    },
    ContextRole.VERIFIER: {Section.CORRECTION: 0.3, Section.AUTHORITY: 0.7},
    ContextRole.OPPOSING_COUNSEL: {
        Section.CORRECTION: 0.15,
        Section.FACT: 0.35,
        Section.ISSUE: 0.25,
        Section.AUTHORITY: 0.25,
    },
    ContextRole.SUMMARIZER: {Section.CORRECTION: 0.2, Section.FACT: 0.4, Section.ISSUE: 0.4},
}
_ALWAYS_FIRST = frozenset({Section.CORRECTION, Section.INSTRUCTION})
_WORD = re.compile(r"[a-z0-9]{3,}")


@dataclass(frozen=True, slots=True)
class Message:
    """An earlier attorney message in the conversation (newest last)."""

    message_id: uuid.UUID
    text: str


@dataclass(frozen=True, slots=True)
class AssemblyRequest:
    role: ContextRole
    query: str
    budget_tokens: int
    snapshot_versions: Collection[str]


def estimate_tokens(text: str) -> int:
    """A conservative, deterministic estimate (about four characters per token)."""
    return math.ceil(len(text) / 4) + 4


def normalize(text: str) -> str:
    return " ".join(text.split()).strip(" .;:,").casefold()


def contradicts(item: ContextItem, other: ContextItem) -> bool:
    """Whether two items speak to the same subject and say different things: same kind, or
    one of them is an attorney correction."""
    related = item.kind is other.kind or ContextKind.CORRECTION in (item.kind, other.kind)
    return (
        related
        and normalize(item.subject) == normalize(other.subject)
        and normalize(item.text) != normalize(other.text)
    )


def detect_conflicts(
    items: Sequence[ContextItem], snapshot_versions: Collection[str] | None
) -> list[Conflict]:
    """Conflicts among approved items, found by exact rules (no model is consulted).
    ``snapshot_versions`` None: evidence is not checked (no snapshot to check against)."""
    approved = [i for i in items if i.status is ItemStatus.APPROVED]
    conflicts: list[Conflict] = []
    by_subject: dict[tuple[ContextKind, str], list[ContextItem]] = defaultdict(list)
    for item in approved:
        by_subject[(item.kind, normalize(item.subject))].append(item)
    for (_kind, subject), group in sorted(by_subject.items()):
        # Corrections that disagree with each other are a conflict too: neither overrides.
        if len({normalize(i.text) for i in group}) > 1:
            ids = tuple(sorted(i.item_id for i in group))
            conflicts.append(
                Conflict(kind=ConflictKind.DISAGREEMENT, subject=subject, item_ids=ids)
            )
    for correction in (i for i in approved if i.kind is ContextKind.CORRECTION):
        subject = normalize(correction.subject)
        contradicted = sorted(
            i.item_id
            for i in approved
            if i.kind is not ContextKind.CORRECTION
            and normalize(i.subject) == subject
            and normalize(i.text) != normalize(correction.text)
        )
        if contradicted:
            ids = (correction.item_id, *contradicted)
            conflicts.append(Conflict(kind=ConflictKind.CORRECTED, subject=subject, item_ids=ids))
    if snapshot_versions is None:
        return conflicts
    known = snapshot_versions
    for item in approved:
        if any(parse_evidence_id(e).version_id not in known for e in item.evidence_ids):
            conflicts.append(
                Conflict(
                    kind=ConflictKind.EVIDENCE,
                    subject=normalize(item.subject),
                    item_ids=(item.item_id,),
                )
            )
    return conflicts


def _withheld(conflicts: Sequence[Conflict]) -> dict[uuid.UUID, OmissionReason]:
    withheld: dict[uuid.UUID, OmissionReason] = {}
    for conflict in conflicts:
        if conflict.kind is ConflictKind.EVIDENCE:
            withheld[conflict.item_ids[0]] = OmissionReason.EVIDENCE
        elif conflict.kind is ConflictKind.CORRECTED:  # the correction itself stands
            withheld.update(dict.fromkeys(conflict.item_ids[1:], OmissionReason.CONFLICT))
        else:
            withheld.update(dict.fromkeys(conflict.item_ids, OmissionReason.CONFLICT))
    return withheld


def _entry(item: ContextItem) -> Entry:
    evidence = f" (evidence: {', '.join(item.evidence_ids)})" if item.evidence_ids else ""
    text = f"- [{item.item_id}] {item.subject}: {item.text}{evidence}"
    section = Section(item.kind.value)
    return Entry(
        entry_id=str(item.item_id),
        section=section,
        text=text,
        content_sha256=item.content_sha256,
        tokens=estimate_tokens(text),
    )


def _message_entry(message: Message) -> Entry:
    text = f"- {message.text}"
    return Entry(
        entry_id=f"message:{message.message_id}",
        section=Section.HISTORY,
        text=text,
        content_sha256=sha256_text(message.text),
        tokens=estimate_tokens(text),
    )


def _relevance(entry: Entry, terms: set[str]) -> int:
    return len(set(_WORD.findall(entry.text.casefold())) & terms)


def assemble(
    request: AssemblyRequest,
    context_version: int,
    items: Sequence[ContextItem],
    history: Sequence[Message] = (),
) -> AssembledContext:
    policy = POLICIES[request.role]
    conflicts = detect_conflicts(items, request.snapshot_versions)
    withheld = _withheld(conflicts)
    omitted: list[Omission] = []
    candidates: dict[Section, list[Entry]] = defaultdict(list)
    for item in sorted(items, key=lambda i: (-i.status_version, str(i.item_id))):
        if item.status is not ItemStatus.APPROVED:
            continue  # never shown, never reported as omitted: not part of the context
        if item.item_id in withheld:
            omitted.append(Omission(entry_id=str(item.item_id), reason=withheld[item.item_id]))
            continue
        entry = _entry(item)
        if entry.section not in policy:
            omitted.append(Omission(entry_id=entry.entry_id, reason=OmissionReason.ROLE))
            continue
        candidates[entry.section].append(entry)
    if Section.HISTORY in policy:
        candidates[Section.HISTORY] = [_message_entry(m) for m in reversed(history)]
    terms = set(_WORD.findall(request.query.casefold()))
    for section, entries in candidates.items():
        if section not in _ALWAYS_FIRST and section is not Section.HISTORY:
            entries.sort(key=lambda e: -_relevance(e, terms))  # stable: newest first on ties
    chosen = _allocate(candidates, policy, request.budget_tokens, omitted)
    ordered = tuple(e for section in Section for e in chosen if e.section is section)
    return AssembledContext(
        role=request.role,
        context_version=context_version,
        budget_tokens=request.budget_tokens,
        entries=ordered,
        omitted=tuple(omitted),
        conflicts=tuple(conflicts),
    )


def _allocate(
    candidates: dict[Section, list[Entry]],
    policy: dict[Section, float],
    budget: int,
    omitted: list[Omission],
) -> list[Entry]:
    """Fill each section up to its share with whole entries, then give the unused tokens to
    the remaining entries in section order. Whatever still does not fit is reported."""
    chosen: list[Entry] = []
    waiting: list[Entry] = []
    used = 0
    for section in Section:
        share = math.floor(budget * policy.get(section, 0.0))
        spent = 0
        for entry in candidates.get(section, []):
            if spent + entry.tokens <= share:
                chosen.append(entry)
                spent += entry.tokens
            else:
                waiting.append(entry)
        used += spent
    for entry in waiting:
        if used + entry.tokens <= budget:
            chosen.append(entry)
            used += entry.tokens
        else:
            omitted.append(Omission(entry_id=entry.entry_id, reason=OmissionReason.BUDGET))
    return chosen
