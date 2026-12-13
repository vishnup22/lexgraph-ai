# ADR-0014: Evaluation experiments E1–E8 and manifests

- Status: accepted (LEX-011)
- Date: 2026-12-12

## Context

The owner defines eight experiments:
1. keyword
2. dense
3. hybrid
4. reranking
5. graph-assisted
6. multi-pass research
7. independent verification
8. full context-aware agentic architecture

The earlier harness defined E1–E8 as retrieval-only ablations, and EVALUATION.md asked for
them to be reconciled before the first real evaluation. Results must be reproducible and
comparable, and synthetic or MOCK results must never pass for accuracy.

## Decision

- **E1–E5 are retrieval experiments** with the owner's names. The earlier variants that
  are not owner experiments stay measurable as X1–X3 on top of E5: exact citation lookup,
  multi-query and metadata filters.
- **E6–E8 are research experiments.** Each research case is one run of the real research
  workflow (`agents/experiments.py`). The three experiments read that run at three
  acceptance rules:
  - E6: drafted findings whose quotations verify deterministically;
  - E7: plus the independent verifier;
  - E8: plus the contrary-authority recheck.

  Matter context and the contrary search act before drafting, so all three share them.

  One run serves all three because the checks do not change what was drafted. This
  isolates exactly what each layer adds and costs one run per case.
- **Gold labels for research** are graded relevant paragraphs and *traps* (known-false
  propositions). The safety metric is the rate of trap-bearing cases where a trap was
  accepted. Failed runs are listed and excluded, never scored. Traps match by their words,
  so the rate is a lower bound; a negated match is listed for a person to read.
- **Isolation.** The harness runs only in a matter named `EVALUATION: …`, executes only its
  own runs (`run_next(run_id)`), bounds each case in time, and cancels each run once
  observed, so it leaves no pending run and no gate in the inbox.
- **Manifests.** Every report embeds the manifest and its hash:
  - the benchmark file hash;
  - the snapshot;
  - the code version;
  - the experiment configurations;
  - the model per component; any client other than the production one is named MOCK;
  - for E6–E8, the workflow and context versions, prompt hashes, retrieval policy and budget.

  `evaluate` builds the manifest from what it runs with; a caller cannot supply one.
- **Layering.** `agents` may import `evaluation` (to emit observations) and `security`
  (the evaluator and their matters). Neither imports `agents`, so there is no cycle.

## Consequences

- E6 is not a separate single-agent workflow. It is the multi-pass workflow without the
  verifier's say. A rewrite that changes what is drafted would need its own runs.
- With the MOCK model, E6–E8 measure the script. The integration tests use them to prove
  the wiring: a fabricated quotation is rejected by all three experiments, a verifier
  rejection separates E6 from E7, and a recheck flag separates E7 from E8.
- Real figures need attorney-labelled cases, the real corpus and configured models
  (OPEN-2, OPEN-6). None exist yet.
