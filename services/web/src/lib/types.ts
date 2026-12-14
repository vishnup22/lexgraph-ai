// Contracts mirrored from the API (services/api). Keep in sync with the Pydantic models.

export type Role = "admin" | "attorney" | "paralegal" | "viewer";

export interface Actor {
  user_id: string;
  tenant_id: string;
  role: Role;
  email: string;
  permissions: string[];
}

export interface Matter {
  matter_id: string;
  name: string;
  created_at: string;
}

export type RunStatus =
  "pending" | "running" | "awaiting_approval" | "completed" | "rejected" | "failed" | "cancelled";

export interface Run {
  run_id: string;
  matter_id: string;
  workflow_type: string;
  status: RunStatus;
  snapshot_id: number;
  next_step: number;
  error: string | null;
  budget: Record<string, number>;
  created_at: string;
}

export interface Step {
  step_index: number;
  step_name: string;
  output: Record<string, unknown>;
  output_sha256: string;
  completed_at: string;
}

export type GateStatus = "pending" | "approved" | "rejected" | "invalidated";

export interface Gate {
  gate_id: string;
  step_index: number;
  gate_type: string;
  subject_sha256: string;
  status: GateStatus;
  decided_by: string | null;
  decided_at: string | null;
  rationale: string | null;
  created_at: string;
}

export interface RunDetail {
  run: Run;
  steps: Step[];
  gates: Gate[];
}

export type AssertionStatus =
  | "supported"
  | "partially_supported"
  | "unsupported"
  | "contradicted"
  | "unverified"
  | "integrity_failure"; // cited support failed checks; not a verdict on the claim

export interface QuoteResult {
  evidence_id: string;
  quote: string;
  passed: boolean;
  match: string;
  reason: string | null;
}

export interface CitationResult {
  raw: string;
  kind: string;
  status: string;
  issues: string[];
}

export interface VerifiedAssertion {
  text: string;
  kind: string;
  status: AssertionStatus;
  support: QuoteResult[];
  verifier_verdict: string | null;
  verifier_quotes: QuoteResult[];
  verifier_rationale: string | null;
  citations: CitationResult[];
  issues: string[];
  human_validated: boolean;
}

export interface Counterargument {
  argument: string;
  kind: string;
  support: QuoteResult[];
  supported: boolean;
}

/** One researched issue (research v2): coverage is computed deterministically. */
export interface IssueState {
  index: number;
  issue: string;
  queries: string[];
  paragraph_ids: string[];
  documents: string[];
  failures: string[];
  sufficient: boolean;
  reason: string;
  exhausted: boolean;
}

/** A passage found only by contrary-authority queries: possibly adverse, not verified. */
export interface ContraryFinding {
  issue: number;
  paragraph_id: string;
  document_id: string;
  title: string;
}

/** One supported assertion re-assessed against possible contrary authority only. */
export interface ContraryCheck {
  assertion: number;
  status: AssertionStatus;
  verifier_quotes: QuoteResult[];
  issues: string[];
}

export interface ContraryRecheck {
  checks: ContraryCheck[];
  not_rechecked: number[];
  not_rechecked_reason: string | null;
  evidence_not_shown: string[];
  skipped_reason: string | null;
}

/** The gated report of a single-assertion verification run (LEX-007). */
export interface AssertionReport {
  assertion: string;
  snapshot_id: number;
  status: AssertionStatus;
  explanation: string[];
  result: VerifiedAssertion;
  coverage_note: string;
  retrieval_failures: Record<string, string>;
  examined: string[];
  omitted_evidence: string[];
  disclaimer: string;
}

/** The gated report step output (research or brief workflow). */
export interface Report {
  question?: string;
  title?: string;
  snapshot_id: number;
  coverage_note: string;
  status_counts: Record<string, number>;
  assertions: VerifiedAssertion[];
  unanswered?: string[];
  counterarguments?: Counterargument[];
  unsupported_concerns?: string[];
  retrieval_failures?: Record<string, string>;
  omitted_evidence?: string[];
  disclaimer: string;
  // Research v2 only.
  issues?: IssueState[];
  not_researched?: string[];
  passes?: number;
  contrary_candidates?: ContraryFinding[];
  quality_flags?: string[];
  evidence_beyond_limit?: string[];
  contrary_recheck?: ContraryRecheck | null;
}

export interface CitationView {
  kind: string;
  key: string | null;
  raw: string;
  start: number;
  end: number;
  warnings: string[];
}

export interface Paragraph {
  paragraph_id: string;
  ordinal: number;
  kind: string;
  text: string;
  text_sha256: string;
  footnote_number: number | null;
  citations: CitationView[];
}

export interface DocumentView {
  document_id: string;
  version_id: string;
  title: string;
  tribunal: string;
  document_type: string;
  decision_date: string | null;
  docket_numbers: string[];
  source_system: string;
  source_url: string | null;
  acquired_at: string;
  license: string;
  is_synthetic: boolean;
  paragraphs: Paragraph[];
}

export interface SearchHit {
  paragraph_id: string;
  version_id: string;
  document_id: string;
  title: string;
  decision_date: string | null;
  text: string;
  start: number; // offsets of text in the version's original text
  end: number;
  text_sha256: string;
  fused_score: number;
  methods: Record<string, number>;
}

export interface SearchResult {
  snapshot_id: number;
  hits: SearchHit[];
  trace: {
    query: string;
    methods_requested: string[];
    hits_per_method: Record<string, number>;
    failures: Record<string, string>; // non-empty = degraded retrieval
    stale_hits_dropped: number;
    coverage: {
      snapshot_versions: number; // PUBLIC versions only
      eligible_versions: number; // after filters
      candidates: number;
      returned_passages: number;
      returned_documents: number;
      filtered_hits_dropped: number;
      duplicates_merged: number;
      hops_run: number;
      graph_scan_limited: boolean;
    };
  };
}

export interface Neighbor {
  key: string;
  type: string;
  label: string;
  relation: string;
  direction: "in" | "out";
  method: string;
  review_status: string;
  evidence_ids: string[];
  party: string | null;
}

// LEX-008 attorney reviews. A review names the hash of exactly what the reviewer saw;
// ``current`` is computed by the server when the review is read.
export type ReviewTargetType =
  "report" | "assertion" | "evidence" | "ontology_item" | "context_item";
export type ReviewAction =
  "approve" | "reject" | "request_revision" | "request_research" | "comment";

export interface ReviewTarget {
  target_type: ReviewTargetType;
  target_id: string;
  sha256: string;
  label: string;
}

export interface ReviewRecord {
  review_id: string;
  matter_id: string;
  run_id: string | null;
  target_type: ReviewTargetType;
  target_id: string;
  target_sha256: string;
  action: ReviewAction;
  comment: string;
  reviewer: string;
  reviewer_email: string;
  follow_up_run_id: string | null;
  created_at: string;
  current: boolean;
  invalidated_reason: string | null;
}

export interface ReviewOutcome {
  review_id: string;
  action: ReviewAction;
  gate_status: GateStatus | null;
  follow_up_run_id: string | null;
  invalidated_gates: number | null;
}

export interface NewReview {
  matter_id: string;
  run_id: string | null;
  target_type: ReviewTargetType;
  target_id: string;
  target_sha256: string;
  action: ReviewAction;
  comment: string;
}

// LEX-009 document summaries: derived text, labelled, each paragraph summary carrying the
// hash of the original paragraph it was made from.
export interface SummaryItem {
  text: string;
  paragraph_ids: string[];
}

export interface ParagraphSummary {
  paragraph_id: string;
  ordinal: number;
  source_text_sha256: string;
  one_sentence: string;
  short: string;
}

export interface SummaryReport {
  version_id: string;
  title: string;
  label: string;
  paragraphs_total: number;
  partial: boolean;
  partial_reasons: string[];
  document: {
    sections: Record<string, SummaryItem[]>;
    rejected_items: number;
    prompt_key: string | null;
    model_id: string | null;
    skipped_reason: string | null;
    originals_not_shown: number;
  };
  paragraphs: ParagraphSummary[];
  read_in_full: string[];
  not_summarized: { paragraph_id: string; reason: string }[];
  rejected: string[];
  disclaimer: string;
}

// LEX-010 workspace.
export type Intent =
  "research" | "document_summary" | "brief_verification" | "compare" | "unsupported" | "clarify";

export interface RouteDecision {
  intent: Intent;
  reason: string;
  options: Intent[];
}

export interface AwaitingReview {
  run_id: string;
  matter_id: string;
  matter_name: string;
  workflow_type: string;
  gate_id: string;
  waiting_since: string;
}

export interface Inbox {
  items: AwaitingReview[];
  truncated: boolean; // more results are waiting than were returned
}

export interface Conversation {
  conversation_id: string;
  matter_id: string;
  title: string;
  created_by: string;
  created_at: string;
}

export interface ConversationMessage {
  message_id: string;
  conversation_id: string;
  seq: number;
  role: "attorney" | "assistant";
  text: string;
  run_id: string | null;
  in_reply_to: string | null;
  context_version: number;
  created_at: string;
}

export interface MessagePage {
  messages: ConversationMessage[];
  truncated: boolean;
}

export type ChangeKind = "same" | "changed" | "added" | "removed" | "moved";

export interface DiffSegment {
  op: "equal" | "insert" | "delete";
  text: string;
}

export interface AlignedParagraph {
  change: ChangeKind;
  left_id: string | null;
  right_id: string | null;
  left_ordinal: number | null;
  right_ordinal: number | null;
  similarity: number | null;
  segments: DiffSegment[];
  diff_omitted: boolean;
}

export interface Comparison {
  left_version_id: string;
  right_version_id: string;
  same_document: boolean;
  counts: Record<ChangeKind, number>;
  paragraphs: AlignedParagraph[];
}

export interface StoredSummary {
  run_id: string;
  run_status: RunStatus;
  review_status: GateStatus;
  created_at: string;
  report: SummaryReport;
}

export interface AuditEntry {
  audit_id: number;
  actor_id: string | null;
  action: string;
  target: string;
  detail: Record<string, unknown>;
  correlation_id: string | null;
  created_at: string;
}

export interface LimitedDenials {
  actor_id: string | null;
  window_start: string;
  denials: number;
  not_itemized: number;
}
