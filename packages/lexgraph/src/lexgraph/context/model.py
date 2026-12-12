"""Matter context: what an attorney has established for a matter, and what a role is shown.

A context item is a fact, issue, authority, instruction or correction. Its content is
immutable; its status moves proposed -> approved | rejected, and approved -> rejected |
superseded | stale. Only approved items are ever shown to a model. Every status change
increments the matter's context version, so the context at any version is reproducible.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from lexgraph.common.hashing import sha256_json
from lexgraph.common.ids import parse_evidence_id


class ContextKind(StrEnum):
    FACT = "fact"
    ISSUE = "issue"
    AUTHORITY = "authority"
    INSTRUCTION = "instruction"  # how the attorney wants the work done
    CORRECTION = "correction"  # the attorney's correction of a fact, issue or authority


class ItemStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"
    STALE = "stale"  # something it depends on was rejected or superseded


# An approved item that becomes one of these is withdrawn from every later context, and
# its dependants become stale.
WITHDRAWN = frozenset({ItemStatus.REJECTED, ItemStatus.SUPERSEDED, ItemStatus.STALE})


class ContextSource(StrEnum):
    ATTORNEY = "attorney"
    RUN_OUTPUT = "run_output"  # taken from a run's output, still approved by an attorney


class NewItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ContextKind
    subject: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=1, max_length=8000)
    evidence_ids: tuple[str, ...] = Field(default=(), max_length=20)
    source_run_id: uuid.UUID | None = None
    supersedes: uuid.UUID | None = None  # replaces this item once approved
    depends_on: tuple[uuid.UUID, ...] = Field(default=(), max_length=20)

    @field_validator("subject", "text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("evidence_ids")
    @classmethod
    def _evidence_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for evidence_id in value:
            parse_evidence_id(evidence_id)  # raises on a malformed id
        return value

    @field_validator("depends_on")
    @classmethod
    def _distinct(cls, value: tuple[uuid.UUID, ...]) -> tuple[uuid.UUID, ...]:
        if len(set(value)) != len(value):
            raise ValueError("depends_on lists an item more than once")
        return value

    @model_validator(mode="after")
    def _not_self_defeating(self) -> "NewItem":
        # Approving it would supersede what it depends on and so make itself stale.
        if self.supersedes is not None and self.supersedes in self.depends_on:
            raise ValueError("an item cannot depend on the item it supersedes")
        return self

    @property
    def source(self) -> ContextSource:
        return ContextSource.RUN_OUTPUT if self.source_run_id else ContextSource.ATTORNEY

    def content_sha256(self, matter_id: uuid.UUID) -> str:
        return sha256_json([str(matter_id), self.model_dump(mode="json")])


class ContextItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    item_id: uuid.UUID
    matter_id: uuid.UUID
    kind: ContextKind
    subject: str
    text: str
    evidence_ids: tuple[str, ...]
    source: ContextSource
    source_run_id: uuid.UUID | None
    supersedes: uuid.UUID | None
    depends_on: tuple[uuid.UUID, ...]
    content_sha256: str
    created_by: uuid.UUID
    created_at: datetime
    status: ItemStatus
    status_version: int
    note: str | None


class Decision(BaseModel):
    """An attorney's decision on one item, bound to the content hash they saw."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    approve: bool
    subject_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str = Field(min_length=1, max_length=4000)


class ContextRole(StrEnum):
    RESEARCHER = "researcher"
    VERIFIER = "verifier"
    OPPOSING_COUNSEL = "opposing_counsel"
    SUMMARIZER = "summarizer"


class Section(StrEnum):
    """Sections of an assembled context, in the order they are rendered."""

    CORRECTION = "correction"
    INSTRUCTION = "instruction"
    FACT = "fact"
    ISSUE = "issue"
    AUTHORITY = "authority"
    HISTORY = "history"  # the attorney's earlier messages in the conversation


class OmissionReason(StrEnum):
    ROLE = "not used by this role"
    BUDGET = "over the token budget"
    CONFLICT = "in conflict with another approved item"
    EVIDENCE = "cites evidence outside the run's snapshot"


class ConflictKind(StrEnum):
    DISAGREEMENT = "disagreement"  # approved items of one kind and subject that differ
    CORRECTED = "contradicts_correction"  # differs from an approved correction
    EVIDENCE = "evidence_outside_snapshot"


class Conflict(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ConflictKind
    subject: str
    item_ids: tuple[uuid.UUID, ...]


class Entry(BaseModel):
    """One whole unit of context: an item, or one earlier attorney message."""

    model_config = ConfigDict(frozen=True)

    entry_id: str  # item id, or "message:<id>"
    section: Section
    text: str
    content_sha256: str
    tokens: int


class Omission(BaseModel):
    model_config = ConfigDict(frozen=True)

    entry_id: str
    reason: OmissionReason


class AssembledContext(BaseModel):
    """What one role is shown, at one context version, and what was left out and why."""

    model_config = ConfigDict(frozen=True)

    role: ContextRole
    context_version: int
    budget_tokens: int
    entries: tuple[Entry, ...]
    omitted: tuple[Omission, ...]
    conflicts: tuple[Conflict, ...]

    @property
    def tokens(self) -> int:
        return sum(e.tokens for e in self.entries)

    def item_ids(self) -> list[uuid.UUID]:
        return [uuid.UUID(e.entry_id) for e in self.entries if e.section is not Section.HISTORY]

    def render(self) -> str:
        if not self.entries:
            return "(no approved matter context)"
        lines: list[str] = []
        current: Section | None = None
        for entry in self.entries:
            if entry.section is not current:
                current = entry.section
                lines.append(f"## {_HEADINGS[current]}")
            lines.append(entry.text)
        return "\n".join(lines)

    def summary(self) -> dict[str, object]:
        """Recorded with the context package: enough to reproduce and audit it."""
        return {
            "role": self.role.value,
            "context_version": self.context_version,
            "entries": {e.entry_id: e.content_sha256 for e in self.entries},
            "omitted": [o.model_dump(mode="json") for o in self.omitted],
            "conflicts": [c.model_dump(mode="json") for c in self.conflicts],
        }


_HEADINGS = {
    Section.CORRECTION: "Attorney corrections (these override anything that conflicts)",
    Section.INSTRUCTION: "Attorney instructions",
    Section.FACT: "Approved facts",
    Section.ISSUE: "Approved issues",
    Section.AUTHORITY: "Approved authorities",
    Section.HISTORY: "Earlier questions in this conversation",
}
