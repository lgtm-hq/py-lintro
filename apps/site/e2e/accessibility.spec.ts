import { expect, test, type Locator, type Page } from '@playwright/test';
import { flavors } from '@lgtm-hq/turbo-themes/tokens';
import { SitePage } from './site-page';
import { readFileSync } from 'node:fs';

const product: { tools: unknown[] } = JSON.parse(
  readFileSync(new URL('../src/generated/product-snapshot.json', import.meta.url), 'utf8')
);

const samples = ['github-light', 'catppuccin-mocha', 'catppuccin-latte', 'dracula'];
const routes = [
  '',
  'docs/',
  'docs/start/getting-started/',
  'docs/guides/configuration/',
  'docs/tools/',
  'docs/tools/pip-audit/',
  'docs/guides/configuration/tools/bandit/',
  'docs/reference/cli/',
  'ai/',
  'mcp/',
  'compare/',
  'config-builder/',
];

for (const theme of flavors.filter(({ id }) => samples.includes(id))) {
  for (const route of routes) {
    test(`${theme.id}: ${route || 'homepage'} meets WCAG AA`, async ({ page }) => {
      const site = new SitePage(page);
      await site.open(route);
      await site.selectTheme(theme.label, theme.id);
      await site.assertAccessible();
    });
  }

  test(`${theme.id}: keyboard controls, menus, search and simulator`, async ({
    page,
  }, testInfo) => {
    const site = new SitePage(page);
    await site.open();
    await site.selectTheme(theme.label, theme.id);
    await site.themeTrigger.press('Enter');
    await page.keyboard.press('ArrowDown');
    await expect(page.locator(':focus')).toHaveAttribute('role', 'option');
    await page.keyboard.press('Escape');
    await expect(site.themeTrigger).toBeFocused();
    if (testInfo.project.name === 'mobile') {
      const menu = page.getByLabel('Navigation menu');
      await menu.click();
      await site.assertAccessible();
      await page
        .getByRole('navigation', { name: 'Mobile navigation' })
        .getByRole('link', { name: 'Tools', exact: true })
        .click();
      await expect(page.getByRole('navigation', { name: 'Mobile navigation' })).toBeHidden();
      await expect(page).toHaveURL(/#tools$/);
      await menu.click();
      await menu.press('Escape');
      await expect(menu).toBeFocused();
    }
    await page.getByRole('tab', { name: 'Check', exact: true }).focus();
    for (const name of ['Format', 'Watch', 'Review', 'MCP', 'Check']) {
      await page.keyboard.press('ArrowRight');
      await expect(
        page.getByRole('tablist', { name: 'Commands' }).getByRole('tab', { name, exact: true })
      ).toHaveAttribute('aria-selected', 'true');
      await site.assertAccessible();
    }
    await page.getByRole('searchbox', { name: 'Search tools' }).fill('pytest');
    await page.getByRole('option', { name: /pytest/ }).click();
    await expect(page.locator('#detail-command')).toHaveText('lintro test');
    await site.search('configuration');
    await site.assertAccessible();
    await page.keyboard.press('Escape');
    await expect(site.searchTrigger).toBeFocused();
  });

  test(`${theme.id}: config builder updates YAML and gates AI settings`, async ({ page }) => {
    const site = new SitePage(page);
    await site.open('config-builder/');
    await site.selectTheme(theme.label, theme.id);
    await page.getByLabel('Shared line length', { exact: true }).fill('100');
    await expect(page.getByLabel('Generated YAML')).toContainText('line_length: 100');
    await page.getByRole('checkbox', { name: /Enable AI/ }).check();
    await expect(page.getByRole('combobox', { name: /Provider/ })).toBeEnabled();
    await page.getByRole('spinbutton', { name: 'API cost cap, USD' }).fill('');
    const copy = page.getByRole('button', { name: 'Copy YAML', exact: true });
    await expect(copy).toBeDisabled();
    await page.getByRole('combobox', { name: 'Transport', exact: true }).selectOption('cli');
    await expect(copy).toBeEnabled();
    await expect(page.getByLabel('Generated YAML')).toContainText('transport: cli');
    await expect(page.getByLabel('Generated YAML')).not.toContainText('max_cost_usd');
    await page.getByRole('checkbox', { name: /Enable AI/ }).uncheck();
    await expect(copy).toBeEnabled();
    await expect(page.getByLabel('Generated YAML')).toContainText('enabled: false');
    await site.assertAccessible();
    await page.getByRole('button', { name: /Reset/ }).click();
    await expect(page.getByRole('combobox', { name: /Provider/ })).toBeDisabled();
  });
}

for (const theme of flavors) {
  test(`exported flavor ${theme.id} renders accessible homepage`, async ({ page }) => {
    const site = new SitePage(page);
    await site.open();
    await site.selectTheme(theme.label, theme.id);
    await site.assertAccessible();
  });
}

test('retired links keep fragments and all loaded assets use the Pages base', async ({
  page,
  baseURL,
}) => {
  const failed: string[] = [];
  page.on('response', (response) => {
    if (response.status() >= 400) failed.push(response.url());
  });
  const site = new SitePage(page);
  await site.open('docs/getting-started/getting-started/#installation');
  await expect(page).toHaveURL(/\/docs\/start\/getting-started\/installation\/#installation$/);
  await site.search('ruff');
  expect(failed).toEqual([]);
  const urls = await page
    .locator('link[rel="stylesheet"], script[src]')
    .evaluateAll((elements) =>
      elements.map((element) => element.getAttribute('href') || element.getAttribute('src'))
    );
  for (const url of urls) expect(url?.startsWith(new URL(baseURL!).pathname)).toBe(true);
});

test('skip link, focus indication and reduced motion support keyboard reading', async ({
  page,
}) => {
  const site = new SitePage(page);
  await site.open();
  await page.keyboard.press('Tab');
  const skip = page.getByRole('link', { name: 'Skip to content' });
  await expect(skip).toBeFocused();
  await expect(skip).toBeInViewport();
  await skip.press('Enter');
  await expect(page.getByRole('main')).toBeFocused();
  await site.themeTrigger.focus();
  const focus = await site.themeTrigger.evaluate((element) => {
    const style = getComputedStyle(element);
    return { width: parseFloat(style.outlineWidth), style: style.outlineStyle };
  });
  expect(focus.width).toBeGreaterThanOrEqual(2);
  expect(focus.style).not.toBe('none');
  const motion = await page.evaluate(() => ({
    reduced: matchMedia('(prefers-reduced-motion: reduce)').matches,
    animations: document.getAnimations().filter((animation) => animation.playState === 'running')
      .length,
  }));
  expect(motion.reduced).toBe(true);
  expect(motion.animations).toBe(0);
});

test('social preview image is served and the contents rail follows its layout breakpoint', async ({
  page,
}) => {
  const site = new SitePage(page);
  await site.open('docs/start/getting-started/installation/');
  await expect(page.locator('meta[property="og:image:alt"]')).toHaveAttribute(
    'content',
    `Lintro — One CLI for ${product.tools.length} linters, formatters, and type checkers`
  );
  const image = await page.locator('meta[property="og:image"]').getAttribute('content');
  const response = await page.request.get(new URL(image!).pathname);
  expect(response.ok()).toBe(true);
  expect(response.headers()['content-type']).toContain('image/png');
  await page.setViewportSize({ width: 1140, height: 900 });
  await expect(page.locator('.docs-toc')).toBeHidden();
  await page.setViewportSize({ width: 1280, height: 900 });
  await expect(page.locator('.docs-toc')).toBeVisible();
});

for (const { route, fragment, destination } of [
  {
    route: 'docs/ai/ai-features/',
    fragment: 'providers',
    destination: 'docs/ai/ai-features/providers/',
  },
  {
    route: 'docs/start/getting-started/',
    fragment: 'installation',
    destination: 'docs/start/getting-started/installation/',
  },
  {
    route: 'docs/usage/configuration/',
    fragment: 'bandit-configuration',
    destination: 'docs/guides/configuration/tools/bandit/',
  },
]) {
  test(`saved fragments on ${route} ignore prototype keys and preserve valid bookmarks`, async ({
    page,
    baseURL,
  }) => {
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    const site = new SitePage(page);
    await site.open(`${route}?from=bookmark#constructor`);
    for (const hash of ['constructor', 'toString', '__proto__', '%E0%A4%A']) {
      await page.evaluate((value) => {
        location.hash = value;
      }, hash);
      await expect(page).toHaveURL(`${baseURL}${route}?from=bookmark#${hash}`);
    }
    await page.evaluate((value) => {
      location.hash = value;
    }, fragment);
    await expect(page).toHaveURL(`${baseURL}${destination}?from=bookmark#${fragment}`);
    await expect(page.locator(`[id="${fragment}"]`)).toBeVisible();
    expect(errors).toEqual([]);
  });
}

test('404 page answers 404 and offers accessible recovery links', async ({ page }) => {
  const response = await page.goto('this-page-does-not-exist/');
  expect(response?.status()).toBe(404);
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  const recovery = page.getByRole('navigation', { name: 'Recovery links' });
  for (const name of ['Documentation', 'Getting started', 'Tools', 'Home']) {
    await expect(recovery.getByRole('link', { name, exact: true })).toBeVisible();
  }
  const site = new SitePage(page);
  await site.assertAccessible();
});

test.describe('forced colors (Windows High Contrast)', () => {
  test.use({ colorScheme: 'dark' });

  for (const route of [
    '',
    'docs/start/getting-started/',
    'docs/guides/configuration/tools/bandit/',
    'docs/tools/',
  ]) {
    test(`${route || 'homepage'} keeps structure, focus and active state without author colors`, async ({
      page,
    }, testInfo) => {
      await page.emulateMedia({ forcedColors: 'active', reducedMotion: 'reduce' });
      const site = new SitePage(page);
      await site.open(route);
      expect(await page.evaluate(() => matchMedia('(forced-colors: active)').matches)).toBe(true);
      // The OS palette owns every color pair here, so contrast is not the site's to fail.
      await site.assertAccessible({ disableRules: ['color-contrast'] });

      await site.themeTrigger.focus();
      const focus = await site.themeTrigger.evaluate((element) => {
        const style = getComputedStyle(element);
        return { width: parseFloat(style.outlineWidth), style: style.outlineStyle };
      });
      expect(focus.width).toBeGreaterThanOrEqual(2);
      expect(focus.style).not.toBe('none');

      if (route === '') {
        const tab = page
          .getByRole('tablist', { name: 'Commands' })
          .getByRole('tab', { selected: true });
        expect(
          await tab.evaluate((element) => getComputedStyle(element).textDecorationLine)
        ).toContain('underline');
      }
      if (route.startsWith('docs/') && testInfo.project.name === 'desktop') {
        const current = page.locator('.header-nav .nav-link[aria-current="page"]');
        await expect(current).toHaveCount(1);
        expect(
          await current.evaluate((element) => getComputedStyle(element).textDecorationLine)
        ).toContain('underline');
      }
    });
  }
});

/** The pixels of a control plus room for an outer focus ring. */
async function ringArea(page: Page, control: Locator): Promise<Buffer> {
  const box = (await control.boundingBox())!;
  const pad = 10;
  return page.screenshot({
    clip: {
      x: Math.max(0, box.x - pad),
      y: Math.max(0, box.y - pad),
      width: box.width + pad * 2,
      height: box.height + pad * 2,
    },
    animations: 'disabled',
  });
}

/**
 * Focus must change what a selected control looks like (WCAG 2.4.7): its forced-colors
 * selection marker must not be the same outline the focus ring draws.
 */
async function expectFocusVisibleOnSelected(page: Page, control: Locator): Promise<void> {
  const unfocused = await ringArea(page, control);
  const idle = await control.evaluate((element) => {
    const style = getComputedStyle(element);
    return { outline: style.outlineStyle, decoration: style.textDecorationLine };
  });
  expect(idle.outline, 'selection is not drawn as an outline').toBe('none');
  expect(idle.decoration, 'selection stays visible without focus').toContain('underline');

  await control.focus();
  expect(await control.evaluate((element) => element.matches(':focus-visible'))).toBe(true);
  const ring = await control.evaluate((element) => {
    const style = getComputedStyle(element);
    return { style: style.outlineStyle, width: parseFloat(style.outlineWidth) };
  });
  expect(ring.style).not.toBe('none');
  expect(ring.width).toBeGreaterThanOrEqual(2);
  expect((await ringArea(page, control)).equals(unfocused), 'focus changes the pixels').toBe(false);
}

test.describe('forced colors: focus stays visible on selected controls', () => {
  test.beforeEach(async ({ page }) => {
    await page.emulateMedia({ forcedColors: 'active', reducedMotion: 'reduce' });
  });

  test('pressed install button and selected Workbench tab', async ({ page }) => {
    const site = new SitePage(page);
    await site.open();
    const pressed = page
      .getByRole('group', { name: 'Install method' })
      .getByRole('button', { pressed: true });
    await pressed.scrollIntoViewIfNeeded();
    await expectFocusVisibleOnSelected(page, pressed);
    // Focus moving off leaves the selection marker and drops the ring.
    await page.keyboard.press('Tab');
    await expect(pressed).not.toBeFocused();
    expect(await pressed.evaluate((element) => getComputedStyle(element).outlineStyle)).toBe(
      'none'
    );

    const tab = page
      .getByRole('tablist', { name: 'Commands' })
      .getByRole('tab', { selected: true });
    await tab.scrollIntoViewIfNeeded();
    await expectFocusVisibleOnSelected(page, tab);
  });

  test('selected theme option in the listbox', async ({ page }) => {
    const site = new SitePage(page);
    await site.open();
    await site.themeTrigger.focus();
    await site.themeTrigger.press('Enter');
    const listbox = page.getByRole('listbox', { name: 'Themes' });
    const selected = listbox.getByRole('option', { selected: true });
    await expect(selected).toHaveCount(1);
    await page.keyboard.press('ArrowDown');
    await expect(selected).not.toBeFocused();
    await expectFocusVisibleOnSelected(page, selected);
    await page.keyboard.press('ArrowDown');
    await expect(selected).not.toBeFocused();
    expect(await selected.evaluate((element) => getComputedStyle(element).outlineStyle)).toBe(
      'none'
    );
  });
});

test('search names itself the same on every platform', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'desktop', 'The shortcut hint only shows on desktop');
  // macOS runs take the Linux path too: the hint reads Ctrl K there.
  await page.addInitScript(() => {
    Object.defineProperty(Navigator.prototype, 'platform', { get: () => 'Linux x86_64' });
  });
  const site = new SitePage(page);
  await site.open();
  await expect(page.locator('#search-shortcut')).toHaveText('Ctrl K');
  await expect(site.searchTrigger).toHaveAccessibleName('Search');
  await expect(site.searchTrigger).toHaveAttribute('aria-keyshortcuts', 'Control+K Meta+K');
  await expect(page.locator('#search-shortcut')).toHaveAttribute('aria-hidden', 'true');
  await site.assertAccessible();
});

test('without JavaScript, narrow docs pages keep the page list instead of the selector', async ({
  browser,
}) => {
  const context = await browser.newContext({
    javaScriptEnabled: false,
    viewport: { width: 390, height: 844 },
    baseURL: test.info().project.use.baseURL,
  });
  const page = await context.newPage();
  await page.goto('docs/start/getting-started/installation/');
  await expect(page.locator('.docs-mobile-nav')).toBeHidden();
  const sidebar = page.locator('.docs-sidebar');
  await expect(sidebar).toBeVisible();
  await expect(sidebar.getByRole('link').first()).toBeVisible();
  await context.close();
});
