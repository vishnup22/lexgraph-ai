# Synthetic fixtures

Everything in this directory is **SYNTHETIC**. These are fictional documents written for
tests. They are not GAO decisions, and the B-numbers, parties, dates and citations are
invented. Never use them as legal authority, and never mix them into benchmark data.

`decision_alpha.txt` reproduces formatting features observed in public GAO decision text
during WP00 inspection: U+2010 hyphens in B-numbers, curly quotation marks, a digest,
`[n]` footnote references with trailing footnote blocks, record citations (`AR, Tab`,
`COS at`), `Id.` short forms, and `CPD ¶` citations. Fictional B-numbers use the
`B-9000xx` range.

`decision_beta.txt` is a second fictional decision (B-900010, organizational conflict of
interest), which `decision_alpha.txt` cites.

`gao_records.jsonl` exercises the GAO JSONL importer: one valid record plus invalid lines.

`benchmark_dev.jsonl` is a **synthetic harness benchmark** for WP14 tests. It contains
citation and quotation cases hand-labelled by the developer, not by a legal expert. It
proves only that the evaluation pipeline computes metrics correctly. Its numbers are
**not accuracy results** and must never be reported as such.
