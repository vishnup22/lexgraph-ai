"""Evidence sets supplied to agents: the exact passages, their registry, and their audit record.

Passages are always re-loaded from PostgreSQL (the system of record) and registered with
integrity checks; an agent can only cite ids inside the scope built here.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from lexgraph.common.hashing import sha256_text
from lexgraph.documents.model import DocumentVersion
from lexgraph.evidence.registry import EvidenceRegistry
from lexgraph.gateway.prompts import EvidenceItem, RenderedPrompt, evidence_block
from lexgraph.persistence.corpus import CorpusRepository
from lexgraph.workflows.model import ContextPackage

MAX_EVIDENCE_CHARS = 60_000


class PassageRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    paragraph_id: str
    document_id: str
    title: str
    text: str


@dataclass(frozen=True, slots=True)
class EvidenceSet:
    passages: tuple[PassageRef, ...]
    registry: EvidenceRegistry
    omitted: tuple[str, ...] = ()  # requested ids not supplied (not loadable, or over budget)

    @property
    def scope(self) -> frozenset[str]:
        return frozenset(p.paragraph_id for p in self.passages)

    def block(self) -> str:
        return evidence_block(
            [EvidenceItem(evidence_id=p.paragraph_id, text=p.text) for p in self.passages]
        )

    def subset(self, paragraph_ids: Sequence[str]) -> "EvidenceSet":
        wanted = set(paragraph_ids)
        kept = tuple(p for p in self.passages if p.paragraph_id in wanted)
        return EvidenceSet(
            kept, self.registry, tuple(sorted(wanted - {p.paragraph_id for p in kept}))
        )

    def package(self, prompt: RenderedPrompt, extra: Mapping[str, object]) -> ContextPackage:
        """Audit record: prompt version and hash, plus each evidence id with its text hash."""
        return ContextPackage(
            prompt_key=prompt.key,
            evidence_ids=tuple(p.paragraph_id for p in self.passages),
            content={
                **extra,
                "prompt_hash": prompt.content_hash,
                "rendered_sha256": sha256_text(prompt.system + prompt.user),
                "evidence": [
                    {"id": p.paragraph_id, "text_sha256": sha256_text(p.text)}
                    for p in self.passages
                ],
            },
        )


def _version_id(paragraph_id: str) -> str:
    return paragraph_id.split("#", 1)[0]


def evidence_from_versions(
    versions: Sequence[DocumentVersion], paragraph_ids: Sequence[str]
) -> EvidenceSet:
    """Evidence set of ``paragraph_ids`` in order, up to ``MAX_EVIDENCE_CHARS``. Ids that
    cannot be loaded or do not fit are reported in ``omitted``, never silently dropped."""
    registry = EvidenceRegistry()
    paragraphs = {}
    for version in versions:
        registry.add(version)
        for paragraph in version.paragraphs:
            paragraphs[paragraph.paragraph_id] = (version, paragraph)
    passages: list[PassageRef] = []
    omitted: list[str] = []
    total = 0
    for paragraph_id in dict.fromkeys(paragraph_ids):
        if paragraph_id not in paragraphs:
            omitted.append(paragraph_id)  # not loadable: reported, never substituted
            continue
        version, paragraph = paragraphs[paragraph_id]
        if total + len(paragraph.text) > MAX_EVIDENCE_CHARS:
            omitted.append(paragraph_id)
            continue
        total += len(paragraph.text)
        passages.append(
            PassageRef(
                paragraph_id=paragraph_id,
                document_id=version.document_id,
                title=version.metadata.title,
                text=paragraph.text,
            )
        )
    return EvidenceSet(tuple(passages), registry, tuple(omitted))


async def load_evidence(corpus: CorpusRepository, paragraph_ids: Sequence[str]) -> EvidenceSet:
    version_ids = list(dict.fromkeys(_version_id(p) for p in paragraph_ids))
    return evidence_from_versions(await corpus.load_versions(version_ids), paragraph_ids)
