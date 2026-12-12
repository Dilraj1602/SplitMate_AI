import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests/llm',
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  reporter: 'list',
  timeout: 240_000,
  expect: {
    timeout: 15_000,
  },
})
