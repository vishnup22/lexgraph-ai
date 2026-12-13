# ADR-0012: Document summaries as run outputs; deterministic comparison

- Status: accepted (LEX-009)
- Date: 2026-12-12

## Context

LEX-009 asks for hierarchical summaries of long decisions:
- an executive summary and key facts, issues, arguments, holdings and outcome;
- for every paragraph, a one-sentence summary and a short summary, next to the exact
  original paragraph.

Summaries are model output: they must stay separate from source text, be labelled and
attributable, cite the paragraphs they rest on, and admit when they are partial. LEX-009
also asks for a document comparison with no model involved.

## Decision

- **A workflow, not a new store.** `document_summary` v1 is a persisted workflow:
  paragraphs → document → report (attorney gate). The summaries live in the run's step
  outputs, which are already immutable once stored, versioned (a rewind supersedes them),
  audited with their context packages and model-call records, matter-scoped and
  tenant-isolated. No summary is written to the corpus, so original text cannot be
  altered or replaced.
- **What each summary carries.** Every paragraph summary carries the SHA-256 of the original
  paragraph. The report carries the label `AI-generated, unreviewed`, the prompt versions
  and the configured model. The reader endpoint (`GET /api/matters/{id}/summaries`) adds
  the attorney review state of the report gate.
- **Deterministic acceptance** (`agents/summary.py`):
  - A batch of 12 paragraphs per call. The model may only use the ids of its batch;
    unknown ids are rejected, and two summaries for one paragraph reject both.
  - Any quotation in a summary must appear verbatim (after whitespace and typographic
    normalization) in the original paragraph it summarizes. Quotation marks (double,
    curly, low-9, guillemets, full-width and single quotes; apostrophes excepted) are
    paired strictly in order with no minimum length, inner quotations included; text
    whose marks do not pair up is rejected as unverifiable (`common/quoting.py`).
  - The document summary is given the paragraph summaries, labelled as AI-generated, and
    the original text of the short paragraphs (often the operative order). Its items must
    cite at least one of those paragraphs, every citation must be in scope, and any
    quotation must be in a cited original. Otherwise the item is discarded and counted.
  - Titles enter prompts JSON-quoted, as data.
- **Partial results are explicit.** Headings and short paragraphs (under 200 characters)
  are read in full. Each other paragraph that is not summarized is listed with its reason:
  - beyond 600 paragraphs;
  - beyond the remaining call budget. Every call may use its corrective retries, so each
    batch is counted at its maximum number of calls and the document summary keeps its own,
    so retried batches cannot use up the document summary's calls;
  - a failed batch;
  - no valid summary returned.

  The report is marked partial and lists every reason. Failures stay within their batch;
  revocation and cancellation still stop the run.
- **Reuse of the synthesizer route.** The two prompts (`paragraph_summarizer`,
  `document_summarizer`) use the existing `synthesizer` model role, so deployments need
  no new route.
- **Comparison** (`documents/compare.py`, `GET /api/compare`) involves no model:
  - Paragraphs are aligned by text hash (`difflib` over the hash sequences).
  - Identical text found out of order is matched first and reported as moved.
  - Inside a differing region, the remaining paragraphs are paired in order by word
    similarity (≥ 0.5; whitespace is not scored, at most 2,000 words per paragraph are
    scored, ties go to the earliest), and a paired paragraph gets a lossless word diff.
  - The comparison runs in a worker thread, off the event loop.
  - Over 3,000 paragraphs per version is refused, never truncated. A region too large to
    pair is reported as removed plus added. A paragraph over 20,000 characters is marked
    `diff_omitted`.

## Consequences

- The summaries a matter sees are the ones its own runs produced and its attorneys
  reviewed. There is no tenant-wide summary cache; summarizing the same public decision in
  two matters costs two runs.
- Summary quality (faithfulness, coverage of qualifications) is NOT YET MEASURED: it needs
  real models and reviewers (LEX-011).
- A summary that misdescribes its paragraph without quoting it, or describes a different
  paragraph of the same batch, cannot be caught deterministically. The label, the source
  hash, the link to the original and the attorney gate are the safeguards.
- The per-paragraph reader view with summaries beside the original text is LEX-010.
