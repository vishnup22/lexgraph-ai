"""Evaluation runners: retrieval experiments, citation extraction, quotation checks.

The owner's experiments (EVALUATION.md):

  E1 keyword       PostgreSQL full-text search
  E2 dense         embeddings + vector index
  E3 hybrid        E1 + E2 fused with reciprocal rank fusion
  E4 reranking     E3 + cross-encoder reranking
  E5 graph         E4 + citation-graph co-citation expansion
  E6-E8            research workflow experiments, scored in ``evaluation/research.py``

Retrieval variants measured on top of E5, so their contribution stays visible:

  X1 exact citation lookup   X2 multi-query (case rewrites)   X3 case metadata filters

An experiment whose backend is not configured is reported as ``skipped`` with the reason;
it is never silently replaced by another configuration.
"""

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from lexgraph.citations.extract import extract_citations
from lexgraph.evaluation.benchmark import (
    Benchmark,
    CitationCase,
    QuoteCase,
    ResearchCase,
    RetrievalCase,
)
from lexgraph.evaluation.manifest import MOCK_PREFIX, ExperimentManifest
from lexgraph.evaluation.metrics import (
    mean,
    ndcg_at_k,
    precision_at_k,
    precision_recall_f1,
    recall_at_k,
    reciprocal_rank,
)
from lexgraph.evaluation.research import RESEARCH_EXPERIMENTS, ResearchEvidence, score_research
from lexgraph.retrieval.dense import EmbeddingClient, OpenAICompatibleEmbeddings
from lexgraph.retrieval.pipeline import RetrievalBackends, RetrievalConfig, RetrievalPipeline
from lexgraph.retrieval.rerank import HttpReranker, Reranker
from lexgraph.retrieval.types import MetadataFilter
from lexgraph.verification.quotes import verify_quotation

_ABSENT = "not configured"
_OFF = {"citation_lookup": False, "lexical": False, "dense": False}
_HYBRID = {**_OFF, "lexical": True, "dense": True}
_GRAPH = {**_HYBRID, "rerank": True, "graph_expansion": True}
EXPERIMENTS: dict[str, tuple[dict[str, bool], bool, bool]] = {
    # name: (retrieval switches, multi-query, metadata filters)
    "E1": ({**_OFF, "lexical": True}, False, False),
    "E2": ({**_OFF, "dense": True}, False, False),
    "E3": (_HYBRID, False, False),
    "E4": ({**_HYBRID, "rerank": True}, False, False),
    "E5": (_GRAPH, False, False),
    "X1": ({**_GRAPH, "citation_lookup": True}, False, False),
    "X2": (_GRAPH, True, False),
    "X3": (_GRAPH, False, True),
}


def experiment_config(name: str, k: int) -> dict[str, object]:
    """The full configuration, defaults included: a changed default changes the manifest."""
    switches, multi_query, filters = EXPERIMENTS[name]
    retrieval = RetrievalConfig(**switches, final_k=k).model_dump(mode="json")
    return {"retrieval": retrieval, "multi_query": multi_query, "metadata_filters": filters}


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
    manifest: ExperimentManifest
    manifest_sha256: str
    results: dict[str, Any]


def notice(benchmark: Benchmark, manifest: ExperimentManifest) -> str:
    parts = []
    if benchmark.header.is_synthetic:
        parts.append("SYNTHETIC benchmark: pipeline check only.")
    if manifest.uses_mock_models:
        parts.append("MOCK models: the numbers measure the scripted mock, not a model.")
    if parts:
        return " ".join([*parts, "These numbers are not accuracy results."])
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


def run_quotes(cases: Sequence[QuoteCase]) -> dict[str, float | int | list[str] | None]:
    """Accuracy, the false-acceptance rate on unfaithful quotations (safety metric), and the
    cases that differ from their gold label."""
    outcomes = [(c.verified, verify_quotation(c.quote, c.source).verified) for c in cases]
    negatives = [predicted for gold, predicted in outcomes if not gold]
    return {
        "cases": len(cases),
        "accuracy": mean([float(g == p) for g, p in outcomes]),
        "false_acceptance_rate": mean([float(p) for p in negatives]),
        "incorrect_cases": [c.case_id for c, (g, p) in zip(cases, outcomes, strict=True) if g != p],
    }


def backend_models(backends: RetrievalBackends | None) -> dict[str, str]:
    """The model behind each retrieval component, for the manifest. A client other than the
    production one is named MOCK, whatever model id it reports."""
    if backends is None:
        return {"lexical": _ABSENT}
    embeddings, reranker = backends.embeddings, backends.reranker
    return {
        "lexical": "postgres-full-text",
        "dense": _model(embeddings, OpenAICompatibleEmbeddings),
        "rerank": _model(reranker, HttpReranker),
        "vector_index": type(backends.vectors).__name__ if backends.vectors else _ABSENT,
        "graph": type(backends.graph).__name__ if backends.graph else _ABSENT,
    }


def _model(client: EmbeddingClient | Reranker | None, production: type) -> str:
    if client is None:
        return _ABSENT
    return client.model_id if isinstance(client, production) else MOCK_PREFIX + client.model_id


class EvaluationSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    snapshot_id: int | None
    code_version: str
    allow_test: bool = False
    k: int = 10


def manifest_for(
    benchmark: Benchmark,
    backends: RetrievalBackends | None,
    settings: EvaluationSettings,
    research: ResearchEvidence | None = None,
) -> ExperimentManifest:
    """Describe the evaluation from what it actually runs with."""
    experiments = {name: experiment_config(name, settings.k) for name in EXPERIMENTS}
    return ExperimentManifest(
        benchmark=benchmark.header.name,
        benchmark_version=benchmark.header.version,
        benchmark_sha256=benchmark.sha256,
        is_synthetic=benchmark.header.is_synthetic,
        includes_test_split=settings.allow_test,
        snapshot_id=settings.snapshot_id,
        code_version=settings.code_version,
        experiments=experiments | (RESEARCH_EXPERIMENTS if research else {}),
        models=backend_models(backends),
        k=settings.k,
        research=research.setup if research else None,
    )


def _skipped(experiments: Iterable[str], reason: str) -> list[dict[str, Any]]:
    return [
        ExperimentResult(experiment=name, status="skipped", reason=reason).model_dump()
        for name in experiments
    ]


def _research_results(
    cases: Sequence[ResearchCase], research: ResearchEvidence | None, snapshot_id: int | None
) -> list[dict[str, Any]]:
    if research is None:
        return _skipped(
            RESEARCH_EXPERIMENTS, "no research runs were supplied (agents/experiments.py runs them)"
        )
    if research.setup.snapshot_id != snapshot_id:
        raise ValueError("the research runs used a different corpus snapshot")
    unknown = research.observations.keys() - {c.case_id for c in cases}
    if unknown:
        raise ValueError(f"research runs of cases outside this evaluation: {sorted(unknown)}")
    return [r.model_dump() for r in score_research(cases, research)]


async def evaluate(
    benchmark: Benchmark,
    backends: RetrievalBackends | None,
    settings: EvaluationSettings,
    research: ResearchEvidence | None = None,
) -> EvaluationReport:
    """Run the retrieval, citation and quotation experiments, score the supplied research
    runs, and embed the manifest built from what was actually used."""
    allow_test, snapshot_id = settings.allow_test, settings.snapshot_id
    results: dict[str, Any] = {
        "citations": run_citations(benchmark.select(CitationCase, allow_test=allow_test)),
        "quotes": run_quotes(benchmark.select(QuoteCase, allow_test=allow_test)),
    }
    retrieval_cases = benchmark.select(RetrievalCase, allow_test=allow_test)
    if retrieval_cases and (backends is None or snapshot_id is None):
        results["retrieval"] = _skipped(EXPERIMENTS, "no retrieval backends or no active snapshot")
    elif retrieval_cases and backends is not None and snapshot_id is not None:
        experiments = await run_retrieval(retrieval_cases, backends, snapshot_id, k=settings.k)
        results["retrieval"] = [e.model_dump() for e in experiments]
    research_cases = benchmark.select(ResearchCase, allow_test=allow_test)
    if research_cases or research is not None:
        results["research"] = _research_results(research_cases, research, snapshot_id)
    manifest = manifest_for(benchmark, backends, settings, research)
    return EvaluationReport(
        benchmark=benchmark.header.name,
        benchmark_version=benchmark.header.version,
        benchmark_sha256=benchmark.sha256,
        is_synthetic=benchmark.header.is_synthetic,
        includes_test_split=allow_test,
        snapshot_id=snapshot_id,
        created_at=datetime.now(UTC),
        notice=notice(benchmark, manifest),
        manifest=manifest,
        manifest_sha256=manifest.sha256(),
        results=results,
    )
