// MOCKED API (see mock.ts): UI behaviour only, not live end-to-end validation.
import { expect, test, type Page } from "@playwright/test";
import { ATTORNEY, PARA, VERSION, mockApi } from "./mock";

const ADMIN = { ...ATTORNEY, role: "admin", permissions: ["view_matter", "view_audit"] };
const entry = (id: number, action: string) => ({
  audit_id: id,
  actor_id: id % 2 ? "u1" : null,
  action,
  target: "GET /api/matters/x/runs",
  detail: { reason: "AuthorizationError: matter not found" },
  correlation_id: `req-${String(id)}`,
  created_at: "2026-12-13T10:00:00Z",
});

async function mockAudit(page: Page, requests: string[]) {
  await page.route("**/api/admin/audit?*", async (route) => {
    const params = new URL(route.request().url()).searchParams;
    requests.push(params.toString());
    const first = Number(params.get("before") ?? 151) - 1;
    const action = params.get("action") ?? "workflow.start";
    const rows = Array.from({ length: Math.min(first, 100) }, (_, i) => entry(first - i, action));
    await route.fulfill({ json: rows });
  });
  await page.route("**/api/admin/audit/limited-denials", (route) =>
    route.fulfill({
      json: [
        {
          actor_id: "u7",
          window_start: "2026-12-13T10:00:00Z",
          denials: 55,
          not_itemized: 25,
        },
      ],
    }),
  );
}

test("an administrator pages and filters the audit log and sees counted refusals", async ({
  page,
}) => {
  const requests: string[] = [];
  await mockApi(page, ADMIN);
  await mockAudit(page, requests);
  await page.goto("/");
  await page.getByRole("link", { name: "Audit" }).click();
  await expect(page.getByText("55 refusals, 25 of them not listed below")).toBeVisible();
  await expect(page.getByTestId("audit-entry")).toHaveCount(100);
  await page.getByRole("button", { name: "Older" }).click();
  await expect(page.getByTestId("audit-entry")).toHaveCount(50);
  await expect(page.getByRole("button", { name: "Older" })).toHaveCount(0);
  await page.getByRole("button", { name: "Newer" }).click();
  await expect(page.getByTestId("audit-entry")).toHaveCount(100);
  await page.getByRole("button", { name: "Older" }).click();
  await page.getByLabel("Action").selectOption("security.denied"); // back to the first page
  await expect(page.getByTestId("audit-entry").first()).toContainText("security.denied");
  expect(requests.at(1)).toBe("limit=100&before=51");
  expect(requests.at(-1)).toBe("limit=100&action=security.denied");
});

test("the audit log is not offered without the permission", async ({ page }) => {
  await mockApi(page, ATTORNEY);
  await page.goto("/#/audit");
  await expect(page.getByRole("heading", { name: "Welcome" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Audit" })).toHaveCount(0);
});

/** Visible text whose contrast with its background is below WCAG 2.1 AA. Disabled controls
 * are exempt. Runs in the page; a canvas turns any CSS colour into sRGB. */
function lowContrast(): string[] {
  const context = document.createElement("canvas").getContext("2d", {
    willReadFrequently: true,
  }) as CanvasRenderingContext2D;
  const rgba = (css: string): number[] => {
    context.clearRect(0, 0, 1, 1);
    context.fillStyle = css;
    context.fillRect(0, 0, 1, 1);
    const [r = 0, g = 0, b = 0, a = 0] = context.getImageData(0, 0, 1, 1).data;
    return [r, g, b, a / 255];
  };
  const over = (top: number[], below: number[]): number[] => {
    const a = top[3] ?? 1;
    return [0, 1, 2].map((i) => (top[i] ?? 0) * a + (below[i] ?? 0) * (1 - a)).concat(1);
  };
  const background = (element: Element | null): number[] => {
    if (!element) {
      const dark = document.documentElement.classList.contains("dark");
      return rgba(dark ? "#121212" : "#ffffff"); // the browser's canvas for color-scheme
    }
    const own = rgba(getComputedStyle(element).backgroundColor);
    return own[3] === 1 ? own : over(own, background(element.parentElement));
  };
  const luminance = (c: number[]): number => {
    const [r = 0, g = 0, b = 0] = c.slice(0, 3).map((v) => {
      const s = v / 255;
      return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const ratio = (element: Element): number => {
    const behind = background(element);
    const front = over(rgba(getComputedStyle(element).color), behind);
    const [hi = 0, lo = 0] = [luminance(front), luminance(behind)].sort((a, b) => b - a);
    return (hi + 0.05) / (lo + 0.05);
  };
  const required = (element: Element): number => {
    const style = getComputedStyle(element);
    const size = parseFloat(style.fontSize);
    return size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700) ? 3 : 4.5;
  };
  const ownText = (element: Element): string =>
    [...element.childNodes]
      .filter((n) => n.nodeType === Node.TEXT_NODE)
      .map((n) => n.textContent?.trim() ?? "")
      .join("");
  return [...document.querySelectorAll("body *")]
    .filter((e) => ownText(e) && e.checkVisibility() && !e.closest(":disabled"))
    .filter((e) => ratio(e) < required(e))
    .map((e) => `${ratio(e).toFixed(2)} "${ownText(e).slice(0, 40)}" .${e.className}`);
}

const PAGES: [string, string][] = [
  ["home", "/#/"],
  ["run", "/#/runs/r1"],
  ["summary run", "/#/runs/r2"],
  ["matter", "/#/matters/m1"],
  ["chat", "/#/chat?matter=m1&conversation=c1"],
  ["library", "/#/library"],
  ["reviews", "/#/reviews"],
  ["compare", `/#/compare?left=${encodeURIComponent(VERSION)}&right=x`],
  ["reader", `/#/reader/${encodeURIComponent(VERSION)}?p=${encodeURIComponent(PARA)}&matter=m1`],
  ["audit", "/#/audit"],
];

for (const theme of ["light", "dark"]) {
  for (const [name, url] of PAGES) {
    test(`${name} page text meets WCAG AA contrast in ${theme} mode`, async ({ page }) => {
      await page.addInitScript((value) => {
        window.localStorage.setItem("lexgraph.theme", value);
      }, theme);
      await mockApi(page, ADMIN);
      await mockAudit(page, []);
      await page.goto(url);
      await expect(page.getByRole("main")).not.toBeEmpty();
      await page.waitForLoadState("networkidle");
      expect(await page.evaluate(lowContrast)).toEqual([]);
    });
  }
}
