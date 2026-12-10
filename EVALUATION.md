# Evaluation (WP14)

The harness is `lexgraph.evaluation`; run it with `lexgraph-admin evaluate <benchmark.jsonl>`.
It reports measured numbers for a named benchmark version, corpus snapshot and configuration,
and nothing else.

## Status

- **Built and tested.** The harness, metrics, benchmark format and retrieval ablation runner
  are tested on a SYNTHETIC benchmark (`datasets/fixtures/synthetic/benchmark_dev.jsonl`).
  Those tests check the arithmetic and the wiring. **They are not accuracy results.**
- **Not done: real accuracy evaluation.** It needs three things:
  1. the real corpus (blocked by OPEN-2);
  2. benchmark cases labelled by procurement-law attorneys, with a held-out test split;
  3. configured model and embedding providers (OPEN-6).

  No accuracy, recall or hallucination figures exist for this system yet.

## Benchmark format

The file is JSONL. Line 1 is a header (`name`, `version`, `is_synthetic`, `labelled_by`,
`description`). Every following line is one case, each with a `case_id` and a `split`
(`dev` or `test`):

| Type | Gold label | Metrics |
|---|---|---|
| `retrieval` | graded relevance (1–3) per paragraph id; up to 8 query rewrites; optional metadata filters | recall@k, precision@k, MRR, nDCG@k |
| `citation` | exact spans: (kind, key, start, end) | micro precision, recall, F1 (exact match) |
| `quote` | whether the quotation faithfully reproduces the source | accuracy; **false-acceptance rate** on unfaithful quotes |

`unsupported_acceptance_rate` and `confusion` (in `metrics.py`) score assertion-support
verdicts once a labelled assertion set exists. The primary safety metric is the share of
gold-unsupported or contradicted assertions that the system labels `supported`.

## Rules

- **Test split.** The `test` split is excluded unless `--allow-test` is passed, and the
  report records that it was included. Tune only on `dev`.
- **Unjudged results.** These count as non-relevant, so scores are lower bounds when
  judging is incomplete.
- **Synthetic benchmarks.** Their reports carry a notice that the numbers are not accuracy
  results.
- **Degraded runs.** Cases whose retrieval was degraded (a backend failure) are listed per
  experiment.
- **Unconfigured backends.** An experiment whose backend is not configured is `skipped`
  with the reason. It is never replaced by a different configuration.

## Retrieval ablations

These are this implementation's definitions. Reconcile them with the master brief's
E1–E8 before the first real evaluation.

| Id | Configuration |
|---|---|
| E1 | lexical (PostgreSQL full-text search) |
| E2 | dense (embeddings + vector index) |
| E3 | E1 + E2, fused with reciprocal rank fusion |
| E4 | E3 + exact citation lookup |
| E5 | E4 + cross-encoder reranking |
| E6 | E5 + citation-graph co-citation expansion |
| E7 | E6 + multi-query (the case's query rewrites) |
| E8 | E7 + the case's metadata filters |

## Not yet built (needs real data or labels)

- End-to-end evaluation of research reports (assertion-level support, citation existence,
  counterargument quality). It needs attorney-labelled reports.
- Inter-annotator agreement tooling for the labelling process.
- Model-comparison runs (OPEN-6).
