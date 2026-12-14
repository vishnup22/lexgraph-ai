import { defineConfig } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> };

// LIVE: the built UI against the real API of the throwaway smoke stack (MOCK model, SYNTHETIC
// documents). Started by services/api/tests/smoke_local.py, which sets both variables.
export default defineConfig({
  testDir: "live",
  workers: 1,
  timeout: 120_000,
  use: { baseURL: process.env.LEXGRAPH_LIVE_URL ?? "" },
});
