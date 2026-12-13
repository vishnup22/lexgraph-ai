"""Experiment manifests: everything needed to reproduce, or to refuse to compare, a run.

A manifest names the benchmark (name, version, file hash), the corpus snapshot, the code
version, the full experiment configurations and the model behind every component. Its hash
is the identity of the experiment: two reports are comparable only when their manifests'
hashes match. Any component other than a production client is named ``MOCK:<id>`` by the
code that describes it, so a MOCK result can never pass for a real one.
"""

from pydantic import BaseModel, ConfigDict, Field

from lexgraph.common.hashing import sha256_json

MOCK_PREFIX = "MOCK:"


class ResearchSetup(BaseModel):
    """What the research runs of E6-E8 were made with."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow_version: int
    snapshot_id: int
    context_version: int  # of the evaluation matter; its approved items feed the planner
    models: dict[str, str]  # model role or retrieval component -> model id
    prompts: dict[str, str]  # prompt key -> content hash
    retrieval: dict[str, object]
    budget: dict[str, int]


class ExperimentManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    benchmark: str
    benchmark_version: str
    benchmark_sha256: str
    is_synthetic: bool
    includes_test_split: bool
    snapshot_id: int | None
    code_version: str = Field(min_length=1, max_length=100)  # e.g. a git commit
    experiments: dict[str, dict[str, object]]  # name -> configuration
    models: dict[str, str]  # retrieval component -> model id
    k: int = Field(ge=1, le=100)
    research: ResearchSetup | None = None  # None: no research runs in this report

    @property
    def uses_mock_models(self) -> bool:
        named = [*self.models.values(), *(self.research.models.values() if self.research else ())]
        return any(m.startswith(MOCK_PREFIX) for m in named)

    def sha256(self) -> str:
        return sha256_json(self.model_dump(mode="json"))
