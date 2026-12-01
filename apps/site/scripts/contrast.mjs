/** WCAG relative luminance and minimally mixed palette ink for actual site surfaces. */
function channels(hex) {
  if (!/^#[\da-f]{6}$/i.test(hex)) throw new Error(`Expected an opaque RGB color: ${hex}`);
  return [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16));
}

function luminance(hex) {
  const linear = channels(hex).map((value) => {
    const channel = value / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return linear[0] * 0.2126 + linear[1] * 0.7152 + linear[2] * 0.0722;
}

export function contrast(foreground, background) {
  const values = [luminance(foreground), luminance(background)].sort((a, b) => a - b);
  return (values[1] + 0.05) / (values[0] + 0.05);
}

/** Preserve passing colors; mix toward the nearest passing black/white endpoint. */
export function readableInk(foreground, backgrounds) {
  const passes = (ink) => backgrounds.every((background) => contrast(ink, background) >= 4.6);
  if (passes(foreground)) return foreground;
  const original = channels(foreground);
  const candidates = [0, 255].flatMap((endpoint) => {
    for (let step = 1; step <= 255; step++) {
      const ink =
        '#' +
        original
          .map((value) =>
            Math.round(value + ((endpoint - value) * step) / 255)
              .toString(16)
              .padStart(2, '0')
          )
          .join('');
      if (passes(ink)) return [{ ink, step }];
    }
    return [];
  });
  candidates.sort((a, b) => a.step - b.step);
  if (!candidates.length) throw new Error(`No readable ink for ${foreground} on ${backgrounds}`);
  return candidates[0].ink;
}

/** Add site aliases without changing the exported TurboThemes token contract. */
export function withReadableAliases(css) {
  const theme = css.match(/\[data-theme="([^"]+)"\]/)?.[1];
  if (!theme) return css;
  const tokens = Object.fromEntries(
    [...css.matchAll(/--turbo-([\w-]+):\s*(#[\da-f]{6})\s*;/gi)].map(([, name, value]) => [
      name,
      value,
    ])
  );
  const codeBackground = tokens['syntax-bg'];
  const surfaces = ['bg-base', 'bg-surface', 'bg-overlay'].map((name) => tokens[name]);
  const aliases = Object.entries(tokens)
    .filter(([name]) => name.startsWith('syntax-') && name !== 'syntax-bg')
    .map(([name, value]) => `  --site-${name}: ${readableInk(value, [codeBackground])};`);
  for (let level = 1; level <= 6; level++) {
    const name = `heading-h${level}`;
    aliases.push(`  --site-${name}: ${readableInk(tokens[name], surfaces)};`);
  }
  return `${css}\n[data-theme="${theme}"] {\n${aliases.join('\n')}\n}\n`;
}
