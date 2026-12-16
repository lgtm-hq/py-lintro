import { defineConfig } from '@playwright/test';
import { readFileSync } from 'node:fs';

const defaults = readFileSync(
  new URL('../../scripts/ci/site/defaults.env', import.meta.url),
  'utf8'
);
const base = process.env.ASTRO_BASE || defaults.match(/^ASTRO_BASE_DEFAULT=(.+)$/m)?.[1];
if (!base) throw new Error('Missing production site base');

export default defineConfig({
  testDir: './e2e',
  // Per platform: font rasterisation differs between macOS and Linux by more than the
  // visual spec's 1% budget, so one shared baseline cannot pass on both (#3591).
  // linux/ is the CI baseline (ubuntu-26.04 runner renders), darwin/ is for local runs.
  snapshotPathTemplate: '{testDir}/__screenshots__/{platform}/{projectName}/{arg}{ext}',
  fullyParallel: true,
  timeout: 60_000,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  workers: process.env.CI ? 2 : 4,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: `http://127.0.0.1:4321${base}`,
    reducedMotion: 'reduce',
    trace: 'retain-on-failure',
  },
  projects: [
    { name: 'mobile', use: { viewport: { width: 390, height: 844 } } },
    { name: 'desktop', use: { viewport: { width: 1280, height: 900 } } },
  ],
  webServer: {
    command: 'bun x astro preview --host 127.0.0.1 --port 4321',
    url: `http://127.0.0.1:4321${base}`,
    env: { ASTRO_BASE: base, ASTRO_PREVIEW_BACKGROUND: '0' },
    reuseExistingServer: !process.env.CI,
  },
});
