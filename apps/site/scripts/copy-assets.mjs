#!/usr/bin/env node
/**
 * Bundle static Turbo Themes base CSS and copy swappable flavor stylesheets into public/assets/css/.
 * Copies only .css files (no .d.ts/.map/.js leaks) and strips external vendor font URLs
 * since fonts are self-hosted via @fontsource-variable.
 */
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withReadableAliases } from './contrast.mjs';

const __dirname = dirname(fileURLToPath(import.meta.url));
const siteDir = resolve(__dirname, '..');
const publicCss = join(siteDir, 'public', 'assets', 'css');
const cssSrc = join(siteDir, 'node_modules', '@lgtm-hq', 'turbo-themes', 'packages', 'css', 'dist');

export const TURBO_BASE_LAYERS = [
  'turbo-core.css',
  'turbo-base.css',
  'turbo-syntax.css',
  'turbo-components.css',
];

function sanitizeCss(css) {
  return css
    .replace(/@import\s+url\(\s*["']?https?:\/\/[^)]+\)\s*;/gi, '')
    .replace(/@font-face\s*\{[^}]*url\(\s*["']?https?:\/\/[^}]*\}/gi, '');
}

function copyCssDir(src, dest) {
  mkdirSync(dest, { recursive: true });
  for (const entry of readdirSync(src, { withFileTypes: true })) {
    const srcPath = join(src, entry.name);
    const destPath = join(dest, entry.name);
    if (entry.isDirectory()) {
      copyCssDir(srcPath, destPath);
    } else if (entry.name.endsWith('.css')) {
      const cleaned = withReadableAliases(sanitizeCss(readFileSync(srcPath, 'utf8')));
      writeFileSync(destPath, cleaned);
    }
  }
}

function bundleBaseLayers(srcDir, destFile) {
  const chunks = TURBO_BASE_LAYERS.map((name) => {
    const srcPath = join(srcDir, name);
    if (!existsSync(srcPath)) {
      throw new Error(`Required TurboThemes base layer missing: ${srcPath}`);
    }
    const cleaned = sanitizeCss(readFileSync(srcPath, 'utf8')).trim();
    return `/* === ${name} === */\n${cleaned}`;
  });
  mkdirSync(dirname(destFile), { recursive: true });
  writeFileSync(destFile, `${chunks.join('\n\n')}\n`);
}

if (existsSync(cssSrc)) {
  rmSync(publicCss, { recursive: true, force: true });
  bundleBaseLayers(cssSrc, join(publicCss, 'turbo-bundle.css'));
  const themesSrc = join(cssSrc, 'themes');
  if (!existsSync(themesSrc)) {
    throw new Error(`@lgtm-hq/turbo-themes themes directory not found at ${themesSrc}`);
  }
  copyCssDir(themesSrc, join(publicCss, 'themes'));
  const notices = ['sora', 'jetbrains-mono'].map((font) => {
    const license = join(siteDir, 'node_modules', '@fontsource-variable', font, 'LICENSE');
    return `${font}\n${readFileSync(license, 'utf8')}`;
  });
  writeFileSync(join(siteDir, 'public', 'assets', 'font-licenses.txt'), notices.join('\n\n'));
  console.log('Bundled Turbo Themes base CSS (turbo-bundle.css) and copied flavor stylesheets');
} else {
  throw new Error(`@lgtm-hq/turbo-themes CSS dist not found at ${cssSrc}; run bun install`);
}
