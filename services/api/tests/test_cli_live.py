"""Admin CLI against a live PostgreSQL database (skipped with a reason if unavailable).
No network acquisition is performed: the acquire command is tested only for refusal."""

import json
import re
from pathlib import Path

import pytest

from lexgraph.acquisition.fetcher import AcquisitionNotAuthorizedError
from lexgraph_api import cli
from lexgraph_api.cli import main

FIXTURES = Path(__file__).resolve().parents[3] / "datasets" / "fixtures" / "synthetic"


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, object]]:
    code = main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_operator_workflow(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LEXGRAPH_DATABASE_URL", database_url)
    assert run(capsys, "migrate") == (0, {"applied": []})  # already applied by the fixture
    assert run(capsys, "create-tenant", "firm-a", "Firm A")[0] == 0

    # Regression: operator errors are reported as JSON on stderr with exit code 2, not a traceback.
    assert main(["snapshot", "create", "empty"]) == 2
    assert "at least one version" in json.loads(capsys.readouterr().err)["error"]
    assert main(["ingest-jsonl", "missing.jsonl", "--source-system", "x", "--license", "y"]) == 2
    assert "FileNotFoundError" in json.loads(capsys.readouterr().err)["error"]

    monkeypatch.delenv("LEXGRAPH_BOOTSTRAP_PASSWORD", raising=False)
    with pytest.raises(SystemExit, match="LEXGRAPH_BOOTSTRAP_PASSWORD"):
        main(["create-user", "--tenant", "firm-a", "--email", "a@a.example", "--name", "A"])
    monkeypatch.setenv("LEXGRAPH_BOOTSTRAP_PASSWORD", "a sufficiently long passphrase")
    code, created = run(
        capsys, "create-user", "--tenant", "firm-a", "--email", "a@a.example", "--name", "Admin"
    )
    assert code == 0
    assert "user_id" in created

    # One valid record and four invalid lines: the import is reported as partial (exit 1).
    code, report = run(
        capsys,
        "ingest-jsonl",
        str(FIXTURES / "gao_records.jsonl"),
        "--source-system",
        "gao_corpus",
        "--license",
        "test",
    )
    assert code == 1
    (stored,) = report["stored"]  # type: ignore[misc]
    assert str(stored).startswith("gao_corpus:b-900001.2@")
    assert sorted(report["invalid_lines"]) == ["2", "3", "4", "5"]
    assert report["complete"] is False

    code, snapshot = run(capsys, "snapshot", "create", "first")
    assert code == 0
    snapshot_id = str(snapshot["snapshot"]["snapshot_id"])  # type: ignore[index]
    code, activated = run(capsys, "snapshot", "activate", snapshot_id)
    assert activated["snapshot"]["is_active"] is True  # type: ignore[index]
    benchmark = str(FIXTURES / "benchmark_dev.jsonl")
    code, evaluation = run(capsys, "evaluate", benchmark, "--code-version", "test")
    assert code == 0
    assert evaluation["is_synthetic"] is True
    assert evaluation["manifest"]["code_version"] == "declared:test"  # type: ignore[index]
    assert evaluation["snapshot_id"] == int(snapshot_id)
    assert evaluation["results"]["citations"]["cases"] == 3  # type: ignore[index]
    with pytest.raises(SystemExit, match="graph store not configured"):
        main(["index", "graph"])
    with pytest.raises(SystemExit, match="dense retrieval not configured"):
        main(["index", "vectors"])
    with pytest.raises(SystemExit, match="model gateway not configured"):
        main(["worker"])


def test_acquisition_requires_authorization(
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LEXGRAPH_DATABASE_URL", database_url)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "source_system": "example",
                "description": "test",
                "license": "CC0-1.0",
                "allowed_hosts": ["data.example.org"],
                "min_request_interval_seconds": 1,
                "items": [{"source_key": "a", "url": "https://data.example.org/a.txt"}],
            }
        ),
        encoding="utf-8",
    )
    assert main(["acquire", str(manifest), "--raw-dir", str(tmp_path / "raw")]) == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error.startswith(AcquisitionNotAuthorizedError.__name__)
    assert not (tmp_path / "raw").exists()  # nothing was fetched or written


def test_the_evaluated_code_version_is_read_from_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """LEX-011 review regression: the manifest's code version was free text nobody checked."""
    assert re.fullmatch(r"[0-9a-f]{40}(-dirty)?", cli.checkout_version())
    monkeypatch.setattr(cli, "__file__", str(Path(json.__file__)))  # not in a checkout of ours
    with pytest.raises(ValueError, match="--code-version"):
        cli.checkout_version()
    monkeypatch.setattr("lexgraph_api.cli.shutil.which", lambda _name: None)
    with pytest.raises(ValueError, match="git is not available"):
        cli.checkout_version()
