# Data sources: adapter status (WP02)

Acquisition from government sources is **paused** by owner directive (OPEN-2). Nothing in
this repository has downloaded government data since that directive. The tooling exists and
is tested only against mocked HTTP responses and synthetic files.

| Source | Adapter | Status |
|---|---|---|
| Any HTTPS source listed in a manifest | `acquisition/fetcher.py` | built. Enforces a host allowlist, robots.txt, rate limits, bounded retries, a size cap and hash verification. Requires `--authorized`. |
| GAO decisions as JSONL (e.g. a Hugging Face dataset export) | `acquisition/sources/gao_jsonl.py` | built. Validates every record and reports invalid lines; never partially imports silently. |
| GovInfo API (CFR / FAR XML) | none | **not built**: needs an API key and a licence/terms review; decide with OPEN-2 |
| eCFR API (current FAR/DFARS text) | none | **not built**: same |
| CourtListener (COFC / Federal Circuit opinions) | none | **not built**: needs an API token and terms review |

A new source adapter converts upstream records into `SourceDocument` with full provenance
(source system, URL, acquisition time, licence, raw SHA-256). It then goes through the same
normalization, policy and quality gate as every other document. The licence of the
Hugging Face GAO dataset is undeclared (PLAN.md §7) and must be resolved before use.
