// MOCKED API: every /api request is answered by page.route below. These tests check UI
// behaviour (rendering, gating, links); they are not live end-to-end validation.
import { expect, test, type Page, type Route } from "@playwright/test";

const VERSION = "synthetic:b-900010@0123456789abcdef";
const PARA = `${VERSION}#p2`;
const ATTORNEY = {
  user_id: "u1",
  tenant_id: "firm-a",
  role: "attorney",
  email: "atty@a.example",
  permissions: ["view_matter", "run_workflow", "approve_output"],
};
const REPORT = {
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
const RUN = {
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
const GATE = {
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

const DOCUMENT = {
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
      footnote_number: null,
      citations: [
        { kind: "far", key: "far:9.505", raw: "FAR 9.505", start: 21, end: 30, warnings: [] },
      ],
    },
  ],
};

const SUMMARY = {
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

async function mockApi(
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
  };
  await page.route("**/api/**", async (route: Route) => {
    expect(route.request().headers()["x-lexgraph-csrf"]).toBe("1");
    const key = `${route.request().method()} ${new URL(route.request().url()).pathname}`;
    const handler = handlers[key];
    const [body, status] = handler ? handler(route) : [{ detail: `unmocked ${key}` }, 404];
    await route.fulfill({ status, json: body });
  });
}

test("login leads to the matter list", async ({ page }) => {
  await mockApi(page, null);
  await page.goto("/");
  await page.getByLabel("Email").fill("atty@a.example");
  await page.getByLabel("Password").fill("correct horse battery staple");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("link", { name: "Synthetic matter" })).toBeVisible();
});

test("report shows statuses, degraded retrieval and requires a rationale to approve", async ({
  page,
}) => {
  const decisions: unknown[] = [];
  await mockApi(page, ATTORNEY, decisions);
  await page.goto("/#/runs/r1");
  await expect(page.getByRole("note").first()).toHaveText("Research aid only. Not legal advice.");
  await expect(page.getByTestId("assertion")).toHaveCount(2);
  await expect(page.getByTestId("assertion").nth(1)).toContainText("unsupported");
  await expect(page.getByTestId("assertion").first()).toContainText(
    "not yet validated by an attorney",
  );
  await expect(page.getByRole("alert")).toContainText("dense: timeout");
  const approve = page.getByRole("button", { name: "Approve" });
  await expect(approve).toBeDisabled();
  await page.getByLabel("Decision rationale").fill("Reviewed against the cited decision.");
  await approve.click();
  await expect
    .poll(() => decisions)
    .toEqual([
      {
        approve: true,
        subject_sha256: GATE.subject_sha256,
        rationale: "Reviewed against the cited decision.",
      },
    ]);
});

test("paralegals cannot decide gates", async ({ page }) => {
  await mockApi(page, {
    ...ATTORNEY,
    role: "paralegal",
    permissions: ["view_matter", "run_workflow"],
  });
  await page.goto("/#/runs/r1");
  await expect(
    page.getByText("Only an attorney on this matter can decide this gate."),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve" })).toHaveCount(0);
});

test("an attorney requests a revision of one assertion, naming its hash", async ({ page }) => {
  const reviews: unknown[] = [];
  await mockApi(page, ATTORNEY, [], [], reviews);
  await page.goto("/#/runs/r1");
  await page.getByLabel("Item").selectOption("assertions/0");
  const revise = page.getByRole("button", { name: "Request revision" });
  await expect(revise).toBeDisabled();
  await page.getByLabel("Review comment").fill("Cite the rule.");
  await revise.click();
  await expect
    .poll(() => reviews)
    .toEqual([
      {
        matter_id: RUN.matter_id,
        run_id: "r1",
        target_type: "assertion",
        target_id: "assertions/0",
        target_sha256: "b".repeat(64),
        action: "request_revision",
        comment: "Cite the rule.",
      },
    ]);
});

test("reviews are not offered when the report changed since the page loaded", async ({ page }) => {
  await mockApi(page, ATTORNEY, [], [], [], "c".repeat(64));
  await page.goto("/#/runs/r1");
  await expect(page.getByText("The report changed since this page loaded.")).toBeVisible();
  await expect(page.getByLabel("Review comment")).toHaveCount(0);
});

test("paralegals may only comment", async ({ page }) => {
  await mockApi(page, { ...ATTORNEY, role: "paralegal", permissions: ["view_matter"] });
  await page.goto("/#/runs/r1");
  await page.getByLabel("Item").selectOption("assertions/0");
  await expect(page.getByRole("button", { name: "Comment" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Request revision" })).toHaveCount(0);
});

test("a document summary is labelled, partial results are stated, and links reach the original", async ({
  page,
}) => {
  await mockApi(page, ATTORNEY);
  await page.goto("/#/runs/r2");
  await expect(page.getByRole("note").first()).toContainText("AI-generated, unreviewed");
  await expect(page.getByRole("alert").first()).toContainText("the model budget was exhausted");
  await expect(page.getByTestId("paragraph-summary")).toHaveCount(1);
  await expect(page.getByTestId("coverage")).toContainText("1 of 3 paragraphs summarized");
  await expect(page.getByTestId("coverage")).toContainText("1 not summarized");
  await page.getByRole("link", { name: "¶ 1 (original)" }).click();
  await expect(page.getByText("SYNTHETIC document — not legal authority.")).toBeVisible();
});

test("evidence links open the reader with the exact span highlighted", async ({ page }) => {
  await mockApi(page, ATTORNEY);
  await page.goto("/#/runs/r1");
  await page.getByRole("link", { name: `${PARA}:0-10` }).click();
  await expect(page.getByText("SYNTHETIC document — not legal authority.")).toBeVisible();
  const paragraph = page.locator(`[id="${PARA}"]`);
  await expect(paragraph.locator("mark.bg-amber-300")).toHaveText("The agency");
  await expect(paragraph.locator("mark.bg-sky-100")).toHaveText("FAR 9.505");
  await expect(paragraph).toContainText("The agency relied on FAR 9.505.");
});

test("a brief upload cannot start until its classification is declared", async ({ page }) => {
  const started: unknown[] = [];
  await mockApi(page, ATTORNEY, [], started);
  await page.goto("/#/matters/m1");
  await page.getByLabel("Workflow").selectOption("brief_verification");
  await page.getByLabel("Brief title").fill("Synthetic brief");
  await page.getByLabel("Brief text").fill("Synthetic brief text. ".repeat(12));
  await expect(page.getByLabel("Classification")).toHaveValue("");
  await page.getByRole("button", { name: "Start" }).click();
  expect(started).toEqual([]); // the browser blocks submission: no request is sent
  await page.getByLabel("Classification").selectOption("Confidential");
  await page.getByRole("button", { name: "Start" }).click();
  await expect.poll(() => started.length).toBe(1);
  expect(started[0]).toMatchObject({
    workflow_type: "brief_verification",
    payload: { title: "Synthetic brief", classification: 2 },
  });
});
