import AxeBuilder from '@axe-core/playwright';
import { expect, type Page } from '@playwright/test';

/** Shared controls and assertions for the static production site. */
export class SitePage {
  readonly root;
  readonly themeTrigger;
  readonly searchTrigger;
  readonly searchDialog;
  readonly searchInput;

  constructor(readonly page: Page) {
    this.root = page.locator('html');
    this.themeTrigger = page.getByRole('button', { name: /Select theme/ });
    this.searchTrigger = page.getByRole('button', { name: 'Search', exact: true });
    this.searchDialog = page.getByRole('dialog');
    this.searchInput = this.searchDialog.getByRole('textbox', { name: 'Search', exact: true });
  }

  async open(path = ''): Promise<void> {
    await this.page.goto(path);
    await this.page.evaluate(() => document.fonts.ready);
    await expect(this.page.getByRole('main')).toBeVisible();
  }

  async selectTheme(label: string, id: string): Promise<void> {
    await this.themeTrigger.click();
    await this.page.getByRole('option', { name: label, exact: true }).click();
    await expect(this.root).toHaveAttribute('data-theme', id);
    await expect(this.themeTrigger).toBeFocused();
  }

  /**
   * Run axe WCAG 2.2 AA plus best-practice rules and check for horizontal overflow.
   * `disableRules` exists for forced-colors runs only, where the OS palette, not the
   * site, sets every color pair, so axe's color-contrast rule does not apply.
   */
  async assertAccessible({ disableRules = [] }: { disableRules?: string[] } = {}): Promise<void> {
    const result = await new AxeBuilder({ page: this.page })
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'])
      .disableRules(disableRules)
      .analyze();
    expect(result.violations).toEqual([]);
    const overflow = await this.page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth
    );
    expect(overflow, 'Page content fits the viewport').toBe(false);
  }

  async search(term: string): Promise<void> {
    await this.searchTrigger.click();
    await expect(this.searchInput).toBeEnabled();
    await this.searchInput.fill(term);
    await expect(
      this.searchDialog.getByRole('list', { name: 'Search results' }).getByRole('link').first()
    ).toBeVisible();
  }
}
