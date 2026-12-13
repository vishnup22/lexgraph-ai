// MOCKED API (see mock.ts): LEX-010 workspace UI behaviour only, not live end-to-end validation.
import { expect, test } from "@playwright/test";
import { VERSION, PARA, ATTORNEY, DOCUMENT, MESSAGE, SUMMARY, capture, mockApi } from "./mock";

test("home shows what waits for review, and the reviews page links each result", async ({
  page,
}) => {
  await mockApi(page, ATTORNEY);
  await page.goto("/");
  await expect(
    page.getByRole("link", { name: "1 result waiting for attorney review" }),
  ).toBeVisible();
  await page
    .getByRole("navigation", { name: "Workspace" })
    .getByRole("link", { name: "Reviews" })
    .click();
  await page.getByRole("link", { name: "research" }).click();
  await expect(page.getByRole("button", { name: "Approve" })).toBeVisible();
});

test("chat routes a summary request, asks for the document and links the run it started", async ({
  page,
}) => {
  const started: unknown[] = [];
  await mockApi(page, ATTORNEY, [], started);
  const routed = await capture(page, "POST", "/api/chat/route", () => ({
    intent: "document_summary",
    reason: "Matched the request wording.",
    options: ["research", "document_summary", "brief_verification", "compare"],
  }));
  const posted = await capture(page, "POST", "/api/conversations/c1/messages", () => ({
    message: { ...MESSAGE, seq: 2, run_id: "r1" },
    run_id: "r1",
  }));
  await page.goto("/#/chat?matter=m1&c=c1");
  // The earlier message shows its run's real status, read from the server.
  await expect(page.getByTestId("run-card")).toContainText("Document summary");
  await page.getByLabel("Message").fill("Summarize the staffing decision");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByTestId("route")).toContainText("Routed to: Summarize a document");
  expect(routed).toEqual([{ text: "Summarize the staffing decision" }]);
  await expect(page.getByRole("button", { name: "Summarize" })).toBeDisabled();
  await page.getByLabel("Document search").fill("staffing");
  await page.getByRole("button", { name: "Find" }).click();
  await page.getByRole("button", { name: "B-900010 (SYNTHETIC)" }).click();
  await page.getByRole("button", { name: "Summarize" }).click();
  await expect.poll(() => posted.length).toBe(1);
  expect(started).toEqual([
    { workflow_type: "document_summary", payload: { version_id: VERSION } },
  ]);
  expect(posted[0]).toEqual({ text: "Summarize the staffing decision", run_id: "r1" });
});

test("an unsupported request is refused with the reason and nothing runs", async ({ page }) => {
  const started: unknown[] = [];
  await mockApi(page, ATTORNEY, [], started);
  await capture(page, "POST", "/api/chat/route", () => ({
    intent: "unsupported",
    reason: "LexGraph does not draft, file or send documents.",
    options: [],
  }));
  const posted = await capture(page, "POST", "/api/conversations/c1/messages", () => ({}));
  await page.goto("/#/chat?matter=m1&c=c1");
  await page.getByLabel("Message").fill("Draft a letter to the agency");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByTestId("route")).toContainText("does not draft");
  await page.getByRole("button", { name: "Close" }).click();
  expect(posted).toEqual([]);
  expect(started).toEqual([]);
});

test("an unclear request asks the attorney to choose before anything runs", async ({ page }) => {
  await mockApi(page, ATTORNEY);
  await capture(page, "POST", "/api/chat/route", () => ({
    intent: "clarify",
    reason: "It is not clear what to run. Choose a workflow.",
    options: ["research", "document_summary", "brief_verification", "compare"],
  }));
  const posted = await capture(page, "POST", "/api/conversations/c1/messages", () => ({
    message: { ...MESSAGE, seq: 2 },
    run_id: "r1",
  }));
  await page.goto("/#/chat?matter=m1&c=c1");
  await page.getByLabel("Message").fill("staffing");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByRole("button", { name: "Start research" })).toHaveCount(0);
  await page.getByRole("button", { name: "Research question" }).click();
  await page.getByRole("button", { name: "Start research" }).click();
  await expect.poll(() => posted.length).toBe(1);
  expect(posted[0]).toEqual({ text: "staffing", research: true });
});

test("the reader shows each summary beside the exact original, and refuses a mismatch", async ({
  page,
}) => {
  await mockApi(page, ATTORNEY);
  await page.goto(`/#/reader/${encodeURIComponent(VERSION)}?matter=m1`);
  await expect(page.getByTestId("summary-banner")).toContainText("AI-generated, unreviewed");
  await expect(page.getByTestId("summary-banner")).toContainText("attorney review: pending");
  await expect(page.getByTestId("aside-summary")).toContainText("The agency evaluated staffing.");
  await expect(page.locator(`[id="${PARA}"]`)).toContainText("The agency relied on FAR 9.505.");

  const changed = { ...DOCUMENT.paragraphs[0], text_sha256: "e".repeat(64) };
  await page.route(`**/api/documents/**`, (route) =>
    route.fulfill({ json: { ...DOCUMENT, paragraphs: [changed] } }),
  );
  await page.reload();
  await expect(page.getByRole("alert")).toContainText("made from different text");
  await expect(page.getByTestId("aside-summary")).toHaveCount(0);
});

test("a comparison shows word-level changes and links both originals", async ({ page }) => {
  await mockApi(page, ATTORNEY);
  await page.goto(`/#/compare?left=${encodeURIComponent(VERSION)}&right=x`);
  await expect(page.getByTestId("compare-counts")).toContainText("1 changed");
  await expect(page.locator("del")).toHaveText("FAR 9.505");
  await expect(page.locator("ins")).toHaveText("FAR 9.504");
  await expect(page.getByRole("link", { name: "earlier ¶2" })).toBeVisible();
});

test("dark mode is a saved choice", async ({ page }) => {
  await mockApi(page, ATTORNEY);
  await page.goto("/");
  await page.getByRole("button", { name: "Dark mode" }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.reload();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.getByRole("button", { name: "Light mode" }).click();
  await expect(page.locator("html")).not.toHaveClass(/dark/);
});

test("a double click starts one run, and a run that could not be recorded is reported", async ({
  page,
}) => {
  const started: unknown[] = [];
  await mockApi(page, ATTORNEY, [], started);
  await capture(page, "POST", "/api/chat/route", () => ({
    intent: "document_summary",
    reason: "Matched the request wording.",
    options: [],
  }));
  // The run starts, but linking it to the message fails (e.g. a server-side check).
  await page.route("**/api/conversations/c1/messages", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 422, json: { detail: "the run could not be linked" } })
      : route.fallback(),
  );
  await page.goto("/#/chat?matter=m1&c=c1");
  await page.getByLabel("Message").fill("Summarize the staffing decision");
  await page.getByRole("button", { name: "Send" }).click();
  await page.getByLabel("Document search").fill("staffing");
  await page.getByRole("button", { name: "Find" }).click();
  await page.getByRole("button", { name: "B-900010 (SYNTHETIC)" }).click();
  await page.getByRole("button", { name: "Summarize" }).dblclick();
  await expect(page.getByRole("link", { name: "Open the run" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Summarize" })).toBeDisabled();
  expect(started).toHaveLength(1);
});

test("a refused request still offers research, in case it was misread", async ({ page }) => {
  await mockApi(page, ATTORNEY);
  await capture(page, "POST", "/api/chat/route", () => ({
    intent: "unsupported",
    reason: "LexGraph does not draft, file or send documents.",
    options: ["research"],
  }));
  await page.goto("/#/chat?matter=m1&c=c1");
  await page.getByLabel("Message").fill("File this protest");
  await page.getByRole("button", { name: "Send" }).click();
  await page.getByRole("button", { name: "Research question" }).click();
  await expect(page.getByRole("button", { name: "Start research" })).toBeVisible();
});

test("a conversation from another matter is not opened under this one", async ({ page }) => {
  await mockApi(page, ATTORNEY);
  await page.goto("/#/chat?matter=m1&c=elsewhere");
  await expect(page.getByRole("alert")).toContainText("not in the chosen matter");
  await expect(page.getByLabel("Message")).toHaveCount(0);
});

test("a rejected summary is withheld from the reader", async ({ page }) => {
  await mockApi(page, ATTORNEY);
  await page.route("**/api/matters/m1/summaries**", (route) =>
    route.fulfill({
      json: {
        run_id: "r2",
        run_status: "rejected",
        review_status: "rejected",
        created_at: "2026-12-08T10:00:00Z",
        report: SUMMARY,
      },
    }),
  );
  await page.goto(`/#/reader/${encodeURIComponent(VERSION)}?matter=m1`);
  await expect(page.getByTestId("summary-banner")).toContainText("rejected on attorney review");
  await expect(page.getByTestId("aside-summary")).toHaveCount(0);
  await expect(page.locator(`[id="${PARA}"]`)).toContainText("The agency relied on FAR 9.505.");
});
