"""Benchmark file format (JSONL, one case per line) and loading.

Every case carries a split. The ``test`` split is held out: it may only be evaluated with
``allow_test=True``, which reports exactly that; development and tuning use ``dev``
(AGENTS.md §9). A benchmark declares whether it is synthetic; synthetic results are
pipeline checks, never accuracy claims.
"""

import json
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from lexgraph.citations.patterns import CitationKind
from lexgraph.common.hashing import sha256_bytes
from lexgraph.retrieval.types import MetadataFilter


class Split(StrEnum):
    DEV = "dev"
    TEST = "test"


class _Case(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    case_id: str = Field(min_length=1, max_length=200)
    split: Split


Grade = Annotated[int, Field(ge=1, le=3)]
Trap = Annotated[str, Field(pattern=r"^\s*\S+\s+\S+\s+\S.*$", max_length=500)]


class RetrievalCase(_Case):
    type: Literal["retrieval"] = "retrieval"
    queries: list[str] = Field(min_length=1, max_length=8)  # first = primary; rest = rewrites
    filters: MetadataFilter = MetadataFilter()
    relevant: dict[str, Grade] = Field(min_length=1)  # paragraph id -> graded relevance


class GoldCitation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: CitationKind  # unknown kinds are rejected, not silently scored as misses
    key: str | None
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class CitationCase(_Case):
    type: Literal["citation"] = "citation"
    text: str = Field(min_length=1)
    gold: list[GoldCitation]


class QuoteCase(_Case):
    type: Literal["quote"] = "quote"
    quote: str
    source: str
    verified: bool  # gold: does the quotation faithfully reproduce the source?


class ResearchCase(_Case):
    """A research question (E6-E8): gold relevant paragraphs and known-false propositions
    (traps) that an accepted assertion must never state. A trap is a phrase of at least
    three words: a shorter one would match unrelated assertions."""

    type: Literal["research"] = "research"
    question: str = Field(min_length=10, max_length=4000)
    relevant: dict[str, Grade] = Field(min_length=1)
    traps: list[Trap] = Field(default_factory=list, max_length=20)


Case = Annotated[
    RetrievalCase | CitationCase | QuoteCase | ResearchCase, Field(discriminator="type")
]
_CASE = TypeAdapter(Case)


class BenchmarkHeader(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal["header"] = "header"
    name: str
    version: str
    is_synthetic: bool
    labelled_by: str
    description: str


class Benchmark(BaseModel):
    model_config = ConfigDict(frozen=True)

    header: BenchmarkHeader
    sha256: str
    cases: list[RetrievalCase | CitationCase | QuoteCase | ResearchCase]

    def select[T: _Case](self, kind: type[T], *, allow_test: bool) -> list[T]:
        splits = {Split.DEV, Split.TEST} if allow_test else {Split.DEV}
        return [c for c in self.cases if isinstance(c, kind) and c.split in splits]


def _lines(text: str) -> Iterator[tuple[int, str]]:
    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            yield number, line


def load_benchmark(path: Path) -> Benchmark:
    """Load and validate a benchmark. Any invalid line or duplicate case id is an error."""
    raw = path.read_bytes()
    lines = list(_lines(raw.decode("utf-8")))
    if not lines:
        raise ValueError(f"{path}: empty benchmark")
    header = BenchmarkHeader.model_validate_json(lines[0][1])
    cases = []
    for number, line in lines[1:]:
        try:
            cases.append(_CASE.validate_python(json.loads(line)))
        except ValueError as error:
            raise ValueError(f"{path}:{number}: invalid case: {error}") from error
    ids = [c.case_id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path}: duplicate case ids")
    return Benchmark(header=header, sha256=sha256_bytes(raw), cases=cases)
