import { defineConfig } from "@playwright/test";

// E2E tests run the built UI against MOCKED API routes (page.route). They verify UI
// behaviour only; live end-to-end validation needs the API, datastores and models.
export default defineConfig({
  testDir: "e2e",
  use: { baseURL: "http://127.0.0.1:4173" },
  webServer: {
    command: "pnpm exec vite preview --host 127.0.0.1 --port 4173 --strictPort",
    url: "http://127.0.0.1:4173",
    reuseExistingServer: false,
  },
});
