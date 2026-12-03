import { copyFileSync, mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { expect, it } from 'vitest';

it('fails a clean build when the required TurboThemes dist is absent', () => {
  const site = mkdtempSync(join(tmpdir(), 'lintro-assets-'));
  try {
    mkdirSync(join(site, 'scripts'));
    for (const name of ['copy-assets.mjs', 'contrast.mjs']) {
      copyFileSync(new URL(name, import.meta.url), join(site, 'scripts', name));
    }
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
