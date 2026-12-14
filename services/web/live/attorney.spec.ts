// LIVE, not mocked: see playwright.live.config.ts.
import { expect, test } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

test("an attorney signs in, searches, starts one run by double click and approves it", async ({
  page,
}) => {
  await page.goto("/");
  await page.getByLabel("Email").fill("attorney@smoke.example");
  await page.getByLabel("Password").fill(process.env.LEXGRAPH_LIVE_PASSWORD ?? "");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "attorney@smoke.example" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Audit" })).toHaveCount(0);

  await page.goto("/#/search");
  await page.getByLabel("Search the corpus").fill("evaluation documented");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.locator('a[href^="#/reader/"]').first()).toBeVisible();
  await expect(page.getByText("Degraded retrieval")).toHaveCount(0);
  await page.locator('a[href^="#/reader/"]').first().click();
  await expect(page.getByText("SYNTHETIC TEST DOCUMENT").first()).toBeVisible();

  await page.goto("/#/matters");
  await page.getByRole("link", { name: "Browser matter" }).click();
  const runs = page.locator('a[href^="#/runs/"]');
  await expect(runs.first()).toBeVisible();
  const before = await runs.count();
  const matter = page.url();
  await page.getByLabel("Research question").fill("Must the evaluation be documented?");
  await page.getByRole("button", { name: "Start", exact: true }).dblclick();
  await expect(page).toHaveURL(/#\/runs\//);
  const run = page.url();
  await page.goto(matter);
  await expect(runs).toHaveCount(before + 1);

  await page.goto(run);
  await expect(page.getByText("Attorney review required")).toBeVisible({ timeout: 60_000 });
  await page.getByLabel("Decision rationale").fill("Reviewed against the cited passages.");
  await page.getByRole("button", { name: "Approve", exact: true }).first().click();
  await expect(page.getByText("Attorney review required")).toHaveCount(0);
  await expect(page.getByText("completed", { exact: true }).first()).toBeVisible();
});
