"""Evaluation harness tests (WP14). The benchmark used here is SYNTHETIC: these tests check
metric arithmetic and pipeline wiring, never extraction or verification accuracy."""

import math
from pathlib import Path

import pytest

from lexgraph.evaluation.benchmark import CitationCase, QuoteCase, Split, load_benchmark
from lexgraph.evaluation.metrics import (
    confusion,
    mean,
    ndcg_at_k,
    precision_at_k,
    precision_recall_f1,
    recall_at_k,
    reciprocal_rank,
    unsupported_acceptance_rate,
)
from lexgraph.evaluation.runner import EvaluationSettings, evaluate, run_citations, run_quotes

BENCHMARK = Path(__file__).resolve().parents[3] / "datasets/fixtures/synthetic/benchmark_dev.jsonl"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


RANKED = ["a", "x", "b", "y"]
RELEVANT = {"a": 3, "b": 1, "c": 2}


class TestMetrics:
    def test_ranking_metrics(self) -> None:
        assert recall_at_k(RANKED, RELEVANT, 2) == pytest.approx(1 / 3)
        assert recall_at_k(RANKED, RELEVANT, 4) == pytest.approx(2 / 3)
        assert precision_at_k(RANKED, RELEVANT, 4) == pytest.approx(0.5)
        assert reciprocal_rank(["x", "b"], RELEVANT) == pytest.approx(0.5)
        assert reciprocal_rank(["x"], RELEVANT) == 0.0

    def test_ndcg_matches_hand_computation(self) -> None:
        actual = 7 / math.log2(2) + 1 / math.log2(4)
        ideal = 7 / math.log2(2) + 3 / math.log2(3) + 1 / math.log2(4)
        assert ndcg_at_k(RANKED, RELEVANT, 4) == pytest.approx(actual / ideal)
        assert ndcg_at_k(["a", "c", "b"], RELEVANT, 3) == pytest.approx(1.0)

    def test_undefined_metrics_raise(self) -> None:
        with pytest.raises(ValueError, match="recall"):
            recall_at_k(RANKED, {}, 3)
        with pytest.raises(ValueError, match="nDCG"):
            ndcg_at_k(RANKED, {}, 3)
        with pytest.raises(ValueError, match="positive"):
            precision_at_k(RANKED, RELEVANT, 0)

    def test_set_metrics(self) -> None:
        assert precision_recall_f1(set(), set()) == (1.0, 1.0, 1.0)
        assert precision_recall_f1({1}, set()) == (0.0, 0.0, 0.0)
        assert precision_recall_f1(set(), {1}) == (0.0, 0.0, 0.0)
        p, r, f = precision_recall_f1({1, 2}, {2, 3, 4})
        assert (p, r) == (0.5, pytest.approx(1 / 3))
        assert f == pytest.approx(0.4)
        assert mean([]) is None

    def test_safety_metrics(self) -> None:
        pairs = [
            ("supported", "supported"),
            ("unsupported", "supported"),
            ("contradicted", "unsupported"),
            ("unsupported", "unsupported"),
        ]
        assert unsupported_acceptance_rate(pairs) == pytest.approx(1 / 3)
        assert unsupported_acceptance_rate([("supported", "supported")]) is None
        matrix = confusion(pairs)
        assert matrix["unsupported"]["supported"] == 1
        assert matrix["supported"]["contradicted"] == 0


class TestBenchmark:
    def test_synthetic_benchmark_loads_and_hides_test_split(self) -> None:
        benchmark = load_benchmark(BENCHMARK)
        assert benchmark.header.is_synthetic
        dev = benchmark.select(QuoteCase, allow_test=False)
        assert {c.split for c in dev} == {Split.DEV}
        assert len(benchmark.select(QuoteCase, allow_test=True)) == len(dev) + 1

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ("", "empty"),
            (
                '{"type":"citation","case_id":"a","split":"dev","text":"x","gold":[]}\n{"bad":1}',
                "invalid case",
            ),
            (
                '{"type":"citation","case_id":"a","split":"dev","text":"x","gold":[]}\n'
                '{"type":"citation","case_id":"a","split":"dev","text":"y","gold":[]}',
                "duplicate",
            ),
        ],
    )
    def test_invalid_benchmarks_are_rejected(self, tmp_path: Path, body: str, message: str) -> None:
        header = BENCHMARK.read_text(encoding="utf-8").splitlines()[0]
        path = tmp_path / "b.jsonl"
        path.write_text(f"{header}\n{body}" if body else "", encoding="utf-8")
        with pytest.raises(ValueError, match=message):
            load_benchmark(path)


class TestRunners:
    def test_citation_runner_scores_exact_spans(self) -> None:
        cases = load_benchmark(BENCHMARK).select(CitationCase, allow_test=False)
        assert run_citations(cases) == {"cases": 3, "precision": 1.0, "recall": 1.0, "f1": 1.0}
        wrong = cases[0].model_copy(update={"gold": cases[0].gold[:1]})
        scored = run_citations([wrong])
        assert scored["precision"] == 0.5
        assert scored["recall"] == 1.0

    def test_quote_runner_reports_false_acceptance(self) -> None:
        cases = load_benchmark(BENCHMARK).select(QuoteCase, allow_test=False)
        assert run_quotes(cases) == {
            "cases": 3,
            "accuracy": 1.0,
            "false_acceptance_rate": 0.0,
            "incorrect_cases": [],
        }

    @pytest.mark.anyio
    async def test_report_is_labelled_synthetic_and_skips_retrieval_without_backends(
        self,
    ) -> None:
        benchmark = load_benchmark(BENCHMARK)
        settings = EvaluationSettings(snapshot_id=None, code_version="test")
        report = await evaluate(benchmark, None, settings)
        assert report.is_synthetic
        assert "not accuracy results" in report.notice
        assert report.manifest_sha256 == report.manifest.sha256()
        assert report.manifest.benchmark_sha256 == benchmark.sha256
        assert "MOCK" not in report.notice  # no model was used
        assert not report.includes_test_split
        assert "retrieval" not in report.results
        assert report.results["quotes"]["cases"] == 3


@pytest.mark.parametrize(
    "case",
    [
        '{"type":"citation","case_id":"a","split":"dev","text":"x",'
        '"gold":[{"kind":"fra","key":null,"start":0,"end":1}]}',
        '{"type":"retrieval","case_id":"r","split":"dev","queries":["q"],"relevant":{"p":4}}',
        '{"type":"retrieval","case_id":"r","split":"dev","queries":["q"],"relevant":{"p":0}}',
    ],
)
def test_invalid_gold_labels_are_rejected(tmp_path: Path, case: str) -> None:
    header = BENCHMARK.read_text(encoding="utf-8").splitlines()[0]
    path = tmp_path / "b.jsonl"
    path.write_text(f"{header}\n{case}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid case"):
        load_benchmark(path)
