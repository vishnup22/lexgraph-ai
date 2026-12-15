# REMEDIATION.md — audit findings and their remediation status

This file tracks findings from the independent audit and what has been done about each. The
audit report itself is not stored in this repository; finding ids and summaries below are as
the project owner supplied them on 2026-12-09. Findings F8–F13 are outside LEX-001 and
LEX-002 and have not been assessed here. F5 is assigned to LEX-002, but its text was not
supplied, so LEX-002 addresses the retrieval findings recorded below instead of
reconstructing F5.

Status values: **Open** (not started) · **Implemented — pending review** (code and tests
exist on a branch, not yet independently reviewed or merged) · **Closed** (reviewed and
merged). LEX-001 was merged to `develop` on 2026-12-09 (PR #1, CI green). All phases through
LEX-012 are merged (the last through PR #13 on 2026-12-14, CI green); every finding fixed
before a merge is Closed. The limitation tables below stay open: they are not defects that a
phase fixed, but known gaps with a target. Final CI on `develop`: 718 tests on Python 3.12
and 3.14 with live datastores (coverage 98.43% / 98.27%), web and secret-scan jobs green.
Targets named OPEN-2 (corpus), OPEN-6 (model providers), OPEN-7 (hosting) and WP14
(attorney-labelled benchmark) remain blocked on owner decisions. The full-system audit of 2026-12-14 is reported
separately in `FULL_SYSTEM_AUDIT.md`.

## LEX-001 — accuracy and security remediation

Branch `bugfix/lex-001-accuracy-security-remediation` (from `develop` at `1b294ac`). Not
committed: the owner provisionally approved the first pass on 2026-12-09 subject to a
second-pass review ("2nd" below), then provisionally approved the second pass subject to a
final independent review. That review found two P1 defects, fixed below ("final").

| Id | Finding | Confirmed in code before the fix | Remediation (current behavior) | Regression / adversarial tests | Status |
|---|---|---|---|---|---|
| F1 | Meaning-changing quotation alterations; insufficient quotation integrity checks | Yes. `"The protest is [sustained]."` against "The protest is denied." verified as EDITED: any bracket could replace up to 120 characters of different source text, and an ellipsis could silently omit "not". 2nd: an ellipsis omitting "$2.5 million", "small" or a date still verified, and an exact fragment could drop its sentence's "unless" or "except" clause. | `verification/quotes.py`. **ALTERED** (located, *not* verified, attorney review): a bracket that substitutes or inserts different words; **any** interior omission, whatever it removes (the omitted text is reported) — no word list is treated as proof that meaning survives. **TRUNCATED** (not verified, review): the quotation matches but the rest of its source sentence contains a possible qualification (negation, condition, exception, limit, number, amount, percentage, date); sentence context is read from the whole paragraph, so citing a narrow character span cannot hide it. Still verified: exact and typographically normalized text, `[sic]`, brackets that change only letter case, leading/trailing ellipses that leave nothing flagged out. `agents/verify.py`: ALTERED or TRUNCATED support makes the assertion UNVERIFIED. | `test_verification.py::TestQuotations` (bracket, omission, amount, date, condition, exception and narrow-span cases; legitimate practices); `test_agents_verify.py::test_altered_support_needs_attorney_review`, `::test_support_leaving_out_a_condition_needs_review` | Closed (PR #1) |
| F2 | Unresolved or fabricated citations producing supported assertions | Yes. By design, "citation problems never raise a status": an assertion citing a non-existent B-number was SUPPORTED if its quotation verified. | SUPPORTED / PARTIALLY_SUPPORTED is lowered to UNVERIFIED when any cited authority is not confirmed (not in corpus, outside the corpus, unresolved "Id.", name mismatch or ambiguity, date mismatch). Applies to research and third-party brief assertions. Negative verdicts are unchanged. | `test_agents_verify.py::test_unconfirmed_citations_block_a_positive_status` (4 citation kinds × both paths), `::test_confirmed_citation_and_negative_verdicts_are_unchanged` | Closed (PR #1) |
| F3 | Mixed genuine and fabricated quotations passing verification | Yes. An assertion passed to the verifier if *any* cited quotation verified; the verifier's verdict counted if *any* of its quotations verified; a counterargument was "supported" if *any* quotation verified. 2nd: the first pass reported such an assertion as UNSUPPORTED, a semantic verdict. | Every cited quotation must verify. 2nd: a fabricated, misquoted, unverifiable or out-of-scope quotation gives the new status **INTEGRITY_FAILURE**: the cited support is unreliable, and no verdict on the proposition is reached (it may still be true); the verifier is not called. UNSUPPORTED remains a verdict (or "no quotation offered"). A positive verifier verdict needs at least one quotation and all of them to verify. Counterarguments need all quotations to verify. | `test_agents_verify.py::test_mixed_genuine_and_fabricated_support_is_an_integrity_failure`, verifier mixed/empty cases; `integration/test_agents.py` (fabricated assertion, half-fabricated counterargument) | Closed (PR #1) |
| F3/2nd | Short exact quotations establishing support | Yes. A three-word exact fragment ("protest is sustained") quoted by author and verifier made an assertion SUPPORTED. | A positive status needs at least one verified quotation that is a whole source sentence or at least `MIN_SUPPORT_WORDS` (8) words; otherwise UNVERIFIED. Short fragments still verify as quotations, and a short whole sentence ("The protest is sustained.") still supports. Negative verdicts are unchanged. | `test_agents_verify.py::test_short_fragments_cannot_establish_support_alone` | Closed (PR #1) |
| F4 | Incorrect case names passing citation verification | Yes. GAO citations were checked by docket number and date only; `"Wrong Name Inc., B-900010"` was VERIFIED. 2nd: the first-pass suffix match verified a longer, different name ("Alpha Placeholder Analytics Corp." for "Placeholder Analytics Corp."). | `verification/citations.py`. VERIFIED only when the stated name is the record title, or one party of a multi-party title, word for word (case, punctuation, "Matter of", trailing parenthetical and standard abbreviations such as Corp./Inc./L.L.C./Recon. ignored) **and** starts where the title starts: after a comma, a sentence or clause boundary, or a signal/preposition ("See", "in", "on", …; not "and", "of" or "v."). **NAME_AMBIGUOUS** (review): a capitalized word directly precedes the name, a non-standard abbreviation ("Anlytcs."), or only the entity designator differs. **NAME_MISMATCH**: a different name. | `test_verification.py::TestCitationChecks` (identity, whole-name and multi-party cases, short-form inheritance, date-only mismatch) | Closed (PR #1) |
| F6 | Uploaded documents defaulting to PUBLIC | Yes. `BriefInput.classification` defaulted to PUBLIC, and the web form preselected "Public". The policy check ran only in the worker, after the upload text had been persisted in `workflow_runs`. | Classification is required (no default). The workflow engine runs an admission check (`WorkflowDefinition.admit`) before persisting a run, so a refused upload is never stored. The web form has no preselected value and requires a choice. Invalid workflow payloads return 422 instead of 500. | `integration/test_agents.py::test_brief_workflow_and_policy`; `test_api_live.py::test_upload_classification_budget_ceiling_and_denial_audit`; Playwright `a brief upload cannot start until its classification is declared` | Closed (PR #1) |
| F7 | Corpus authorization, classification enforcement, potential cross-tenant disclosure | Yes. Nothing stopped a non-public document from being stored in, or served from, the shared corpus. Workflow steps ran without re-checking the creator's access. 2nd: `/api/graph/neighbors` returned nodes, labels and edges of legacy non-public documents; access revoked during a step was noticed only at the next step. | The shared corpus is PUBLIC-only on every write and read: `store_accepted`, `load_versions`, `latest_version_ids`, `versions_for_docket`, all retrieval queries and the decision lookup, including rows written before this change. 2nd, graph: the neighbor view (`retrieval.expansion.shared_neighbors`) checks every corpus reference of every node and edge at read time — Decision nodes by document, Paragraph nodes by version, edges by evidence — and returns only what is disclosable now; a queried node of a non-public document returns nothing; malformed references fail closed; shared authority nodes are shown under their canonical key. No graph rebuild is needed. 2nd, revocation: the creator is re-checked before every step, inside steps before every retrieval, evidence load and model call (`StepContext.checkpoint`), and before a step's output is stored; a revoked run fails without retry and the refusal is audited. | `integration/test_persistence.py::test_shared_corpus_is_public_only`; `integration/test_graph_store.py::test_neighbor_view_withholds_non_public_documents`; `integration/test_agents.py::test_revoked_creator_stops_before_retrieval_and_inference`; `integration/test_workflows.py::test_revocation_during_a_step_stops_the_run` (at a checkpoint and before output storage); `test_agents_verify.py::test_revocation_is_checked_before_model_inference`; `integration/test_security.py::test_denials_are_recorded_and_run_rights_rechecked` | Closed (PR #1) |
| F14 | Missing upper bounds on model execution budgets | Yes. `BudgetLimits.max_input_tokens` and `max_output_tokens` had no upper bound. 2nd: any request up to the hard ceiling was accepted; the deployment could not set a lower limit. | Hard ceilings `MAX_RUN_CALLS` (1,000), `MAX_RUN_INPUT_TOKENS` (2,000,000), `MAX_RUN_OUTPUT_TOKENS` (400,000) remain. 2nd: a deployment ceiling (`LEXGRAPH_MAX_RUN_CALLS`, `…_INPUT_TOKENS`, `…_OUTPUT_TOKENS`; default = the default budget; cannot exceed the hard ceilings) is enforced by the engine: a request above it is refused (422, audited), never clamped; a request that names no budget gets the default capped at the ceiling. | `test_gateway.py::test_run_budget_requests_have_ceilings`; `integration/test_workflows.py::test_deployment_budget_ceiling`; `test_api_live.py` (over-deployment request, settings bounds) | Closed (PR #1) |
| Final review | Independent review of the full branch diff | P1: `"Acme Corp., B-900010, B-999999"` verified when only B-900010 existed (records of all dockets were pooled). P1: a verifier verdict of CONTRADICTED with no quotation, or a fabricated one, made the assertion CONTRADICTED on the model's say-so. P2: interpretive graph nodes were not attributable yet were shown; Decision node labels could carry a citing document's text; party attribution and rejection ("argues", "we disagree") were not flagged. | Every docket in a citation must exist (else NOT_IN_CORPUS, listing the missing docket), and the stated name and date must fit each docket's own records. CONTRADICTED, like SUPPORTED, needs at least one quotation and all quotations verified, else UNVERIFIED; any quotation offered for "not supported" must verify. Interpretive nodes fail closed in the neighbor view; Decision nodes are shown by key. Attribution and rejection words are flagged (TRUNCATED). | `test_agents_verify.py::test_a_negative_verdict_needs_verified_evidence`; `test_verification.py` (multi-docket, "argues", "disagree" cases); `integration/test_graph_store.py` | Closed (PR #1) |
| F15 | Missing security audit visibility | Yes. Failed logins and bootstrap actions were logged with no tenant, so the tenant-filtered admin audit view never showed them. Authorization and policy refusals were not audited at all. | Actor-less events carry the tenant (`tenant_audit`). Every API request refused for authorization or classification/budget policy is written as `security.denied` (actor, method and path, reason) in its own transaction. Worker refusals are audited the same way. | `integration/test_security.py::test_actorless_events_are_visible_to_their_tenant`, `::test_denials_are_recorded_and_run_rights_rechecked`; API test above | Closed (PR #1) |

## Behavior changes users will see

- **New statuses.** Assertions: `integrity_failure` (cited support failed checks; not a
  verdict). Quotations: `altered`, `truncated`. Citations: `name_mismatch`,
  `name_ambiguous`. API clients that enumerate statuses must accept the new values.
- Assertions citing an authority the corpus cannot confirm, including FAR, DFARS, CFR,
  U.S.C. and court reporter citations (no corpus for those yet), are UNVERIFIED rather than
  SUPPORTED, with the reason listed.
- Every quotation with an interior ellipsis, and every partial-sentence quotation whose
  sentence goes on with a flagged qualification, needs attorney review. This is deliberate
  and will route many legitimate quotations to review.
- A positive result needs a quotation of at least a whole sentence or eight words.
- Brief uploads must declare a classification; API clients that omitted it get 422.
- Workflow budgets above the deployment ceiling are refused; by default that ceiling equals
  the default budget (60 calls, 1.5M input, 200k output tokens).

## Remaining limitations and their target phases (non-blocking)

Target phases refer to the LEX roadmap in `PHASES.md` (owner-defined 2026-12-12).

| Limitation | Target phase |
|---|---|
| Graph neighbor filtering happens after the store's page limit, so inaccessible legacy data can consume the candidate budget (API view and co-citation expansion). | LEX-002 — implemented, pending review (see below) |
| Coverage notes and search traces count snapshot versions and dense hits that are not PUBLIC; non-public paragraphs can seed co-citation expansion (their text is never returned); `sync_graph`/`sync_vectors` report skipped non-public versions as missing. | LEX-002 — implemented, pending review |
| Legacy non-public graph and vector entries are withheld at read time but not purged. | LEX-002 — implemented, pending review (graph: only documents with no PUBLIC version) |
| Interpretive graph nodes (issues, holdings, arguments, facts) have no per-node document attribution, so they are withheld entirely; the deterministic graph writer overwrites a cited Decision node's title with the citing text. | LEX-003 — resolved (see LEX-003 below) |
| Qualification flagging (TRUNCATED) uses a fixed English list and a simple sentence splitter; a qualification in another sentence is not considered; a missed flag proves nothing. | LEX-011 (WP14 benchmark; blocked on attorney labels) |
| `MIN_SUPPORT_WORDS` (8) is a fixed threshold that limits but cannot measure evidential sufficiency. | LEX-011 (WP14) |
| Case-name heuristics: a longer name beginning with a lead word ("The …") is read as the shorter name; prose such as "GAO sustained Acme Corp., B-…" is NAME_AMBIGUOUS (false positive). | LEX-011 (WP14) |
| Revocation cannot recall a model request already sent to an external provider. **Resolved in LEX-006:** an in-flight call is cancelled (its connection closed) within one 2 s poll of revocation or cancellation; a provider may still bill for a request it had begun. | LEX-006 (done) |
| Every denied request writes one audit row; no audit-volume limits. | Closed in LEX-012 (itemized up to a limit, then counted) |
| No audit page in the web UI (`GET /api/admin/audit` only). | Closed in LEX-012 |
| Accuracy of these rules on real legal text is unmeasured; synthetic dev gold label q-3 was changed to match the second-pass omission rule. | LEX-011 (WP14; blocked on OPEN-2 data access) |

## Behavior changes from the final review

- A citation listing several dockets is NOT_IN_CORPUS if any of them is missing.
- A CONTRADICTED verdict now requires verified quotations; without them the assertion is
  UNVERIFIED, never presented as false.

## LEX-002 — retrieval intelligence (merged to `develop`, PR #2)

| Item | Problem | Change | Tests |
|---|---|---|---|
| Restrictions before top-k | Dense search ranked every vector in the index, then dropped stale or other-snapshot hits afterwards, so they could fill its top-k. Dense and graph hits skipped the metadata filter. | Each search first computes the snapshot's PUBLIC versions that the filter admits. Lexical and citation search already filter in SQL; dense search now passes those versions to the vector index as a filter, so the index applies it before its own top-k. Every hit from every method is re-checked against the snapshot, PUBLIC and the filter on load (dropped and counted). | `integration/test_retrieval.py::test_filters_apply_to_every_method_before_top_k`, `test_dense_pipeline_reconciliation_and_stale_hits` |
| Graph pagination | Neighbor reads took the first N edges, then filtered, so withheld or ineligible neighbors could use the whole page. | `GraphStore.neighbors` gains `offset` (stable order: key, then edge id). `admitted_neighbors` pages and filters until it has N usable neighbors, for at most 10 pages, and reports when it stopped there. It is used by the API neighbor view and by co-citation expansion, which now admits only eligible paragraphs. | `test_retrieval.py::TestGraphPaging`; `integration/test_graph_store.py::test_withheld_neighbors_do_not_use_up_the_page`; `integration/test_retrieval.py::test_graph_expansion_respects_filters` |
| Traceability | Passages had no source offsets. | `Passage` carries ordinal, start/end offsets in the version's original text, the text hash, tribunal, jurisdiction and document type; the search API returns offsets and hash. | `test_passages_trace_to_the_immutable_source_with_context`; `services/api/tests/test_api_live.py` |
| Coverage recording | See LEX-001 limitations above. | `RetrievalTrace.coverage`: PUBLIC versions in the snapshot, versions the filter admits, candidates, filtered hits, merged duplicates, hops, and whether a graph scan hit its page limit. Research and brief coverage notes count PUBLIC, filter-admitted versions only. | as above; `integration/test_agents.py` |
| Index reconciliation | Non-public versions were reported missing forever; legacy entries stayed. | `reconcile` ignores non-PUBLIC snapshot versions and reports indexed non-PUBLIC versions as `withheld`. Sync purges them: vectors per version; graph structure only for documents with no PUBLIC version. | `test_non_public_versions_are_not_counted_indexed_or_kept`, `test_legacy_non_public_graph_is_purged` |
| New capabilities | — | Jurisdiction filter. Per-method fusion weights. Per-method relevance scores on each passage. Cited-authority hop (paragraphs of the GAO decisions the best passages cite, matching the query). Surrounding paragraphs as labelled context. Deterministic deduplication of identical text within one document. All are off or neutral by default. | `test_retrieval.py`; `test_cited_authority_hop` |

### LEX-002 focused review (2026-12-12)

Read-only review of the whole uncommitted diff (retrieval, graph paging, indexing, agents,
API, web types), then fixes with regression tests:

| Finding | Severity | Fix | Test |
|---|---|---|---|
| Brief coverage summed returned passages over assertions (two assertions finding the same passages doubled the count) while counting documents distinctly, which overstated what was returned and examined. | P2 (overstated coverage) | Returned passages, documents and examined passages are distinct over the whole brief. | `integration/test_agents.py::test_brief_workflow_and_policy` (brief repeating its ground) |
| Brief coverage merge dropped a later search's `graph_scan_limited`, filtered-hit, merged-duplicate and hop counts. | P2 | `_merge` keeps every signal. | `test_agents_coverage.py::test_brief_merge_keeps_every_coverage_signal` |
| A graph scan stopped at its page limit was recorded in the trace but not told to the reader. | P2 (undisclosed coverage limit) | The coverage note says related passages may not have been considered. | `test_agents_coverage.py::test_note_discloses_a_limited_graph_scan` |
| `lexgraph-admin index` printed only indexed versions; irreversible purges of non-PUBLIC index entries were not reported to the operator. | P3 | Output lists `purged` too. | existing CLI test (the success path needs a configured graph or dense backend and is not covered) |
| Limitation table said the paragraph-kind filter ran after dense search; the code filters kinds inside the index (tested). The forced re-embedding after upgrade, and that dense finds nothing until it runs, were undocumented. | Doc | Table corrected; upgrade note added. | — |
| Web `SearchResult` type lacked `returned_passages` and `returned_documents`. | Nit | Added. | `pnpm typecheck` |

Pre-commit pytest hook failures (diagnosed 2026-12-12). The hook failed twice while another
test run was active, and passed when run alone (`pre-commit run pytest --all-files`: 456
passed, 98.16%). Cause, reproduced: PostgreSQL databases and Qdrant collections are unique
per test, but Neo4j is one shared database and every graph test's teardown deletes all
`synthetic:` and `test-` nodes. Three concurrent runs of the graph tests: two passed, one
failed (`test_reindex_preserves_interpretive_edges`: its interpretive node was deleted by
another run's teardown; Neo4j also reported deadlock retries). CI is unaffected (each job
has its own service containers). Rule: never run two suites against the same local Neo4j.

Checked without findings: SQL parameter order and PUBLIC/snapshot scoping of `scope`,
`eligible_paragraphs`, `cited_authority` and `surrounding`; vector purge ordering (index write
before record); pagination ordering by key then edge id (every edge has `edge_id`);
fusion-weight bounds; reranking against the user's question only. Not changed (noted): a
fusion weight of 0 still lets that method's hits appear at the tail; a 10th full page is
reported as limited even if nothing followed (conservative).

### LEX-002 limitations and target phases

| Limitation | Target phase |
|---|---|
| Dense pre-filtering sends the eligible version ids with every query; beyond roughly 10⁴ versions this should become indexed payload fields (snapshot membership, metadata). (Paragraph kinds are already an indexed payload field, filtered inside the index.) | Open: scale-out, needs the OPEN-2 real corpus |
| The vector index records the payload schema with the embedding model, so the first `index vectors` after upgrading reports every version as model-mismatched and re-embeds the corpus. Until that sync, points without the `kind` payload match no dense query: dense returns nothing and the trace does not mark it degraded. More generally, retrieval does not check that the snapshot is fully indexed before searching (pre-existing). | Run `lexgraph-admin index vectors` after upgrading (no deployment exists yet); index-completeness check: scale-out |
| Graph scans stop after 10 pages per node (reported as `graph_scan_limited`). | LEX-003 |
| A non-PUBLIC legacy version of a document that also has a PUBLIC version stays `withheld` in the graph index (withheld at read time, not purged). | LEX-003 |
| The cited-authority hop follows GAO docket citations only, one hop, and reuses the same queries. | LEX-006 (agentic research loop decides further hops) |
| No learned sparse retrieval: PostgreSQL full-text search is the sparse lexical method. A learned sparse model (e.g. SPLADE) would need an unapproved model download and is not justified without evaluation data. | LEX-011 (WP14) |
| Fusion weights, context window and the hop are configurable but default off. Their accuracy effect is unmeasured, because there is no authorized corpus or attorney-labelled relevance set. | LEX-011 (WP14; OPEN-2) |

## LEX-003 — semantic legal ontology

| Item | Change | Tests |
|---|---|---|
| Schema | New node types `Claim`, `Proposition`, `Outcome`, `Remedy`; relations `RAISES_CLAIM` (party), `RESOLVES`, `STATES_PROPOSITION`, `HAS_OUTCOME`, `ORDERS_REMEDY`. Only party relations may name a party, and they must. | `test_ontology_interpretation.py` |
| Interpretive store (ADR-0007) | PostgreSQL, tenant-scoped, attributed to the evidencing version; visible only in its snapshot and when PUBLIC; content immutable (trigger); attorney review bound to the content hash and audited. Resolves the LEX-001 attribution limitation for new interpretations. | `integration/test_ontology_store.py`; `services/api/tests/test_api_live.py::test_ontology_items_and_attorney_review` |
| Entity resolution | Deterministic keys from type and normalized label (version-pinned except `LegalIssue`); no fuzzy matching. `INTERPRETS` targets resolve to exactly one regulation or statute citation key. | unit tests above |
| Extraction workflow | `ontology_extraction`: batches of 15 paragraphs (≤ 120, else PARTIAL), every quotation verified verbatim, schema-validated, stored unreviewed; rejections reported with reasons; idempotent. | `integration/test_agents.py::test_ontology_extraction_stores_only_verified_provisional_relations` (MOCK model) |
| Retrieval | Optional `ontology` hop: evidence of the tenant's *approved* items on a shared legal issue; snapshot, PUBLIC and filters apply; off by default. | `integration/test_ontology_store.py::test_ontology_hop_follows_approved_shared_issues_only` |
| Graph title regression | A citing document no longer overwrites a cited Decision node's title (cited nodes are created, never updated, by a citing document). | `integration/test_graph_store.py::test_a_citing_document_never_overwrites_the_cited_decision_title` |

### LEX-003 independent review (fixed before merge)

| Finding | Fix | Regression test |
|---|---|---|
| Paragraphs dropped from a batch for size counted as examined; a partial run was reported complete. | Only paragraphs shown to the model count; the run says PARTIAL. | `test_ontology_extraction_reports_paragraphs_it_could_not_show` |
| Item identity included evidence: the same holding quoted twice was stored twice. | Identity is (source, relation, target, party); quotations are merged within a run. | `test_one_interpretation_is_stored_once_whatever_its_evidence` |
| Identity excluded the party: one party's argument silently replaced another's. | Party is part of the identity. | same test; extraction test (two parties) |
| After a committed review, the re-read could raise (StopIteration → HTTP 500) past 500 items. | Re-read the single item by id. | covered by review tests |
| The immutability trigger missed provenance columns and the paragraph index. | Trigger compares the whole row minus review columns. | `test_item_content_is_immutable` |
| Item listing truncated at its limit without saying so. | `offset` paging and a `truncated` flag (API and repository). | `test_listing_pages_and_reports_truncation` |

### LEX-003 limitations

| Limitation | Target phase |
|---|---|
| Extraction quality on real decisions is NOT YET MEASURED (MOCK model only). | LEX-011 (needs OPEN-2, OPEN-6) |
| Equivalent issues worded differently stay separate; no human merge tool yet. Approved interpretations are not carried forward to a new version of a decision. | LEX-008 (review tooling) |
| Interpretive nodes written to Neo4j before LEX-003 remain withheld; interpretations are not projected to the graph (SQL traversal only). | Revisit with LEX-011 evaluation |
| Regulation effective dates are not modelled (no regulation corpus). | BLOCKED (OPEN-2) |
| The repository mixes LF and CRLF line endings (46 files CRLF from earlier sessions); no `.gitattributes`. | Closed in LEX-012 |

## LEX-004 — context engineering and management

| Item | Change | Tests |
|---|---|---|
| Matter context (ADR-0008) | `context/` layer and migration 0006. Items (fact, issue, authority, instruction, correction) per tenant and matter; immutable content; attorney approval bound to the content hash; proposed, approved, rejected, superseded and stale states; one version per change; history events reproduce any version. | `integration/test_context_store.py` |
| Dependencies and invalidation | Rejecting or superseding an item marks its dependants stale (transitively) and invalidates the gates of runs that were shown them, in one transaction. | `test_superseding_cascades_to_dependants`; `integration/test_agents.py::test_research_uses_approved_matter_context_and_conversation_history` |
| Assembly | Deterministic per-role policy and token shares; whole items only (qualifications kept); relevance by word overlap; unused shares redistributed; every omission reported with a reason; conflicting, corrected and out-of-snapshot items withheld. | `test_context_assembler.py` |
| Conversations | Immutable ordered messages per matter conversation, linked to runs; a message can start a follow-up research run whose planner sees the earlier questions. | `integration/test_context_store.py`, `services/api/tests/test_api_live.py::test_matter_context_and_conversations` |
| Isolation | Every read and write checks tenant and matter membership; workflow reads are tenant- and matter-scoped and refuse foreign conversations; a revoked member is refused on the next request. | `test_context_is_isolated_by_tenant_matter_and_membership` |

### LEX-004 independent review (fixed before merge)

| Finding | Fix | Regression test |
|---|---|---|
| An item withdrawn mid-run, before the run's gate existed, left that later gate approvable; the read and the record of use were separate transactions. | Same-transaction record of every approved item read; runs flagged `approvals_invalidated` create their gates invalidated. | `test_context_changed_mid_run_means_the_gate_is_born_invalidated` |
| A message with `research` started a run before its reply link was validated. | Message validated first (`check_message`). | `test_matter_context_and_conversations` |
| A duplicate dependency caused a database error (HTTP 500). | Validator rejects duplicates (422). | `test_new_item_rejects_duplicate_and_self_defeating_references` |
| Two approved corrections that disagree were both shown as overriding. | Corrections are subject to the disagreement rule. | `test_disagreeing_corrections_are_withheld` |
| A follow-up's history could include questions asked after the run started (on retry or rewind). | History bounded by the run's start time. | `test_research_uses_approved_matter_context_and_conversation_history` |
| Listing context required an active snapshot. | Evidence is checked only when a snapshot exists; the response names it. | `test_evidence_is_not_checked_without_a_snapshot` |
| Approving a correction left approvals of runs shown the corrected fact intact. | Approval invalidates runs shown the items it contradicts. | agents context test |
| An item depending on what it supersedes made itself stale on approval. | Rejected by validation. | validation test above |
| Plan packages of two identical runs collided; the second run's audit record was dropped (pre-existing for all packages). | Packages keyed per run step; plan package records prompt and rendered hashes. | `test_plan_packages_are_kept_per_run_and_bad_conversations_fail_as_input` |
| A conversation from another matter failed the run as a security denial. | Reported as invalid input to the run. | same test |
| A later decision overwrote the earlier decision's note. | Notes kept per history event. | `test_lifecycle_versions_and_hash_binding` |

### LEX-004 limitations

| Limitation | Target phase |
|---|---|
| Token counts are estimates (four characters per token), not tokenizer counts. | LEX-005 (gateway tokenizers per provider) |
| Only the research planner consumes matter context; verifier, opposing-counsel and summarizer policies are defined and tested but not wired. | LEX-006, LEX-007, LEX-009 |
| A run whose approvals were invalidated by a context change cannot be approved, even after a rewind; the attorney starts a new run. Its status stays awaiting approval with an invalidated gate. | LEX-008 |
| Relevance is lexical; semantic relevance is NOT YET MEASURED against it. | LEX-011 |
| No UI yet for context, conversations or previews (API only). | LEX-010 |

## LEX-005 — MCP gateway and architectural flexibility

| Item | Change | Tests |
|---|---|---|
| MCP endpoint (ADR-0009) | `POST /mcp`, JSON-RPC 2.0: initialize, ping, tools/list, tools/call; notifications 202; batches, parse errors, invalid requests, unknown methods and tools get JSON-RPC errors. | `test_mcp_json_rpc_conformance` |
| Scoped tokens | Per user, matter and tool list; expiring (≤ 90 days); hashed at rest; shown once; re-checked on every request (revocation, expiry, active user, matter membership); at most 10 active; refusals and calls audited. | `integration/test_tokens.py`, `test_mcp_tokens_authentication_and_revocation` |
| Tools | Read-only, deterministic: search, get_evidence, verify_quotation, verify_citations, matter_context; PUBLIC and snapshot scoped; dispatched through `ToolRegistry` with the token's tools as the allowlist; output is data. | `test_mcp_tools_return_snapshot_data` |
| Retrieval policy | Validated JSON policy file (`LEXGRAPH_RETRIEVAL_CONFIG`); methods without a backend refused at startup. | `test_retrieval_policy_file_overrides_and_is_validated`, `test_example_retrieval_policy_is_valid` |

### LEX-005 independent review (fixed before merge)

| Finding | Fix | Regression test |
|---|---|---|
| The MCP rate limit was keyed by the presented token, so each guessed token got a fresh bucket (and an audit row). | Keyed by client address, checked before lookup. | `test_mcp_guessing_is_rate_limited_by_client` |
| A tool failing other than by bad input escaped the JSON-RPC envelope and was not audited. | Every outcome audited; generic `-32603`; details only in server logs. | `test_mcp_unexpected_tool_failure_is_audited_and_wrapped` |
| A token refused because its user left the matter was not audited. | Refusal audited with tenant and user. | `test_tokens_are_scoped_and_rechecked_on_every_use` |
| The body size limit applied only after buffering the whole body. | Content-Length checked, stream read with a cap. | `test_mcp_tokens_authentication_and_revocation` |
| Search failures exposed backend error text (internal hosts) to external clients. | Method names only, reason `unavailable`. | `test_mcp_tools.py` (MOCK backend) |
| The policy file refused `cited_authority` without a graph (it needs only PostgreSQL); backend checks duplicated the pipeline's. | Duplicate check removed; the pipeline validates. | `test_retrieval_policy_file_overrides_and_is_validated` |
| An `ontology_hop` policy made tenant-less searches report the method as requested while it never ran. | Recorded as "not run: no tenant scope". | `integration/test_ontology_store.py` |
| Concurrent creations could exceed the active-token limit (nit). | User row locked while counting. | concurrency assertion in `test_tokens.py` |
| A demoted user's tokens kept working (nit). | Every use requires the creation permission. | demotion assertion in `test_tokens.py` |
| Administrators could revoke but not list others' tokens (nit). | `tenant_wide` listing for administrators. | `test_revocation_listing_and_the_active_token_limit` |

### LEX-005 limitations

| Limitation | Target phase |
|---|---|
| Real chat, embedding and reranking providers are not connected (OPEN-6); switching is exercised with MOCK backends and configuration only. | BLOCKED (OPEN-6) |
| The MCP rate limiter is per process. | Open: needs the hosting decision (OPEN-7); `DEPLOYMENT.md` |
| No token management UI. | LEX-010 |
| No streaming transport, resources or prompts over MCP. | Not planned |

## LEX-006 — agentic workflow orchestration

`research` v2 (ADR-0010) is a fixed list of persisted steps: plan → research → contrary →
follow_up_1 → follow_up_2 → retrieve → synthesize → verify → challenge → quality → report
(attorney gate). v1 runs still resume with v1's steps.

- Models propose issues and queries. Deterministic code caps them (5 issues, 4 queries per
  search, 2 contrary queries per issue, 3 follow-up queries per pass, 40 evidence
  paragraphs) and never searches a query twice. Whatever it drops is reported.
- Per-issue retrieval runs in parallel, at most 3 branches at a time. A failing branch is
  recorded as degraded and does not stop the others; revocation, cancellation and budget
  exhaustion stop the run.
- Contrary authority has its own prompt and role. Its passages are reported separately, as
  possible (not verified) adverse authority.
- Sufficiency is deterministic: at least 3 passages from at least 2 documents. It drives at
  most two follow-up passes, and is shown per issue together with the rule.
- A deterministic quality review flags gaps for the attorney.
- Cancellation now reaches in-flight model calls (`StepContext.guarded`). A cancelled or
  revoked step stores nothing.
- The web report shows issues, coverage, quality flags, contrary candidates, issues not
  researched, and evidence beyond the review limit.

### LEX-006 independent review (fixed before merge)

| Finding | Fix | Regression test |
|---|---|---|
| The coverage note reported the first search's returned passages and documents, not totals across every search. | Distinct totals over issue and contrary passages. | `test_contrary_candidates_are_reported_separately_and_traced` |
| A failed branch's error never reached the report's retrieval failures (no degraded banner). | Method degradation is recorded in the merged trace and the issue. | `test_a_degraded_branch_does_not_stop_the_others` |
| Parallel model calls could all pass the budget check before any was charged. | `Budget` reserves a slot (`in_flight`) with the check, before the await. | `test_concurrent_calls_cannot_overrun_the_call_budget` |
| Contrary and follow-up calls recorded no context package. | Recorded, with prompt and rendered hashes. | `test_a_failed_proposal_degrades_only_its_branch` |
| One invalid follow-up answer failed the whole step and then the run. | A failed proposal degrades and exhausts only its issue (or marks the contrary search degraded); revocation, cancellation and budget still stop the run. | `test_a_failed_proposal_degrades_only_its_branch` |
| A search exception, transient or not, became a permanently empty issue and was never retried. | Exceptions fail the step for the engine's bounded retry; only method degradation is per-branch. | `test_a_raised_search_error_is_retried_never_reported_as_empty` |

### LEX-006 limitations

| Limitation | Target |
|---|---|
| Sufficiency thresholds (3 passages, 2 documents) and the issue and pass caps are uncalibrated (NOT YET MEASURED). | LEX-011 (evaluation; real calibration blocked on attorney labels) |
| A failed step attempt does not persist the model calls it charged, so a retry may spend them again (pre-existing; bounded by `max_attempts`). | Closed in LEX-012 |
| "Possible contrary authority" means a passage found only by adverse queries; it is not verified as adverse. | LEX-007 (assertion verification) |
| A cancelled provider call may still be billed by the provider. | Inherent |

## LEX-007 — independent evidence and assertion verification

- **Deterministic text check** (`verification/text_check.py`, `POST
  /api/verification/check-text`). No model is called, and the pasted text is neither stored
  nor logged. Every citation is checked against the active snapshot. Every double-quoted
  passage of four or more words is attributed to a citation in its paragraph: the first one
  after it, otherwise the last one before it ("Id." inherits its antecedent). It is then
  located in the cited decision's stored text. A genuine quotation attributed to the wrong
  decision is NOT_FOUND. Statuses: verified, needs_review (altered or truncated),
  not_found, unverifiable, source_unavailable, unattributed, too_short. Quotations beyond
  300, and paragraphs whose quotation marks do not pair up, are counted as not checked.
- **Single-assertion workflow** (`assertion_verification` v1): retrieve, then the
  independent verifier (`AssertionVerifier.assess`, existing rules), then a report with an
  explanation built by fixed rules, and the attorney gate.
- **Contrary recheck** (`research` v3): each supported assertion (at most 10) is
  re-assessed against the possible contrary authority only (at most 8 passages). A
  CONTRADICTED result needs verified quotations. It is a quality flag and never changes the
  assertion's own status. v2 and v1 runs resume with their own steps.
- **Adversarial fixtures** (`adversarial_brief.txt` with `adversarial_expected.json`, both
  SYNTHETIC): a fabricated docket, a misattributed quotation, a dropped qualification, an
  altered word, a short form, a record citation, an unattributed quotation and a wrong
  date. Each gets its documented status.
- **Fixed during implementation:** a quotation directly before a citation was read as part
  of the stated case name, so the name could never be confirmed (NAME_AMBIGUOUS).
  Sentence punctuation followed by a closing quotation mark now ends the name search.

### LEX-007 independent review (fixed before merge)

| Finding | Fix | Regression test |
|---|---|---|
| A quotation wrapping onto a new line shifted the pairing of every later quotation mark. | Pairing within each paragraph; single newlines allowed; unbalanced marks counted (`unpaired_marks`). | `test_quotations_are_paired_within_paragraphs` |
| A quotation in a parenthetical, or in another sentence, was attributed to the next citation and reported as misattributed. | Fixed rules: enclosing parenthetical, then a citation in the same sentence; otherwise unattributed. | `test_attribution_follows_the_fixed_rules` |
| Quotations that could not be compared (heavily edited) were reported NOT_FOUND. | New UNVERIFIABLE status. | `test_quotations_that_could_not_be_compared_are_not_reported_as_wrong` |
| A citation partly outside the corpus made its quotation NOT_FOUND. | SOURCE_UNAVAILABLE when the citation is not fully in the corpus. | same |
| A decision with no stored text gave NOT_FOUND. | SOURCE_UNAVAILABLE. | `test_a_cited_decision_without_text_is_not_reported_as_verified` |
| The quotation matching blocked the API event loop. | Runs in a worker thread; paragraph bounds computed once. | (behavioural; covered by the API test) |
| The advisory recheck could exhaust the budget and fail the run. | Rechecks only what the remaining budget allows, keeping the challenge step's calls; stops on token exhaustion. | `test_the_recheck_never_spends_the_budget_later_steps_need` |
| Assertions not rechecked, and candidates not shown, were invisible to the attorney. | Quality flags for every gap; the web report shows the recheck. | `test_recheck_flags_report_contradictions_and_everything_not_rechecked` |
| The run page crashed on an assertion-verification report. | A dedicated report view, chosen by workflow type. | web typecheck |

### LEX-007 limitations

| Limitation | Target |
|---|---|
| A quotation is attributed only through a citation in its own sentence or an enclosing parenthetical; block quotations and quotations attributed elsewhere are UNATTRIBUTED (not checked). | LEX-011 (measure on real briefs) |
| A quotation that spans two stored paragraphs of the decision is NOT_FOUND. | LEX-009 (document intelligence) |
| Single quotation marks and quotations of fewer than four words are not checked. | Documented rule |
| Verification accuracy on real briefs is NOT YET MEASURED. | LEX-011 (WP14; blocked on data access) |

## LEX-008 — human validation and approval workflows

- **Reviews bound to versions** (`workflows/reviews.py`, migration 0008, ADR-0011):
  - Actions: approve, reject, request revision, request research, comment.
  - Targets: the report, one assertion, one evidence passage, an ontology relationship or
    a context item.
  - Every review names the SHA-256 the reviewer was shown. Run targets also name the step
    row.
  - Validity is derived when read: a revised run, a changed matter context or an
    invalidated gate makes a review "no longer apply". It is never counted as approval.
- **One code path per decision.**
  - Report approval and rejection are the gate decision and also record the review.
  - Revision rewinds to synthesis; the next draft sees the request (prompt `synthesizer`
    v2, JSON).
  - Research requests start a linked follow-up run in the same transaction as the review.
- **Authorization:** only attorneys on the matter decide; any member comments; every
  action is audited (`review.*`).
- **Web:** the run page lists what can be reviewed and the review history, and states when
  a review no longer applies. Actions are offered only while the review targets match the
  report on screen.

### LEX-008 independent review (fixed before merge)

| Finding | Fix | Regression test |
|---|---|---|
| A finding's text (model output) was pasted into the synthesis prompt and into the follow-up question as if the attorney had written it, so injected text could read as an instruction. | Revision requests go to the model as JSON, keeping the attorney's request apart from the finding as drafted; the prompt marks the finding as data. The finding never enters a follow-up question. | `test_revision_rewinds_to_synthesis_and_shows_the_request`, `test_research_request_starts_a_linked_follow_up_run` |
| A gate decision (gate row, then run row) racing a revision (run row, then gate row) could deadlock and return a 500. | Gate decisions lock the run row first. | `test_a_decision_racing_a_revision_never_deadlocks` |
| The review form used hashes fetched separately from the report on screen. | Actions are offered only while the two hashes match; otherwise the page asks for a reload. | web typecheck and lint |
| An active revision request was immediately shown as "no longer applies". | Revision and research requests are actions, not judgments of a version, and are not invalidated by the revision they cause. | `test_revision_rewinds_to_synthesis_and_shows_the_request` |
| ADR said gate invalidation (e.g. cancellation) invalidates every review of the run. | ADR narrowed: it applies to report decisions. Cancellation does not change the reviewed text. | (documentation) |
| A revision request was silently dropped when the rerun found no evidence. | Each request is listed under "unanswered" as not addressed. | `test_a_revision_with_no_evidence_is_reported_unaddressed` |
| A follow-up run's review could bind to a step superseded by a concurrent revision. | The re-check in the run's transaction takes a share lock on the original run. | `test_a_follow_up_run_is_not_kept_without_its_review` |
| NUL characters in a comment or target id caused a 500. | Rejected by validation (422). | `test_review_requests_are_validated` |
| Reviews could be deleted. | The trigger blocks DELETE as well as UPDATE. | (migration) |
| Some tests did not prove their claims: rollback of a follow-up run, the 409 reason, paralegal redirects, a cancelled run. | Tests added or sharpened. | `test_only_attorneys_redirect_and_a_cancelled_run_is_not_revised`, API test |

### LEX-008 limitations

| Limitation | Target |
|---|---|
| Approving an assertion or passage records the attorney's judgment. It does not mark the assertion `human_validated` in the report and does not release the run's gate. | Documented (ADR-0011) |
| Ontology relationships and context items are decided through their own flows; here they can only be commented on. | Documented |
| No review assignment, notifications or per-paragraph review in the reader. | LEX-009, LEX-010 |
| Revision quality depends on the model; with the MOCK model a revision reproduces the same draft. | NOT YET MEASURED |

## LEX-009 — document intelligence and hierarchical summaries

- **Summaries** (`agents/summary.py`, workflow `document_summary` v1, ADR-0012):
  - A one-sentence and a short summary of every substantive paragraph, then a document
    summary with executive summary, key facts, issues, arguments, holdings and outcome.
  - Stored only in run outputs, never in the corpus. Each paragraph summary carries the
    source paragraph's hash; the report carries the prompt versions, the model and the label
    `AI-generated, unreviewed`, and waits at an attorney gate.
- **Deterministic acceptance:**
  - Ids outside the batch are rejected; two summaries for one paragraph reject both.
  - Every quotation must appear verbatim in its source paragraph (`common/quoting.py`).
  - Every document-summary item must cite paragraphs in scope.
- **Partial results:** each paragraph that is not summarized is listed with its reason
  (per-document limit, budget, failed batch, no valid summary). The report says it is partial
  and lists every reason.
- **Comparison** (`documents/compare.py`, `GET /api/compare`): no model. Hash alignment,
  moves first, then word-similarity pairing with a lossless word diff. Oversize input is
  refused, never truncated.
- **API and web:** `GET /api/matters/{id}/summaries` returns a matter's latest summary of a
  version with its review state. The run page shows the summary with its label, coverage
  counts, the paragraphs not summarized and links to each original paragraph.

### LEX-009 independent review (fixed before merge)

| Finding | Fix | Regression test |
|---|---|---|
| The quotation regex could be bypassed: a short quotation shifted the pairing so a fabricated one went unchecked; inner, unclosed and single-quoted quotations were ignored. | Quotation marks are paired strictly in order with no minimum length; inner quotations are checked; single quotes, low-9, guillemets and full-width marks are recognised; unpaired marks reject the summary. | `test_quoting.py` |
| Corrective retries could use up the call kept for the document summary. | Batches are counted at their maximum calls (retries included) and the document summary keeps as many. | `test_retries_never_spend_the_document_summary_calls` |
| Short paragraphs (often the operative order) never reached the document summary. | Their original text is given to the document summary, labelled as original, and may be cited. | `test_with_no_paragraph_budget_only_short_originals_are_used` |
| Whitespace inflated comparison similarity, so unrelated paragraphs were paired; the comparison blocked the event loop. | Similarity is scored on words only, at most 2,000 per paragraph; the comparison runs in a worker thread. | `test_unrelated_paragraphs_of_similar_length_are_not_paired` |
| A moved paragraph could be paired with another one; ties went to the latest candidate. | Moves are matched before similarity pairing; ties go to the earliest. | `test_a_moved_paragraph_is_matched_before_similar_ones_are_paired` |
| Whether a duplicate summary was rejected depended on its order. | All summaries for a repeated id are rejected. | `test_accept_keeps_one_valid_summary_per_paragraph` |
| The UI did not show which paragraphs were left out. | Coverage counts and the list of paragraphs not summarized, with reasons and links. | e2e `a document summary is labelled...` |
| Model-supplied ids had no length limit; titles entered prompts raw. | Ids are limited to 200 characters; titles are JSON-quoted as data. | (validation) |

### LEX-009 limitations

| Limitation | Target |
|---|---|
| A summary that misdescribes its paragraph without quoting it cannot be caught deterministically. The safeguards are the label, the source hash, the link to the original and the attorney gate. | Documented (ADR-0012) |
| Summary faithfulness and coverage of legal qualifications. | NOT YET MEASURED (LEX-011, needs real models and reviewers) |
| Summaries are per matter; there is no shared cache for public decisions. | Documented |
| The reader with summaries beside each original paragraph. | LEX-010 |

## LEX-010 — attorney-first conversational workspace

- **Workspace** (web): Home, Chat, Matters, Library and Reviews, with light and dark modes.
- **Deterministic chat routing** (`agents/routing.py`, `POST /api/chat/route`, ADR-0013):
  - A clear request proposes one workflow: research, document summary, brief verification
    or comparison.
  - The attorney chooses when several workflows match, when a question also names one,
    or when the message is unclear.
  - Direct requests to draft, file or send are refused with the reason, with research
    still offered.
  - Routing starts nothing; the attorney confirms and supplies the inputs.
- **Chat**: the attorney's messages and, for each run a message started, the run's real
  status and review state with a link to the result. There is no generated assistant text.
- **Run links**: a message links only a run its author started in the conversation's
  matter, and a run is linked to at most one message (migration 0009). The matter comes
  from the conversation record.
- **Review inbox** (`GET /api/inbox`): pending gates in the actor's matters, oldest first,
  with a truncation flag.
- **Reader**: opened from a matter, each original paragraph is shown beside the matter's
  latest summary of it, labelled with the review state. A summary is shown only when its
  source hash matches (the reader API now returns paragraph hashes) and its report was not
  rejected or invalidated.
- **Comparison view** over `GET /api/compare`.

### LEX-010 independent review (fixed before merge)

| Finding | Fix | Regression test |
|---|---|---|
| Research questions about filing or drafting ("When must a protester file with the GAO?") were refused, with no way to run them. | Only direct requests to act are refused; questions are research; a refusal offers research. | `test_routing.py` |
| A single keyword overrode question form ("What is the standard for summary judgment?" was routed to a summary). | A question that names a workflow asks the attorney to choose, with research among the options. | `test_routing.py` |
| "Can you send this to opposing counsel?" was routed to research. | Requests addressed to LexGraph ("can you / could you …") and inflected verbs are refused. | `test_routing.py` |
| A double click started two runs; a run whose message failed to record was not reported, and the matter came from the URL. | One submission at a time. An unrecorded run is reported with its link and blocks a retry. The matter comes from the conversation record. | e2e `a double click starts one run…`, `a conversation from another matter…` |
| Rejected or invalidated summaries were shown beside the original, labelled "unreviewed". | They are withheld; asides are labelled with the review state. | e2e `a rejected summary is withheld…` |
| Alerts had low contrast in dark mode. | Dark tints for status backgrounds, and light shades for status text. | (CSS) |
| A message could link another member's run, or a run already linked. | Author and single-link checks under a run-row lock, plus a unique index. | `test_workspace_inbox_and_linked_runs` |
| The inbox truncated silently; a missing brief classification could read as Public in other callers. | Truncation flag shown in Home and Reviews; `briefPayload` refuses an empty classification. | API test, e2e |

### LEX-010 limitations

| Limitation | Target |
|---|---|
| Routing quality is limited to its patterns. It is measured only on synthetic unit cases; unusual phrasing leads to a choice, not a wrong run. | NOT YET MEASURED on real requests |
| No memo drafting or matter briefing workflow: such requests are refused. | Future work package with its own evaluation |
| Run status in chat refreshes on demand, not by push. | Documented |
| Dark-mode contrast was checked by design, not by an automated accessibility audit. | Closed in LEX-012 (measured; two failures fixed) |

## LEX-011 — evaluation and benchmarking

- **E1–E8** follow the owner's definitions: E1–E5 are retrieval experiments, and E6–E8 score
  one real research run per case at three acceptance rules. X1–X3 keep the earlier variants
  measurable. ADR-0014, `EVALUATION.md`.
- **Manifests**: every report embeds a manifest built from what actually ran, and its hash.
- **SYNTHETIC adversarial fixture** for the deterministic quotation and citation checks.

### LEX-011 independent review (fixed before merge)

| Finding | Fix | Regression test |
|---|---|---|
| The harness claimed the oldest queued run of any matter or tenant, spending its budget, and could leave its own run pending. | `run_next(run_id)` claims only that run; a time limit per case; unfinished runs are cancelled. | `test_only_the_evaluation_run_executes_and_nothing_is_left_behind`, `test_a_run_held_by_another_worker_is_bounded_and_cancelled` |
| Evaluation runs could be made in a client's matter and left gates in its inbox. | The matter's name must start with `EVALUATION: `; observed runs are cancelled; a context change mid-evaluation is not scored. | `test_evaluation_never_runs_in_a_client_matter`, `test_a_context_change_during_the_evaluation_is_not_scored` |
| E6 (no verifier) was credited with paragraphs only the verifier quoted. | E6 counts the author's quotations only. | `test_e6_never_sees_the_verifier_…` |
| E8 counted an exhausted budget as a rejection, and equalled E7 silently when there was no recheck. | Withheld assertions carry a reason; skipped rechecks are listed; a run without a recheck step has no E8. | `test_e8_says_why_it_withheld_…` |
| Traps matched inside longer words and behind negations; blank traps matched everything. | Whole-word matching; negated matches go to human review; traps need three words; the rate is documented as a lower bound. | `test_trap_matching_…`, `test_a_trap_that_would_match_…` |
| The manifest left out configuration defaults, and E6–E8 had none. | Full configurations; a `ResearchSetup` with versions, prompts, models, retrieval policy and budget. | `test_manifest_identity_…`, `test_research_results_are_reported_…` |
| A caller could supply a manifest that did not match the run, MOCK labels relied on the double's own name, and the code version was free text. | `evaluate` builds the manifest; any client other than the production one is named MOCK; the code version comes from git, or is marked `declared:`. | `test_only_production_clients_…`, `test_the_evaluated_code_version_is_read_from_git` |
| A missing experiment view was scored as zero accepted. | Listed as failed and excluded. | `test_unscored_cases_…` |
| Nothing guarded the test split for research cases; research cases without runs were dropped silently. | The harness selects by split; runs outside the evaluation are refused; E6–E8 are reported as skipped. | `test_research_results_are_reported_…` |
| The documentation said all adversarial gold labels were written before running; two were added afterwards. | Corrected in the fixture header and `EVALUATION.md`; the test lists the two known failures by name. | `test_adversarial_fixture_accepts_nothing_unfaithful` |

### LEX-011 limitations

| Limitation | Target |
|---|---|
| No accuracy figures exist: no real corpus, attorney labels or approved models. | NOT YET MEASURED (OPEN-2, OPEN-6, WP14) |
| Paraphrased traps are missed; the trap acceptance rate is a lower bound. | Attorney review of accepted assertions (WP14) |
| Matter context and the contrary search are not isolated by E6–E8. | Separate runs, once real cases exist |
| The manifest does not record the state of the vector and graph indexes. | Reconcile before an evaluation (documented) |
| E6–E8 are run from code, not the CLI. | When an evaluator account is provisioned |

## LEX-012 — security, reliability and deployment preparation (merged to `develop`, PR #13)

- **Upload quarantine** (`policy/uploads.py`): damaged, disguised or non-text uploads are
  refused before anything is stored, with the reasons, hash and size. Also applied to the
  pasted-text check.
- **Limits**: 2 MiB request bodies, declared or streamed; refusals itemized up to 30 per
  user and minute, then counted (migration 0010).
- **Audit page** for administrators: paging, filtering and counted refusals.
- **Production checks** at startup, a configuration contract (`DEPLOYMENT.md`), a threat
  model (`docs/threat-model.md`) and a full-stack smoke test on a throwaway stack.
- ADR-0015.

### Defects found in existing code (fixed)

| Defect | Fix | Regression test |
|---|---|---|
| A NUL character in any text field caused a 500. | Refused as invalid input (422). | `test_a_nul_character_anywhere_is_invalid_input_not_a_server_error` |
| Document text reached the server log: driver errors quote it, uvicorn's handlers bypassed the JSON formatter, and the standalone worker never installed it. | Exceptions are logged as type and stack only, by every service process. | `test_exceptions_are_logged_without_their_messages`, `test_uvicorn_logs_go_through_…`, `test_the_standalone_worker_logs_…` |
| API and proxy access logs recorded search queries. | Request logs leave out query strings. | `test_uvicorn_logs_go_through_…`; smoke test `check_logs` |
| A model output containing NUL could not be stored, and the run was repeated without end, spending budget each time. | A failure to store an output is a counted attempt. | `test_an_output_that_cannot_be_stored_fails_after_bounded_retries` |
| A failed attempt forgot the model calls it made, so a retry could overspend, and the audit trail lacked them. | Budget and calls are stored with the failed attempt. | `test_a_failed_attempt_keeps_the_model_calls_it_made` |
| Contrast below WCAG AA: paragraph numbers (light, 2.49:1) and highlighted citations (dark, 2.24:1). | Colours changed. | e2e: every page in both modes |

An existing test asserted that exception messages are logged (`RuntimeError: boom`). It now
asserts the type and the absence of the message, because messages can quote privileged text.

### Independent review

The review of this phase reported 11 findings. All were confirmed and 10 are fixed in code;
the last is documented. Checking them found three more defects (marked +).

| Finding | Fix | Regression test |
|---|---|---|
| Quotations that drop their condition or exception still verified when a case or company name ("v.", "Corp.") stood between them: the period was read as the end of the sentence. | Periods of common legal abbreviations and initials do not end a sentence. Doubt joins sentences, which can only flag more. | `test_an_abbreviation_does_not_end_the_sentence` |
| Search text reached the proxy's log when the API was down. | Error log off for `/api/`. | Smoke test `check_logs` (API stopped) |
| A NUL in a model-call record (the provider's model id) still repeated a run without end. | Unusable model ids are a malformed response; records are stored with U+FFFD. | `test_an_unusable_model_id_is_a_malformed_response`, `test_an_unstorable_call_record_does_not_lose_the_attempt` |
| Right-to-left embeddings and isolates were admitted in uploads. + So were the marks U+200F and U+061C; a test listed U+200F as harmless. Measured in Chromium. | Refused. | `test_damaged_text_is_refused_with_its_reason` |
| Refusals of an MCP token whose owner lost access were itemized without limit. | Limited and counted like the others. | `test_tokens_are_scoped_and_rechecked_on_every_use` |
| Cancelling or revoking did not stop the extraction calls of brief verification and ontology extraction. | `StepContext.guarded`. | `test_cancellation_abandons_the_extraction_call_in_flight` |
| A double click on a review button started two follow-up runs. + The form that starts a run had the same defect. | Buttons are disabled while a request is pending. | e2e `a double click …` |
| Library search passed no tenant: with the ontology hop enabled, every search was reported as degraded. | The tenant is passed. | `test_search_uses_the_tenants_approved_interpretations` |
| The time limit per evaluation case was only checked between whole executions. | It interrupts the execution. | `test_a_slow_model_cannot_exceed_the_case_time_limit` |
| Line endings were recorded as fixed before they were. | `.gitattributes` and normalization, in their own commit. | — |
| Refused calls with invalid MCP tokens are on no audit page. | Documented (ADR-0015). | — |
| + Invalid Unicode in a request field caused a 500, because the validation error echoed the input. | Validation errors do not contain the input. | `test_invalid_unicode_is_refused_without_echoing_the_input` |

One mock model split sentences at "RFP No. EX-0099" and quoted the fragment. The first fix
above now flags it, so the mock quotes the whole sentence; the expected result is unchanged.

### Full-stack smoke test

The first runs of the extended smoke test (every workflow in the worker container, a real
browser, the logs of every container; MOCK model) found two more defects, both older than
LEX-012. A later run on the final code passed.

| Defect | Fix | Regression test |
|---|---|---|
| PostgreSQL wrote part of a rejected document to its own log (`CONTEXT`, `DETAIL`): a NUL in a research question or a brief put its text there. | JSON containing NUL is refused before it reaches the server; the server logs errors tersely (`compose.yaml`; a production requirement in `DEPLOYMENT.md`). | `test_a_nul_in_json_never_reaches_the_server`; smoke test `check_logs` |
| The worker container was always "unhealthy": it inherited the API image's HTTP health check. | Disabled for the worker. | Smoke test (waits for the worker) |

### LEX-012 limitations

| Limitation | Target |
|---|---|
| Rate limiters are per process; no shared limiter. | Hosting decision (OPEN-7) |
| No cloud deployment, infrastructure as code, OpenTelemetry exporter or backup test. | OPEN-7 |
| No single sign-on, second factor or row-level security. | Before a pilot (`docs/threat-model.md`) |
| A run that is cancelled or loses authorization during a step does not store the calls of that step. The run is over, so they cannot be spent again. | Documented |
| The smoke test runs the workflows with a scripted MOCK model, and works only with Docker Desktop (it reaches the mock through `host.docker.internal`). | OPEN-6 |
| Repeated submissions are prevented in the UI. The API has no idempotency key: two identical requests sent directly start two runs, each within its budget. | Before API clients exist |
| The worker has no health check of its own. | Hosting decision (OPEN-7) |
| Container base images are not scanned for vulnerabilities. | OPEN-7 |
| Refused calls with invalid MCP tokens are visible only in the database. | Operator tooling, with hosting (OPEN-7) |
| An evaluation run stopped by its time limit stays "running" until its lease expires and a worker closes it. | Documented |
