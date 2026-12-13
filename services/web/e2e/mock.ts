// MOCKED API shared by the end-to-end specs: every /api request is answered by page.route.
// The specs check UI behaviour (rendering, gating, links); they are not live validation.
import { expect, type Page, type Route } from "@playwright/test";

export const VERSION = "synthetic:b-900010@0123456789abcdef";
export const PARA = `${VERSION}#p2`;
export const ATTORNEY = {
  user_id: "u1",
  tenant_id: "firm-a",
  role: "attorney",
  email: "atty@a.example",
  permissions: ["view_matter", "run_workflow", "approve_output"],
};
export const REPORT = {
  question: "Must the evaluation be documented?",
  snapshot_id: 1,
  corpus_versions: 2,
  coverage_note: "Searched 2 document versions in corpus snapshot 1.",
  status_counts: { supported: 1, unsupported: 1 },
  assertions: [
    {
      text: "The agency must document its evaluation.",
      kind: "legal_rule",
      status: "supported",
      support: [
        {
          evidence_id: `${PARA}:0-10`,
          quote: "The agency",
          passed: true,
          match: "exact",
          reason: null,
        },
      ],
      verifier_verdict: "supported",
      verifier_quotes: [],
      verifier_rationale: "Quoted text states the rule.",
      citations: [],
      issues: [],
      human_validated: false,
    },
    {
      text: "The protest was sustained.",
      kind: "holding",
      status: "unsupported",
      support: [],
      verifier_verdict: null,
      verifier_quotes: [],
      verifier_rationale: null,
      citations: [],
      issues: ["no verified supporting quotation"],
      human_validated: false,
    },
  ],
  unanswered: [],
  counterarguments: [],
  unsupported_concerns: [],
  retrieval_failures: { dense: "timeout" },
  omitted_evidence: [],
  disclaimer: "Research aid only. Not legal advice.",
};
export const RUN = {
  run_id: "r1",
  matter_id: "m1",
  workflow_type: "research",
  status: "awaiting_approval",
  snapshot_id: 1,
  next_step: 6,
  error: null,
  budget: { model_calls: 5 },
  created_at: "2026-12-08T10:00:00Z",
};
export const GATE = {
  gate_id: "g1",
  step_index: 5,
  gate_type: "attorney_review",
  subject_sha256: "ab".repeat(32),
  status: "pending",
  decided_by: null,
  decided_at: null,
  rationale: null,
  created_at: "2026-12-08T10:00:00Z",
};

export const DOCUMENT = {
  document_id: "synthetic:b-900010",
  version_id: VERSION,
  title: "B-900010 (SYNTHETIC)",
  tribunal: "GAO",
  document_type: "decision",
  decision_date: "2025-06-09",
  docket_numbers: ["B-900010"],
  source_system: "synthetic",
  source_url: null,
  acquired_at: RUN.created_at,
  license: "CC0-1.0",
  is_synthetic: true,
  paragraphs: [
    {
      paragraph_id: PARA,
      ordinal: 2,
      kind: "body",
      text: "The agency relied on FAR 9.505.",
      text_sha256: "d".repeat(64),
      footnote_number: null,
      citations: [
        { kind: "far", key: "far:9.505", raw: "FAR 9.505", start: 21, end: 30, warnings: [] },
      ],
    },
  ],
};

export const SUMMARY = {
  version_id: VERSION,
  title: "Example Systems Integration, LLC (SYNTHETIC)",
  label: "AI-generated, unreviewed",
  paragraphs_total: 3,
  partial: true,
  partial_reasons: ["the model budget was exhausted"],
  document: {
    sections: {
      executive_summary: [{ text: "The protest concerns staffing.", paragraph_ids: [PARA] }],
      key_facts: [],
      issues: [],
      arguments: [],
      holdings: [],
      outcome: [],
    },
    rejected_items: 0,
    prompt_key: "document_summarizer@1",
    model_id: "mock-a",
    skipped_reason: null,
    originals_not_shown: 0,
  },
  paragraphs: [
    {
      paragraph_id: PARA,
      ordinal: 1,
      source_text_sha256: "d".repeat(64),
      one_sentence: "The agency evaluated staffing.",
      short: "The agency evaluated staffing and assigned a weakness.",
    },
  ],
  read_in_full: [],
  not_summarized: [{ paragraph_id: "p3", reason: "the model budget was exhausted" }],
  rejected: [],
  disclaimer: "AI-generated summaries, unreviewed.",
};

export const INBOX_ITEM = {
  run_id: "r1",
  matter_id: "m1",
  matter_name: "Synthetic matter",
  workflow_type: "research",
  gate_id: "g1",
  waiting_since: RUN.created_at,
};
export const CONVERSATION = {
  conversation_id: "c1",
  matter_id: "m1",
  title: "Staffing protest",
  created_by: "u1",
  created_at: RUN.created_at,
};
export const MESSAGE = {
  message_id: "msg1",
  conversation_id: "c1",
  seq: 1,
  role: "attorney",
  text: "Summarize the staffing decision",
  run_id: null,
  in_reply_to: null,
  context_version: 0,
  created_at: RUN.created_at,
};
export const HIT = {
  paragraph_id: PARA,
  version_id: VERSION,
  document_id: "synthetic:b-900010",
  title: "B-900010 (SYNTHETIC)",
  decision_date: "2025-06-09",
  text: "The agency relied on FAR 9.505.",
  start: 0,
  end: 31,
  text_sha256: "d".repeat(64),
  fused_score: 1,
  methods: { lexical: 1 },
};
export const TRACE = {
  query: "staffing",
  methods_requested: ["lexical"],
  hits_per_method: { lexical: 1 },
  failures: {},
  stale_hits_dropped: 0,
  coverage: {
    snapshot_versions: 2,
    eligible_versions: 2,
    candidates: 1,
    returned_passages: 1,
    returned_documents: 1,
    filtered_hits_dropped: 0,
    duplicates_merged: 0,
    hops_run: 0,
    graph_scan_limited: false,
  },
};
export const COMPARISON = {
  left_version_id: VERSION,
  right_version_id: `${VERSION}-2`,
  same_document: true,
  counts: { same: 0, changed: 1, added: 0, removed: 0, moved: 0 },
  paragraphs: [
    {
      change: "changed",
      left_id: PARA,
      right_id: `${PARA}-2`,
      left_ordinal: 2,
      right_ordinal: 2,
      similarity: 0.8,
      segments: [
        { op: "equal", text: "The agency relied on " },
        { op: "delete", text: "FAR 9.505" },
        { op: "insert", text: "FAR 9.504" },
        { op: "equal", text: "." },
      ],
      diff_omitted: false,
    },
  ],
};

/** Answer one endpoint (registered after mockApi, so it takes precedence) and record the
 * request bodies it receives. */
export async function capture(
  page: Page,
  method: string,
  path: string,
  reply: (body: unknown) => unknown,
) {
  const bodies: unknown[] = [];
  await page.route(`**${path}`, async (route: Route) => {
    if (route.request().method() !== method) return route.fallback();
    const body: unknown = route.request().postDataJSON();
    bodies.push(body);
    await route.fulfill({ status: method === "POST" ? 201 : 200, json: reply(body) });
  });
  return bodies;
}

export async function mockApi(
  page: Page,
  actor: object | null,
  decisions: unknown[] = [],
  started: unknown[] = [],
  reviews: unknown[] = [],
  targetSha: string = GATE.subject_sha256,
) {
  let session = actor;
  // LEX-008 review targets as the API returns them; ``targetSha`` differing from the report
  // on screen simulates a report that changed between the two fetches.
  const targets = [
    { target_type: "report", target_id: "report", sha256: targetSha, label: "Report" },
    {
      target_type: "assertion",
      target_id: "assertions/0",
      sha256: "b".repeat(64),
      label: "The evaluation must be documented.",
    },
  ];
  const steps = [
    {
      step_index: 5,
      step_name: "report",
      output: REPORT,
      output_sha256: GATE.subject_sha256,
      completed_at: RUN.created_at,
    },
  ];
  const handlers: Record<string, (route: Route) => [unknown, number]> = {
    "GET /api/auth/me": () => (session ? [session, 200] : [{ detail: "no session" }, 401]),
    "POST /api/auth/login": () => {
      session = ATTORNEY;
      return [ATTORNEY, 200];
    },
    "GET /api/matters": () => [
      [{ matter_id: "m1", name: "Synthetic matter", created_at: RUN.created_at }],
      200,
    ],
    "GET /api/matters/m1/runs": () => [[RUN], 200],
    "GET /api/runs/r1": () => [{ run: RUN, steps, gates: [GATE] }, 200],
    "POST /api/matters/m1/runs": (route) => {
      started.push(route.request().postDataJSON());
      return [{ run_id: "r1" }, 202];
    },
    "POST /api/gates/g1/decision": (route) => {
      decisions.push(route.request().postDataJSON());
      return [{ status: "approved" }, 200];
    },
    "GET /api/runs/r2": () => [
      {
        run: { ...RUN, run_id: "r2", workflow_type: "document_summary" },
        steps: [{ ...steps[0], output: SUMMARY }],
        gates: [GATE],
      },
      200,
    ],
    "GET /api/runs/r2/review-targets": () => [[targets[0]], 200],
    "GET /api/runs/r2/reviews": () => [[], 200],
    "GET /api/runs/r1/review-targets": () => [targets, 200],
    "GET /api/runs/r1/reviews": () => [[], 200],
    "POST /api/reviews": (route) => {
      reviews.push(route.request().postDataJSON());
      return [
        {
          review_id: "v1",
          action: "request_revision",
          gate_status: null,
          follow_up_run_id: null,
          invalidated_gates: 1,
        },
        201,
      ];
    },
    [`GET /api/documents/${encodeURIComponent(VERSION)}`]: () => [DOCUMENT, 200],
    // LEX-010 workspace.
    "GET /api/inbox": () => [{ items: [INBOX_ITEM], truncated: false }, 200],
    "GET /api/matters/m1/conversations": () => [[CONVERSATION], 200],
    "GET /api/conversations/c1/messages": () => [
      { messages: [{ ...MESSAGE, run_id: "r2" }], truncated: false },
      200,
    ],
    "GET /api/search": () => [{ snapshot_id: 1, hits: [HIT], trace: TRACE }, 200],
    "GET /api/matters/m1/summaries": () => [
      {
        run_id: "r2",
        run_status: "awaiting_approval",
        review_status: "pending",
        created_at: RUN.created_at,
        report: SUMMARY,
      },
      200,
    ],
    "GET /api/compare": () => [COMPARISON, 200],
  };
  await page.route("**/api/**", async (route: Route) => {
    expect(route.request().headers()["x-lexgraph-csrf"]).toBe("1");
    const key = `${route.request().method()} ${new URL(route.request().url()).pathname}`;
    const handler = handlers[key];
    const [body, status] = handler ? handler(route) : [{ detail: `unmocked ${key}` }, 404];
    await route.fulfill({ status, json: body });
  });
}
