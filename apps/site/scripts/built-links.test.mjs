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
  it.each([
    '<img srcset="present.webp 1x, missing.webp 2x">',
    '<picture><source srcset="present.webp 640w, missing.webp 1280w"></picture>',
    '<link rel="preload" as="image" imagesrcset="present.webp 1x, missing.webp 2x">',
    '<video poster="missing.webp"></video>',
    '<meta property="og:image" content="missing.webp">',
    '<meta property="og:image:url" content="missing.webp">',
    '<meta property="og:image:secure_url" content="missing.webp">',
    '<meta name="twitter:image" content="missing.webp">',
    '<meta name="twitter:image:src" content="missing.webp">',
    '<style>.hero { background: url("missing.webp") }</style>',
    '<div style="background: url(missing.webp)"></div>',
  ])('reports a missing asset referenced by %s', (html) => {
    const root = fixture({ 'index.html': html, 'present.webp': '' });
    expect(auditBuiltLinks({ root, base: '/py-lintro/' })).toEqual([
      'index.html: missing.webp: missing target: /py-lintro/missing.webp',
    ]);
  });

  it('audits same-origin absolute social images without checking external hosts', () => {
    const root = fixture({
      'index.html': `
        <meta property="og:image" content="https://example.test/py-lintro/missing.webp">
        <meta name="twitter:image" content="https://cdn.test/external.webp">
      `,
    });
    expect(auditBuiltLinks({ root, base: '/py-lintro/', origin: 'https://example.test/' })).toEqual(
      [
        'index.html: https://example.test/py-lintro/missing.webp: missing target: /py-lintro/missing.webp',
      ]
    );
  });

  it('checks nested stylesheet imports, font URLs and images relative to each CSS file', () => {
    const root = fixture({
      'index.html': '<link rel="stylesheet" href="styles/main.css">',
      'styles/main.css': '@import "nested/more.css"; @import url("missing.css");',
      'styles/nested/more.css': `
        @font-face { font-family: demo; src: url("../../fonts/missing.woff2") }
        .hero { background: url("../../images/missing.webp") }
      `,
    });
    expect(auditBuiltLinks({ root, base: '/py-lintro/' })).toEqual([
      'styles/main.css: missing.css: missing target: /py-lintro/styles/missing.css',
      'styles/nested/more.css: ../../fonts/missing.woff2: missing target: /py-lintro/fonts/missing.woff2',
      'styles/nested/more.css: ../../images/missing.webp: missing target: /py-lintro/images/missing.webp',
    ]);
  });

  it.each(['/', '/py-lintro/'])(
    'accepts existing assets, data URLs and external URLs under %s',
    (base) => {
      const root = fixture({
        'index.html': `
        <img srcset="data:image/png;base64,AAAA 1x, images/a,b.webp 2x">
        <source srcset="images/present.webp 640w, images/a,b.webp 1280w">
        <meta property="og:image" content="${base}images/present.webp">
        <link rel="stylesheet" href="styles/main.css">
        <svg id="icon"></svg><div style="filter: url(#icon)"></div>
      `,
        'styles/main.css': `
        /* url(missing-comment.webp) */
        @import "nested.css";
        @font-face { font-family: demo; src: url("../fonts/present.woff2") }
        .hero { background: url("../images/hero\\20 wide.webp?version=1") }
        .data { background: url("data:image/svg+xml,%3Csvg%3E") }
        .external { background: url("https://cdn.test/external.webp") }
        .label::before { content: "url(missing-string.webp)" }
      `,
        'styles/nested.css': '.hero { background: url("../images/a,b.webp") }',
        'fonts/present.woff2': '',
        'images/present.webp': '',
        'images/a,b.webp': '',
        'images/hero wide.webp': '',
      });
      expect(auditBuiltLinks({ root, base })).toEqual([]);
    }
  );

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
