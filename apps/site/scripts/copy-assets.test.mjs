import {
  copyFileSync,
  existsSync,
  mkdtempSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { describe, expect, it } from 'vitest';

function setupTempSite() {
  const site = mkdtempSync(join(tmpdir(), 'lintro-assets-'));
  mkdirSync(join(site, 'scripts'), { recursive: true });
  for (const name of ['copy-assets.mjs', 'contrast.mjs']) {
    copyFileSync(new URL(name, import.meta.url), join(site, 'scripts', name));
  }
  return site;
}

describe('copy-assets.mjs', () => {
  it('fails a clean build when the required TurboThemes dist is absent', () => {
    const site = setupTempSite();
    try {
      const result = spawnSync(process.execPath, [join(site, 'scripts/copy-assets.mjs')], {
        encoding: 'utf8',
      });
      expect(result.status).toBe(1);
      expect(result.stderr).toContain('CSS dist not found');
      expect(result.stderr).toContain('run bun install');
    } finally {
      rmSync(site, { recursive: true, force: true });
    }
  });

  it('fails closed when a required base layer is missing', () => {
    const site = setupTempSite();
    try {
      const dist = join(site, 'node_modules/@lgtm-hq/turbo-themes/packages/css/dist');
      mkdirSync(join(dist, 'themes'), { recursive: true });
      writeFileSync(join(dist, 'turbo-core.css'), ':root { --a: 1; }');
      const result = spawnSync(process.execPath, [join(site, 'scripts/copy-assets.mjs')], {
        encoding: 'utf8',
      });
      expect(result.status).toBe(1);
      expect(result.stderr).toContain('turbo-base.css');
    } finally {
      rmSync(site, { recursive: true, force: true });
    }
  });

  it('bundles the four static base layers in cascade order and copies only flavor .css files', () => {
    const site = setupTempSite();
    try {
      const dist = join(site, 'node_modules/@lgtm-hq/turbo-themes/packages/css/dist');
      mkdirSync(join(dist, 'themes'), { recursive: true });
      writeFileSync(
        join(dist, 'turbo-core.css'),
        `@import url("https://fonts.example.com/a.css");\n.core { order: 1; }`
      );
      writeFileSync(join(dist, 'turbo-base.css'), '.base { order: 2; }');
      writeFileSync(join(dist, 'turbo-syntax.css'), '.syntax { order: 3; }');
      writeFileSync(join(dist, 'turbo-components.css'), '.components { order: 4; }');
      writeFileSync(
        join(dist, 'themes/sample.css'),
        `[data-theme="sample"] {\n  --turbo-bg-base: #ffffff;\n  --turbo-bg-surface: #f5f5f5;\n  --turbo-bg-overlay: #eeeeee;\n  --turbo-syntax-bg: #111111;\n  --turbo-syntax-fg: #eeeeee;\n  --turbo-heading-h1: #222222;\n  --turbo-heading-h2: #222222;\n  --turbo-heading-h3: #222222;\n  --turbo-heading-h4: #222222;\n  --turbo-heading-h5: #222222;\n  --turbo-heading-h6: #222222;\n}\n`
      );
      writeFileSync(join(dist, 'themes/sample.css.d.ts'), 'export {};');
      for (const font of ['sora', 'jetbrains-mono']) {
        const dir = join(site, 'node_modules/@fontsource-variable', font);
        mkdirSync(dir, { recursive: true });
        writeFileSync(join(dir, 'LICENSE'), `OFL ${font}`);
      }

      const result = spawnSync(process.execPath, [join(site, 'scripts/copy-assets.mjs')], {
        encoding: 'utf8',
      });
      expect(result.status).toBe(0);

      const bundlePath = join(site, 'public/assets/css/turbo-bundle.css');
      expect(existsSync(bundlePath)).toBe(true);
      const bundle = readFileSync(bundlePath, 'utf8');
      expect(bundle).not.toContain('fonts.example.com');
      expect(bundle.indexOf('.core')).toBeLessThan(bundle.indexOf('.base'));
      expect(bundle.indexOf('.base')).toBeLessThan(bundle.indexOf('.syntax'));
      expect(bundle.indexOf('.syntax')).toBeLessThan(bundle.indexOf('.components'));

      const themeFiles = readdirSync(join(site, 'public/assets/css/themes'));
      expect(themeFiles).toEqual(['sample.css']);
      expect(readFileSync(join(site, 'public/assets/css/themes/sample.css'), 'utf8')).toContain(
        '--site-heading-h1:'
      );
      expect(readFileSync(join(site, 'public/assets/font-licenses.txt'), 'utf8')).toContain(
        'OFL sora'
      );
    } finally {
      rmSync(site, { recursive: true, force: true });
    }
  });
});
