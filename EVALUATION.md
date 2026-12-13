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
| `research` | graded relevant paragraphs; traps (known-false propositions) | E6–E8 metrics, below |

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

## Experiments E1–E8 (reconciled with the owner's definitions, LEX-011)

| Id | Owner's definition | This implementation | Level |
|---|---|---|---|
| E1 | keyword | PostgreSQL full-text search | retrieval |
| E2 | dense | embeddings + vector index | retrieval |
| E3 | hybrid | E1 + E2, reciprocal rank fusion | retrieval |
| E4 | reranking | E3 + cross-encoder reranking | retrieval |
| E5 | graph-assisted | E4 + citation-graph co-citation expansion | retrieval |
| E6 | multi-pass research | the multi-pass research workflow's drafted findings; an assertion is accepted when its author's quotations verify deterministically | research |
| E7 | independent verification | E6 + the independent verifier: accepted when supported or partially supported | research |
| E8 | full context-aware agentic architecture | E7 + the contrary-authority recheck: an assertion the recheck flags is not accepted | research |

The earlier retrieval-only variants are kept, measured on top of E5:
- X1: exact citation lookup.
- X2: multi-query (the case's rewrites).
- X3: the case's metadata filters.

**How E6–E8 are run** (`agents/experiments.py`, scored by `evaluation/research.py`):
- Each `research` case is one research run through the real workflow engine, with normal
  budgets, gates and audit trail.
- The matter's name must start with `EVALUATION: `. The harness refuses any other matter.
- The harness executes only its own runs, with a time limit per case.
- Nothing is approved. Once observed, a run is cancelled: its gate leaves the review
  inbox, and its outputs stay on record.
- The three experiments read the same run at different acceptance rules, because they
  differ only in which checks decide acceptance.
- A run that fails is listed as failed and excluded from the means. It is never scored as
  zero or as success.

**What E6–E8 do not isolate.** Matter context and the contrary-authority search act before
drafting, so all three experiments have them. Their effect needs separate runs (for
example, the same cases in a matter without context). The manifest records the matter's
context version.

**Research case gold labels:**
- graded relevant paragraphs;
- **traps**: propositions known to be false for the case, each a phrase of three or more
  words.

**Research metrics:**
- evidence recall (gold paragraphs cited by accepted assertions; E6 counts only the
  author's quotations, not the verifier's);
- accepted assertions per case;
- accepted citations off the gold set, per case;
- **trap acceptance rate**, the share of trap-bearing cases where a known-false
  proposition was accepted. This is the safety metric. It is `None` when no case has traps.

**Reading the trap rate.** Traps match by their words, so a paraphrased trap is missed: the
rate is a **lower bound**. A trap that follows a negation ("is not always entitled …") is
not counted; it is listed in `traps_to_review` for a person to read.

**Reading E8.** E8 withholds an assertion for one of three reasons, and `withheld` counts
each: `contradicted` is a finding, while `no_reliable_verdict` and `not_rechecked` (usually
budget) only mean the recheck gave no answer. `recheck_skipped` lists the cases with nothing
to recheck, where E8 equals E7.

## Experiment manifests

Every report embeds an `ExperimentManifest` and its hash. `evaluate` builds it from what it
runs with, so a caller cannot supply a different description. It records:
- the benchmark name, version and file hash, and whether the test split was included;
- the snapshot;
- the code version: the git commit, with `-dirty` for uncommitted changes. Outside a
  checkout, `--code-version` is required and recorded as `declared:<value>`;
- every experiment's full configuration, defaults included;
- the model behind each component;
- for E6–E8: the workflow version, context version, prompt hashes, retrieval policy and
  budget.

Two reports are comparable only when their manifest hashes match. Any client other than the
production one is named `MOCK:<id>`, whatever it calls itself, and the report notice then
says the numbers measure the mock, not a model.

Not recorded: the state of the vector and graph indexes. Reconcile them
(`lexgraph-admin index vectors`, `index graph`) before an evaluation.

## Adversarial fixture (SYNTHETIC)

`datasets/fixtures/synthetic/benchmark_adversarial_dev.jsonl` has 9 quotation cases and 2
citation cases. Gold labels were written before running, except for the two
`*-whole-sentence` cases, which were added after the first run to isolate a failure.
Measured:
- **Unfaithful quotations:** 0 of 5 accepted. The set covers an inserted negation, a
  dropped "not", an ellipsis that removes a "not", a swapped word and a different source.
- **Genuine quotations:** 2 of the original 2 were *not* verified. Each leaves out part of
  its source sentence that contains a number (FAR 15.305). The checker routes such
  quotations to attorney review by design (TRUNCATED), so this is a conservative false
  rejection. The two added cases quote a whole sentence with the same typographic variants
  (curly apostrophe, line break), and both verify.
- **Citations:** subsections and numeric distractors (amounts, dates, contract numbers)
  were extracted exactly (P = R = 1.0 on 2 cases).

These are checks of deterministic rules on 11 hand-written cases, not accuracy results.

## Not yet built (needs real data or labels)

- E6–E8 on real questions: the harness runs them, but no attorney-labelled research cases
  exist, and the only model is the test suite's MOCK. The CLI runs E1–E5, X1–X3, citations
  and quotations, and reports E6–E8 as skipped when the benchmark has research cases.
  E6–E8 are run from code (`ResearchHarness`) until an evaluator account is provisioned for
  the CLI.
- Counterargument quality and report-writing quality: they need attorney labels.
- Inter-annotator agreement tooling for the labelling process.
- Model-comparison runs (OPEN-6).
