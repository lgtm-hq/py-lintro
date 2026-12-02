import { afterEach, describe, expect, it } from 'vitest';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { auditBuiltLinks } from './built-links.mjs';
import { enhanceRetiredRedirect } from './retired-redirects.mjs';

const folders = [];
const fixture = (pages) => {
  const root = mkdtempSync(join(tmpdir(), 'site-built-links-'));
  folders.push(root);
  for (const [path, html] of Object.entries(pages)) {
    const file = join(root, path);
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, html);
  }
  return root;
};
const redirect = (destination) =>
  enhanceRetiredRedirect({
    html: `<meta http-equiv="refresh" content="0;url=${destination}">`,
    destination,
  });
afterEach(() => {
  for (const folder of folders.splice(0)) rmSync(folder, { recursive: true, force: true });
});

describe('built link destinations', () => {
  it.each(['/', '/py-lintro/'])('follows retired and saved section links under %s', (base) => {
    const root = fixture({
      'index.html': `<a href="${base}old/?from=bookmark#install">Install</a>`,
      'old/index.html': redirect(`${base}guide/`),
      'guide/index.html': `<details class="ai-saved-sections"><li id="install"><a href="${base}guide/install/#install">Install</a></li></details>`,
      'guide/install/index.html': '<h1 id="install">Installation</h1>',
    });
    expect(auditBuiltLinks({ root, base })).toEqual([]);
  });

  it('reports the final missing fragment through a retired route', () => {
    const root = fixture({
      'index.html': '<a href="/py-lintro/old/#nonexistent">Broken bookmark</a>',
      'old/index.html': redirect('/py-lintro/guide/'),
      'guide/index.html': '<h1 id="install">Installation</h1>',
    });
    expect(auditBuiltLinks({ root, base: '/py-lintro/' })).toEqual([
      'index.html: /py-lintro/old/#nonexistent: missing fragment: /py-lintro/guide/#nonexistent',
    ]);
  });

  it('checks a redirect destination even if no other page links to it', () => {
    const root = fixture({ 'old/index.html': redirect('/py-lintro/missing/') });
    const errors = auditBuiltLinks({ root, base: '/py-lintro/' });
    expect(errors.length).toBeGreaterThan(0);
    expect(errors.every((error) => error.includes('missing target: /py-lintro/missing/'))).toBe(
      true
    );
  });

  it('rejects cycles and destinations outside the deployed base', () => {
    const root = fixture({
      'a/index.html': redirect('/py-lintro/b/'),
      'b/index.html': redirect('/py-lintro/a/'),
      'outside/index.html': redirect('/wrong-base/'),
    });
    const errors = auditBuiltLinks({ root, base: '/py-lintro/' });
    expect(errors.some((error) => error.includes('redirect cycle:'))).toBe(true);
    expect(errors.some((error) => error.includes('outside base: /wrong-base/'))).toBe(true);
  });
});
