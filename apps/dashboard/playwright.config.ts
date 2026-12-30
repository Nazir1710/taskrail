import { defineConfig } from '@playwright/test'

// End-to-end tests run against a real deployment: by default the Compose stack of this
// repository. PLAYWRIGHT_CHANNEL=chrome uses an installed Chrome instead of Playwright's.
export default defineConfig({
  testDir: './e2e',
  testMatch: '*.spec.ts',
  // The tests share one deployment, and one of them stops parts of it.
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 20_000 },
  reporter: [['list']],
  use: {
    baseURL: process.env.DASHBOARD_URL ?? 'http://127.0.0.1:8080',
    channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    launchOptions: { executablePath: process.env.TASKRAIL_PLAYWRIGHT_EXECUTABLE },
    // For a public deployment tested with a certificate that no authority signed.
    ignoreHTTPSErrors: process.env.DASHBOARD_SELF_SIGNED === 'true',
    trace: 'retain-on-failure',
  },
})
