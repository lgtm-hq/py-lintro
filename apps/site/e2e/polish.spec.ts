import { expect, test } from '@playwright/test';
import { SitePage } from './site-page';

test.describe('Workbench site polish contracts (#3591)', () => {
  test('bundles static TurboThemes base CSS as 1 bundle + 1 active flavor without light flash', async ({
    page,
  }) => {
    const requestedCss: string[] = [];
    page.on('request', (request) => {
      if (request.url().includes('/assets/css/')) requestedCss.push(request.url());
    });

    // Seed a saved dark theme before navigation to verify zero github-light request/flash.
    await page.addInitScript(() => {
      localStorage.setItem('turbo-theme', 'catppuccin-mocha');
    });

    const site = new SitePage(page);
    await site.open();

    await expect(site.root).toHaveAttribute('data-theme', 'catppuccin-mocha');
    expect(requestedCss.some((url) => url.endsWith('/assets/css/turbo-bundle.css'))).toBe(true);
    expect(
      requestedCss.some((url) => url.endsWith('/assets/css/themes/catppuccin-mocha.css'))
    ).toBe(true);
    expect(requestedCss.some((url) => url.includes('turbo-core.css'))).toBe(false);
    expect(requestedCss.some((url) => url.includes('turbo-base.css'))).toBe(false);
    expect(requestedCss.some((url) => url.includes('turbo-syntax.css'))).toBe(false);
    expect(requestedCss.some((url) => url.includes('turbo-components.css'))).toBe(false);
    expect(requestedCss.some((url) => url.endsWith('/assets/css/themes/github-light.css'))).toBe(
      false
    );
    expect(requestedCss).toHaveLength(2);
  });

  test('saved dark theme paints its own canvas before the flavor stylesheet arrives', async ({
    page,
  }) => {
    await page.addInitScript(() => {
      localStorage.setItem('turbo-theme', 'catppuccin-mocha');
    });
    // Hold the flavor stylesheet so the page can only use what the head script inlined.
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route('**/assets/css/themes/catppuccin-mocha.css', async (route) => {
      await held;
      await route.continue();
    });

    await page.goto('', { waitUntil: 'commit' });
    // Interval polling: requestAnimationFrame does not fire while rendering is blocked.
    await page.waitForFunction(
      () => document.getElementById('turbo-critical-colors') !== null,
      undefined,
      { polling: 50 }
    );
    const early = await page.evaluate(() => ({
      background: getComputedStyle(document.documentElement).backgroundColor,
      scheme: getComputedStyle(document.documentElement).colorScheme,
      blocking: document.getElementById('turbo-theme-css')?.getAttribute('blocking'),
    }));
    // catppuccin-mocha background.base is #1e1e2e.
    expect(early.background).toBe('rgb(30, 30, 46)');
    expect(early.scheme).toBe('dark');
    expect(early.blocking).toBe('render');

    release();
    await expect(page.locator('#turbo-critical-colors')).toHaveCount(0);
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'catppuccin-mocha');
  });

  test('a failed saved flavor can be retried and a replacement clears the inline colors', async ({
    page,
  }) => {
    await page.addInitScript(() => {
      localStorage.setItem('turbo-theme', 'catppuccin-mocha');
    });
    let mochaRequests = 0;
    await page.route('**/assets/css/themes/catppuccin-mocha.css', async (route) => {
      mochaRequests += 1;
      if (mochaRequests === 1) await route.abort();
      else await route.continue();
    });

    const site = new SitePage(page);
    await site.open();
    // The dead link is gone; the inline colors keep the page readable meanwhile.
    await expect(page.locator('#turbo-theme-css')).toHaveCount(0);
    await expect(page.locator('#turbo-critical-colors')).toHaveCount(1);

    // Choosing the same theme again requests it afresh.
    await site.selectTheme('Catppuccin Mocha', 'catppuccin-mocha');
    expect(mochaRequests).toBe(2);
    await expect(page.locator('#turbo-theme-css')).toHaveAttribute(
      'href',
      /catppuccin-mocha\.css$/
    );
    await expect(page.locator('#turbo-critical-colors')).toHaveCount(0);
  });

  test('switching away from a failed saved flavor drops its inline colors', async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem('turbo-theme', 'catppuccin-mocha');
    });
    await page.route('**/assets/css/themes/catppuccin-mocha.css', (route) => route.abort());

    const site = new SitePage(page);
    await site.open();
    await expect(page.locator('#turbo-critical-colors')).toHaveCount(1);
    await site.selectTheme('GitHub Light', 'github-light');
    await expect(page.locator('#turbo-critical-colors')).toHaveCount(0);
    expect(
      await page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor)
    ).not.toBe('rgb(30, 30, 46)');
  });

  test('each nav marks one current route: Docs on desktop, Plugins in the mobile menu', async ({
    page,
  }, testInfo) => {
    const site = new SitePage(page);
    await site.open('docs/contribute/plugins/');
    if (testInfo.project.name === 'desktop') {
      const current = page.locator('.header-nav [aria-current="page"]');
      await expect(current).toHaveCount(1);
      await expect(current).toHaveText('Docs');
      return;
    }
    await page.getByLabel('Navigation menu').click();
    const mobile = page.getByRole('navigation', { name: 'Mobile navigation' });
    const current = mobile.locator('[aria-current="page"]');
    await expect(current).toHaveCount(1);
    await expect(current).toHaveText('Plugins');
  });

  test('theme trigger is a disclosure for its panel', async ({ page }) => {
    const site = new SitePage(page);
    await site.open();
    await expect(site.themeTrigger).not.toHaveAttribute('aria-haspopup', /.*/);
    await expect(site.themeTrigger).toHaveAttribute('aria-controls', 'theme-picker-panel');
    await expect(site.themeTrigger).toHaveAttribute('aria-expanded', 'false');
    await site.themeTrigger.click();
    await expect(site.themeTrigger).toHaveAttribute('aria-expanded', 'true');
    await expect(page.getByRole('listbox', { name: 'Themes' })).toBeVisible();
  });

  test('desktop header has 6 links, aria-current, untruncated dark theme label, and search chrome', async ({
    page,
  }, testInfo) => {
    test.skip(testInfo.project.name !== 'desktop', 'Desktop header assertions');
    const site = new SitePage(page);
    await site.open('ai/');
    await site.selectTheme('Catppuccin Mocha', 'catppuccin-mocha');

    const navLinks = page.locator('.header-nav .nav-link');
    await expect(navLinks).toHaveCount(6);
    await expect(page.locator('.header-nav .nav-link[aria-current="page"]')).toHaveText('AI');

    // Default dark theme label does not truncate at 1280px.
    const labelMetrics = await page.locator('#theme-picker-label').evaluate((el) => ({
      text: el.textContent?.trim() ?? '',
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }));
    expect(labelMetrics.text).toBe('Catppuccin Mocha');
    expect(labelMetrics.scrollWidth).toBeLessThanOrEqual(labelMetrics.clientWidth + 1);

    // Desktop search trigger shows visible label and shortcut hint.
    await expect(page.locator('.search-trigger .search-word')).toBeVisible();
    await expect(page.locator('.search-trigger kbd')).toBeVisible();
  });

  test('theme picker lazy-builds vendor groups on first open and hosts global Plain code toggle', async ({
    page,
  }) => {
    const site = new SitePage(page);
    await site.open('docs/start/getting-started/installation/');

    // No per-code-block Plain code buttons inside prose toolbars.
    await expect(page.locator('.prose-code-shell .code-view-toggle')).toHaveCount(0);

    // Vendor groups are not inlined into initial SSR DOM.
    await expect(page.locator('#theme-picker-listbox [role="group"]')).toHaveCount(0);
    await expect(page.locator('#theme-picker-listbox [aria-selected="true"]')).toHaveCount(1);

    await site.themeTrigger.click();
    const groupsCount = await page.locator('#theme-picker-listbox [role="group"]').count();
    expect(groupsCount).toBeGreaterThanOrEqual(8);
    await expect(page.locator('#theme-picker-listbox [aria-selected="true"]')).toHaveCount(1);

    // Toggle global Plain code preference from the display menu.
    const plainToggle = page.locator('#global-plain-code-toggle');
    await expect(plainToggle).toBeVisible();
    await plainToggle.click();
    await expect(site.root).toHaveAttribute('data-code-view', 'plain');
    await expect(plainToggle).toHaveAttribute('aria-pressed', 'true');
  });

  test('homepage hierarchy, Run check above 1280x800 fold, and Comparison has no Not assessed', async ({
    page,
  }, testInfo) => {
    test.skip(testInfo.project.name !== 'desktop', 'Desktop homepage layout assertions');
    await page.setViewportSize({ width: 1280, height: 800 });
    const site = new SitePage(page);
    await site.open();

    // H1 strictly larger than section H2s.
    const sizes = await page.evaluate(() => {
      const h1 = document.querySelector('h1');
      const h2 = document.querySelector('.section-header h2');
      return {
        h1: h1 ? parseFloat(getComputedStyle(h1).fontSize) : 0,
        h2: h2 ? parseFloat(getComputedStyle(h2).fontSize) : 0,
      };
    });
    expect(sizes.h1).toBeGreaterThan(sizes.h2);

    // Run check fits above the 1280x800 fold.
    const runBox = await page.locator('#check-run').boundingBox();
    expect(runBox).not.toBeNull();
    expect(runBox!.y + runBox!.height).toBeLessThanOrEqual(800);

    // HealthScore concept dial removed and Comparison has no "Not assessed" cells.
    await expect(page.locator('#health')).toHaveCount(0);
    await expect(page.locator('#comparison')).not.toContainText('Not assessed');
  });

  test('mobile homepage shows primary CTA above fold and single-row Workbench tabs', async ({
    page,
  }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile', 'Mobile homepage layout assertions');
    const site = new SitePage(page);
    await site.open();

    const cta = page.locator('.compact-intro-cta a.btn-primary');
    await expect(cta).toBeVisible();
    const ctaBox = await cta.boundingBox();
    expect(ctaBox).not.toBeNull();
    expect(ctaBox!.y + ctaBox!.height).toBeLessThanOrEqual(844);

    // All 5 Workbench tabs stay on one horizontal row.
    const tabTops = await page
      .locator('.bench-tabs .bench-tab')
      .evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().top)));
    expect(tabTops).toHaveLength(5);
    expect(Math.max(...tabTops) - Math.min(...tabTops)).toBeLessThanOrEqual(2);
  });

  test('mobile docs chrome hides on scroll down, reveals on scroll up, and respects focus', async ({
    page,
  }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile', 'Mobile scroll-reactive chrome assertions');
    const site = new SitePage(page);
    await site.open('docs/start/getting-started/installation/');

    await expect(site.root).not.toHaveClass(/chrome-hidden/);

    // Scroll down past threshold -> header & tabs hide.
    await page.evaluate(() => window.scrollTo(0, 320));
    await expect(site.root).toHaveClass(/chrome-hidden/);

    // Focusing skip-link or header control reveals chrome immediately.
    await page.locator('.skip-link').focus();
    await expect(site.root).not.toHaveClass(/chrome-hidden/);

    // Scroll down again from body -> hides, then scroll up -> reveals.
    await page.locator('main').focus();
    await page.evaluate(() => window.scrollTo(0, 480));
    await expect(site.root).toHaveClass(/chrome-hidden/);

    await page.evaluate(() => window.scrollTo(0, 380));
    await expect(site.root).not.toHaveClass(/chrome-hidden/);
  });

  test('desktop Start sidebar flattens single-item groups without accordions', async ({
    page,
  }, testInfo) => {
    test.skip(testInfo.project.name !== 'desktop', 'Desktop sidebar assertions');
    const site = new SitePage(page);
    await site.open('docs/start/overview/');

    const singleItemAccordions = await page
      .locator('.docs-sidebar details.docs-sidebar-group')
      .evaluateAll((els) => els.filter((el) => el.querySelectorAll('a').length <= 1).length);
    expect(singleItemAccordions).toBe(0);
    await expect(page.locator('.docs-sidebar .docs-sidebar-group--flat')).toHaveCount(2);
  });
});
