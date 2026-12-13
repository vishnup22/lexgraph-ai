"""Enforce the layering declared in AGENTS.md §11 by inspecting imports statically."""

import ast
from pathlib import Path

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[1] / "src" / "lexgraph"

ALLOWED: dict[str, set[str]] = {
    "common": set(),
    "documents": {"common"},
    "citations": {"common"},
    "policy": {"common", "documents"},
    "evidence": {"common", "documents"},
    "ingestion": {"common", "documents", "citations", "policy"},
    "persistence": {"common", "documents", "ingestion"},
    "acquisition": {"common", "documents", "citations"},
    "ontology": {"common", "documents", "citations", "ingestion", "persistence", "security"},
    "retrieval": {"common", "documents", "citations", "ingestion", "ontology", "persistence"},
    "gateway": {"common"},
    "verification": {"common", "documents", "citations", "evidence", "persistence"},
    "security": {"common", "persistence"},
    "workflows": {"common", "persistence", "gateway", "security"},
    "context": {"common", "persistence", "security", "workflows"},
    "evaluation": {"common", "citations", "retrieval", "verification"},
    "agents": {
        "common",
        "context",
        "documents",
        "evaluation",
        "evidence",
        "gateway",
        "ontology",
        "persistence",
        "policy",
        "retrieval",
        "security",  # the evaluator and their matters, for evaluation runs (LEX-011)
        "verification",
        "workflows",
    },
}


def _lexgraph_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    return {m.split(".")[1] for m in modules if m.startswith("lexgraph.") and "." in m}


def layer_violations(root: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        name = relative.as_posix()
        if len(relative.parts) == 1:
            continue
        layer = relative.parts[0]
        if layer not in ALLOWED:
            violations.append(f"{name}: layer '{layer}' is not declared in ALLOWED")
            continue
        for imported in sorted(_lexgraph_imports(path) - ALLOWED[layer] - {layer}):
            violations.append(f"{name}: '{layer}' must not import '{imported}'")
    return violations


def test_layers_respect_allowed_dependencies() -> None:
    assert layer_violations(SOURCE_ROOT) == []


def test_every_declared_layer_exists() -> None:
    assert {p.name for p in SOURCE_ROOT.iterdir() if p.is_dir() and p.name != "__pycache__"} == set(
        ALLOWED
    )


def test_checker_detects_a_seeded_violation(tmp_path: Path) -> None:
    common = tmp_path / "common"
    common.mkdir()
    (common / "bad.py").write_text("from lexgraph.ingestion.pipeline import normalize_source\n")
    (tmp_path / "rogue").mkdir()
    (tmp_path / "rogue" / "x.py").write_text("import os\n")
    assert layer_violations(tmp_path) == [
        "common/bad.py: 'common' must not import 'ingestion'",
        "rogue/x.py: layer 'rogue' is not declared in ALLOWED",
    ]


@pytest.mark.parametrize("layer", sorted(ALLOWED))
def test_layer_has_no_relative_imports(layer: str) -> None:
    for path in (SOURCE_ROOT / layer).rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        relative = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level > 0]
        assert relative == [], f"{path} uses relative imports, which bypass the layer check"
