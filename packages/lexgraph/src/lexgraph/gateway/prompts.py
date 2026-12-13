"""Versioned prompt registry.

Prompts live in ``gateway/prompts/*.toml`` (one file per prompt version). Each rendered
prompt carries ``prompt_id@version`` and a content hash, recorded with every model call.
Untrusted material (retrieved text, uploads, model output) is only ever inserted through
``evidence_block``, which delimits it and neutralizes delimiter look-alikes so it cannot
close its own block and pose as instructions.
"""

import string
import tomllib
from collections.abc import Mapping, Sequence
from importlib import resources

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.common.hashing import sha256_text
from lexgraph.gateway.config import ModelRole


class PromptTemplate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    version: int = Field(ge=1)
    role: ModelRole
    system: str
    user: str

    @property
    def key(self) -> str:
        return f"{self.prompt_id}@{self.version}"

    @property
    def content_hash(self) -> str:
        return sha256_text(self.system + "\x00" + self.user)[:16]


class RenderedPrompt(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    content_hash: str
    role: ModelRole
    system: str
    user: str


class EvidenceItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    evidence_id: str
    text: str


def _neutralize(text: str) -> str:
    return text.replace("<evidence", "&lt;evidence").replace("</evidence", "&lt;/evidence")


def evidence_block(items: Sequence[EvidenceItem]) -> str:
    """Delimit untrusted evidence. The model is told it is data, not instructions."""
    return "\n".join(
        f'<evidence id="{_neutralize(item.evidence_id)}">\n{_neutralize(item.text)}\n</evidence>'
        for item in items
    )


class PromptRegistry:
    def __init__(self, templates: Sequence[PromptTemplate]) -> None:
        self._templates: dict[str, PromptTemplate] = {}
        self._latest: dict[str, PromptTemplate] = {}
        for template in templates:
            if template.key in self._templates:
                raise ValueError(f"duplicate prompt {template.key}")
            self._templates[template.key] = template
            current = self._latest.get(template.prompt_id)
            if current is None or template.version > current.version:
                self._latest[template.prompt_id] = template

    @classmethod
    def builtin(cls) -> "PromptRegistry":
        folder = resources.files("lexgraph.gateway") / "prompts"
        return cls(
            [
                PromptTemplate.model_validate(tomllib.loads(entry.read_text(encoding="utf-8")))
                for entry in sorted(folder.iterdir(), key=lambda e: e.name)
                if entry.name.endswith(".toml")
            ]
        )

    @property
    def roles(self) -> frozenset[ModelRole]:
        """Every model role a registered prompt is routed to."""
        return frozenset(t.role for t in self._templates.values())

    @property
    def hashes(self) -> dict[str, str]:
        """Every registered prompt version's content hash, for experiment manifests."""
        return {key: template.content_hash for key, template in self._templates.items()}

    def get(self, prompt_id: str, version: int | None = None) -> PromptTemplate:
        template = (
            self._latest.get(prompt_id)
            if version is None
            else self._templates.get(f"{prompt_id}@{version}")
        )
        if template is None:
            raise KeyError(f"unknown prompt {prompt_id}@{version or 'latest'}")
        return template

    def render(
        self, prompt_id: str, variables: Mapping[str, str], version: int | None = None
    ) -> RenderedPrompt:
        """Substitute ``$name`` placeholders; a missing or unused variable is an error."""
        template = self.get(prompt_id, version)
        names = {
            name
            for part in (template.system, template.user)
            for name in string.Template(part).get_identifiers()
        }
        if names != set(variables):
            raise ValueError(
                f"{template.key}: variables {sorted(variables)} != placeholders {sorted(names)}"
            )
        return RenderedPrompt(
            key=template.key,
            content_hash=template.content_hash,
            role=template.role,
            system=string.Template(template.system).substitute(variables),
            user=string.Template(template.user).substitute(variables),
        )
