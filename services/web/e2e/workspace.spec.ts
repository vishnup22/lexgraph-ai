// MOCKED API (see mock.ts): UI behaviour only, not live end-to-end validation.
import { expect, test, type Page } from "@playwright/test";
import { PARA, ATTORNEY, RUN, GATE, mockApi } from "./mock";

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

/** Answers slowly, so that the second click of a double click arrives while the first waits. */
async function slow(page: Page, path: string) {
  await page.route(path, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 500));
    await route.fallback();
  });
}

test("a double click records one review", async ({ page }) => {
  const reviews: unknown[] = [];
  await mockApi(page, ATTORNEY, [], [], reviews);
  await slow(page, "**/api/reviews");
  await page.goto("/#/runs/r1");
  await page.getByLabel("Review comment").fill("Search again.");
  await page.getByRole("button", { name: "Request more research" }).dblclick();
  await expect(page.getByLabel("Review comment")).toHaveValue("");
  expect(reviews).toHaveLength(1);
});

test("a double click starts one run", async ({ page }) => {
  const started: unknown[] = [];
  await mockApi(page, ATTORNEY, [], started);
  await slow(page, "**/api/matters/m1/runs");
  await page.goto("/#/matters/m1");
  await page.getByLabel("Research question").fill("Must the evaluation be documented?");
  await page.getByRole("button", { name: "Start", exact: true }).dblclick();
  await expect(page).toHaveURL(/runs\/r1/);
  expect(started).toHaveLength(1);
});
