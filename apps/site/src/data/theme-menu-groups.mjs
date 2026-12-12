/**
 * Shared vendor grouping for TurboThemes flavors.
 * Pure JS so both astro.config.mjs (Vite virtual module) and src/data/themes.ts can import it.
 */

export const VENDOR_LABELS = {
  bulma: 'Bulma',
  catppuccin: 'Catppuccin',
  dracula: 'Dracula',
  github: 'GitHub',
  gruvbox: 'Gruvbox',
  nord: 'Nord',
  'rose-pine': 'Rosé Pine',
  solarized: 'Solarized',
  'tokyo-night': 'Tokyo Night',
};

export const VENDOR_ORDER = [
  'catppuccin',
  'dracula',
  'gruvbox',
  'github',
  'bulma',
  'nord',
  'solarized',
  'rose-pine',
  'tokyo-night',
];

/**
 * Group TurboThemes flavor records by vendor, keeping only menu-display fields
 * (id, label, swatch, appearance) so token payloads never enter client bundles.
 * @param {readonly { id: string, label: string, vendor: string, appearance: 'light' | 'dark', tokens: { brand: { primary: string } } }[]} flavors
 */
export function buildThemeMenuGroups(flavors) {
  /** @type {Map<string, { id: string, label: string, swatch: string, appearance: 'light' | 'dark' }[]>} */
  const byVendor = new Map();

  for (const flavor of flavors) {
    const items = byVendor.get(flavor.vendor) ?? [];
    items.push({
      id: flavor.id,
      label: flavor.label,
      swatch: flavor.tokens.brand.primary,
      appearance: flavor.appearance,
    });
    byVendor.set(flavor.vendor, items);
  }

  const vendorOrderSet = new Set(VENDOR_ORDER);
  const orderedVendors = [
    ...VENDOR_ORDER.filter((vendor) => byVendor.has(vendor)),
    ...[...byVendor.keys()].filter((vendor) => !vendorOrderSet.has(vendor)),
  ];

  return orderedVendors.map((vendor) => ({
    id: vendor,
    label: VENDOR_LABELS[vendor] ?? vendor,
    themes: byVendor.get(vendor) ?? [],
  }));
}
