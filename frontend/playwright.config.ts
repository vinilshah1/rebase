import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/*.pw.ts',
  timeout: 45_000,
  workers: 1,
  use: {
    baseURL: process.env.REBASE_BROWSER_ORIGIN ?? 'https://localhost:8044',
    ignoreHTTPSErrors: true,
    viewport: { width: 1440, height: 900 },
  },
})
