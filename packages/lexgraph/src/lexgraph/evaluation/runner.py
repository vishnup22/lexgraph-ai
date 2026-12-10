"""Evaluation runners: retrieval ablations (E1-E8), citation extraction, quotation checks.

Experiment definitions (this implementation; see EVALUATION.md):

  E1 lexical (PostgreSQL full-text)          E5 E4 + cross-encoder reranking
  E2 dense (embeddings + vector index)       E6 E5 + citation-graph expansion
  E3 hybrid E1+E2 with RRF                   E7 E6 + multi-query (case rewrites)
  E4 E3 + exact citation lookup              E8 E7 + case metadata filters

An experiment whose backend is not configured is reported as ``skipped`` with the reason;
it is never silently replaced by another configuration.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from lexgraph.citations.extract import extract_citations
from lexgraph.evaluation.benchmark import Benchmark, CitationCase, QuoteCase, RetrievalCase
from lexgraph.evaluation.metrics import (
    mean,
    ndcg_at_k,
    precision_at_k,
    precision_recall_f1,
    recall_at_k,
    reciprocal_rank,
)
from lexgraph.retrieval.pipeline import RetrievalBackends, RetrievalConfig, RetrievalPipeline
from lexgraph.retrieval.types import MetadataFilter
from lexgraph.verification.quotes import verify_quotation

_OFF = {"citation_lookup": False, "lexical": False, "dense": False}
EXPERIMENTS: dict[str, tuple[dict[str, bool], bool, bool]] = {
    # name: (retrieval switches, multi-query, metadata filters)
    "E1": ({**_OFF, "lexical": True}, False, False),
    "E2": ({**_OFF, "dense": True}, False, False),
    "E3": ({**_OFF, "lexical": True, "dense": True}, False, False),
    "E4": ({"citation_lookup": True, "lexical": True, "dense": True}, False, False),
    "E5": ({"citation_lookup": True, "lexical": True, "dense": True, "rerank": True}, False, False),
    "E6": (
        {
            "citation_lookup": True,
            "lexical": True,
            "dense": True,
            "rerank": True,
            "graph_expansion": True,
        },
        False,
        False,
    ),
    "E7": (
        {
            "citation_lookup": True,
            "lexical": True,
            "dense": True,
            "rerank": True,
            "graph_expansion": True,
        },
        True,
        False,
    ),
    "E8": (
        {
            "citation_lookup": True,
            "lexical": True,
            "dense": True,
            "rerank": True,
            "graph_expansion": True,
        },
        True,
        True,
    ),
}


class ExperimentResult(BaseModel):
    experiment: str
    status: str  # "ran" or "skipped"
    reason: str | None = None
    cases: int = 0
    metrics: dict[str, float | None] = {}
    degraded_cases: list[str] = []
    per_case: dict[str, dict[str, float]] = {}


class EvaluationReport(BaseModel):
    benchmark: str
    benchmark_version: str
    benchmark_sha256: str
    is_synthetic: bool
    includes_test_split: bool
    snapshot_id: int | None
    created_at: datetime
    notice: str
    results: dict[str, Any]


def _notice(benchmark: Benchmark) -> str:
    if benchmark.header.is_synthetic:
        return "SYNTHETIC benchmark: pipeline check only. These numbers are not accuracy results."
    return "Results apply only to this benchmark version, corpus snapshot and configuration."


async def run_retrieval(
    cases: Sequence[RetrievalCase],
    backends: RetrievalBackends,
    snapshot_id: int,
    experiments: Sequence[str] = tuple(EXPERIMENTS),
    k: int = 10,
) -> list[ExperimentResult]:
    results = []
    for name in experiments:
        switches, multi_query, use_filters = EXPERIMENTS[name]
        try:
            pipeline = RetrievalPipeline(backends, RetrievalConfig(**switches, final_k=k))
        except ValueError as error:
            results.append(ExperimentResult(experiment=name, status="skipped", reason=str(error)))
            continue
        result = ExperimentResult(experiment=name, status="ran", cases=len(cases))
        for case in cases:
            queries = case.queries if multi_query else case.queries[:1]
            flt = case.filters if use_filters else MetadataFilter()
            passages, trace = await pipeline.retrieve(queries, snapshot_id, flt)
            ranked = [p.paragraph_id for p in passages]
            if trace.degraded:
                result.degraded_cases.append(case.case_id)
            result.per_case[case.case_id] = {
                f"recall@{k}": recall_at_k(ranked, case.relevant, k),
                f"precision@{k}": precision_at_k(ranked, case.relevant, k),
                "mrr": reciprocal_rank(ranked, case.relevant),
                f"ndcg@{k}": ndcg_at_k(ranked, case.relevant, k),
            }
        for metric in (f"recall@{k}", f"precision@{k}", "mrr", f"ndcg@{k}"):
            result.metrics[metric] = mean([m[metric] for m in result.per_case.values()])
        results.append(result)
    return results


def run_citations(cases: Sequence[CitationCase]) -> dict[str, float | int]:
    """Micro-averaged exact-match P/R/F1 over (kind, key, start, end)."""
    predicted: set[object] = set()
    gold: set[object] = set()
    for case in cases:
        predicted |= {
            (case.case_id, c.kind.value, c.key, c.start, c.end)
            for c in extract_citations(case.text)
        }
        gold |= {(case.case_id, g.kind.value, g.key, g.start, g.end) for g in case.gold}
    precision, recall, f1 = precision_recall_f1(predicted, gold)
    return {"cases": len(cases), "precision": precision, "recall": recall, "f1": f1}


def run_quotes(cases: Sequence[QuoteCase]) -> dict[str, float | int | None]:
    """Accuracy, plus the false-acceptance rate on unfaithful quotations (safety metric)."""
    outcomes = [(c.verified, verify_quotation(c.quote, c.source).verified) for c in cases]
    negatives = [predicted for gold, predicted in outcomes if not gold]
    return {
        "cases": len(cases),
        "accuracy": mean([float(g == p) for g, p in outcomes]),
        "false_acceptance_rate": mean([float(p) for p in negatives]),
    }


async def evaluate(
    benchmark: Benchmark,
    backends: RetrievalBackends | None,
    snapshot_id: int | None,
    *,
    allow_test: bool = False,
) -> EvaluationReport:
    results: dict[str, Any] = {
        "citations": run_citations(benchmark.select(CitationCase, allow_test=allow_test)),
        "quotes": run_quotes(benchmark.select(QuoteCase, allow_test=allow_test)),
    }
    retrieval_cases = benchmark.select(RetrievalCase, allow_test=allow_test)
    if backends is not None and snapshot_id is not None and retrieval_cases:
        experiments = await run_retrieval(retrieval_cases, backends, snapshot_id)
        results["retrieval"] = [e.model_dump() for e in experiments]
    return EvaluationReport(
        benchmark=benchmark.header.name,
        benchmark_version=benchmark.header.version,
        benchmark_sha256=benchmark.sha256,
        is_synthetic=benchmark.header.is_synthetic,
        includes_test_split=allow_test,
        snapshot_id=snapshot_id,
        created_at=datetime.now(UTC),
        notice=_notice(benchmark),
        results=results,
    )
