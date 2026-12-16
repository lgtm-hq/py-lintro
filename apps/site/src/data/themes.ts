import { flavors } from '@lgtm-hq/turbo-themes/tokens';
import { DEFAULT_DARK_THEME, DEFAULT_THEME } from './theme-defaults';
import { buildThemeMenuGroups as groupFlavors } from './theme-menu-groups.mjs';

export interface ThemeOption {
  id: string;
  label: string;
}

/** Real exported TurboThemes defaults; system mode resolves to one of these ids. */
export { DEFAULT_DARK_THEME, DEFAULT_THEME };
export const turboThemeOptions: ThemeOption[] = flavors.map(({ id, label }) => ({ id, label }));
export const themeOptions = turboThemeOptions;
export const validThemeIds = themeOptions.map((theme) => theme.id);
export const turboThemeIds = validThemeIds;
export const themeAppearances: Record<string, 'light' | 'dark'> = Object.fromEntries(
  flavors.map((theme) => [theme.id, theme.appearance])
);
/**
 * First-paint page colors per flavor, `[background, text]`. BaseLayout inlines these so
 * the page paints in the saved theme's colors before the flavor stylesheet arrives.
 */
export const themeCriticalColors: Record<string, [string, string]> = Object.fromEntries(
  flavors.map((theme) => [theme.id, [theme.tokens.background.base, theme.tokens.text.primary]])
);

export interface ThemeMenuItem {
  id: string;
  label: string;
  swatch: string;
  appearance: 'light' | 'dark';
}

export interface ThemeMenuGroup {
  id: string;
  label: string;
  themes: ThemeMenuItem[];
}

export function buildThemeMenuGroups(): ThemeMenuGroup[] {
  return groupFlavors(flavors);
}

export const themeMenuGroups = buildThemeMenuGroups();

export const themeMenuItems = themeMenuGroups.flatMap((group) => group.themes);

export const themeSwatches: Record<string, string> = Object.fromEntries(
  themeMenuItems.map((item) => [item.id, item.swatch])
);

export const themeTriggerLabels: Record<string, string> = Object.fromEntries(
  themeMenuItems.map((item) => [item.id, item.label])
);
