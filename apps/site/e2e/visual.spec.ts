import { expect, test } from '@playwright/test';
import { SitePage } from './site-page';

const CANONICAL_ROUTES = [
  { name: 'home', path: '' },
  { name: 'docs', path: 'docs/start/getting-started/installation/' },
  { name: 'tools', path: 'docs/tools/' },
  { name: 'config-builder', path: 'config-builder/' },
] as const;

const PALETTES = [
  { id: 'github-light', label: 'GitHub Light' },
  { id: 'catppuccin-mocha', label: 'Catppuccin Mocha' },
] as const;

for (const palette of PALETTES) {
  for (const route of CANONICAL_ROUTES) {
    test(`visual snapshot: ${route.name} (${palette.id})`, async ({ page }) => {
      await page.addInitScript((themeId) => {
        localStorage.setItem('turbo-theme', themeId);
      }, palette.id);

      const site = new SitePage(page);
      await site.open(route.path);
      await expect(site.root).toHaveAttribute('data-theme', palette.id);

      // Stabilize fonts, scroll position, and any paused animations before capture.
      await page.evaluate(async () => {
        window.scrollTo(0, 0);
        await document.fonts.ready;
      });
      // Wait for theme stylesheet paint settlement.
      await page.waitForTimeout(100);

      await expect(page).toHaveScreenshot(`${route.name}-${palette.id}.png`, {
        animations: 'disabled',
        maxDiffPixelRatio: 0.01,
      });
    });
  }
}
