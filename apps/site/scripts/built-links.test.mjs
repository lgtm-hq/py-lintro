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
    ['filter', 'url(#missing) blur(2px)'],
    ['fill', 'url(#missing) red'],
    ['stroke', 'url(#missing) blue'],
    ['mask', 'url(#missing)'],
    ['clip-path', 'url(#missing)'],
    ['marker', 'url(#missing)'],
    ['marker-start', 'url(#missing)'],
    ['marker-mid', 'url(#missing)'],
    ['marker-end', 'url(#missing)'],
    ['cursor', 'url(#missing), auto'],
    ['color-profile', 'url(#missing)'],
  ])('checks %s presentation URLs in standalone and inline SVG', (attribute, value) => {
    const root = fixture({
      'index.html': `<svg><g><path ${attribute}="${value}"/></g></svg>`,
      'icons.svg': `<svg xmlns="http://www.w3.org/2000/svg"><path ${attribute}="${value}"/></svg>`,
    });
    expect(auditBuiltLinks({ root, base: '/py-lintro/' })).toEqual([
      'icons.svg: #missing: missing fragment: /py-lintro/icons.svg#missing',
      'index.html: #missing: missing fragment: /py-lintro/index.html#missing',
    ]);
  });

  it('reports missing cross-file SVG presentation targets and fragments', () => {
    const root = fixture({
      'icons.svg': `
        <svg xmlns="http://www.w3.org/2000/svg">
          <path fill="url(nested/missing.svg#paint) red" mask="url(nested/present.svg#mask)"/>
        </svg>
      `,
      'nested/present.svg': '<svg xmlns="http://www.w3.org/2000/svg"><mask id="other"/></svg>',
    });
    expect(auditBuiltLinks({ root, base: '/py-lintro/' })).toEqual([
      'icons.svg: nested/missing.svg#paint: missing target: /py-lintro/nested/missing.svg',
      'icons.svg: nested/present.svg#mask: missing fragment: /py-lintro/nested/present.svg#mask',
    ]);
  });

  it.each(['/', '/py-lintro/'])(
    'accepts valid presentation targets without auditing inert attributes under %s',
    (base) => {
      const root = fixture({
        'index.html': `
        <svg>
          <defs><filter id="filter"/><marker id="marker"/></defs>
          <g><path filter="url(#filter)" marker-end="url(#marker)" fill="none"/></g>
          <foreignObject><div filter="url(#not-svg)">HTML content</div></foreignObject>
          <desc><div filter="url(#not-svg)">Description</div></desc>
          <title><span fill="url(#not-svg)">Title</span></title>
        </svg>
        <div fill="url(missing.svg)" style="color: red">HTML content</div>
      `,
        'icons.svg': `
        <svg xmlns="http://www.w3.org/2000/svg">
          <defs><filter id="filter"/><marker id="marker"/></defs>
          <path filter="url(#filter)" marker-start="url(#marker)" fill="url(paint.svg#paint) red"/>
          <path data-description="url(inert.svg)"/>
          <foreignObject><div xmlns="http://www.w3.org/1999/xhtml" filter="url(#not-svg)"/></foreignObject>
        </svg>
      `,
        'paint.svg': '<svg xmlns="http://www.w3.org/2000/svg"><linearGradient id="paint"/></svg>',
      });
      expect(auditBuiltLinks({ root, base })).toEqual([]);
    }
  );

  it('rejects a missing SVG fragment reached from a stylesheet or use element', () => {
    const root = fixture({
      'index.html':
        '<link rel="stylesheet" href="styles.css"><svg><use href="icons.svg#missing"></use></svg>',
      'styles.css': '.icon { filter: url("icons.svg#missing") }',
      'icons.svg': '<svg xmlns="http://www.w3.org/2000/svg"><symbol id="present"/></svg>',
    });
    expect(auditBuiltLinks({ root, base: '/py-lintro/' })).toEqual([
      'index.html: icons.svg#missing: missing fragment: /py-lintro/icons.svg#missing',
      'styles.css: icons.svg#missing: missing fragment: /py-lintro/icons.svg#missing',
    ]);
  });

  it.each(['/', '/py-lintro/'])(
    'resolves SVG IDs, namespaces and asset references under %s',
    (base) => {
      const root = fixture({
        'index.html': `<svg><use href="${base}icons.svg#check"></use></svg>`,
        'icons.svg': `
        <svg xmlns="http://www.w3.org/2000/svg" xmlns:link="http://www.w3.org/1999/xlink">
          <symbol id="check"><use link:href="nested/filters.SVG#f%C3%ADlter"/></symbol>
          <image href="image.webp"/>
          <style><![CDATA[.icon { filter: url(nested/filters.SVG#f%C3%ADlter) }]]></style>
        </svg>
      `,
        'nested/filters.SVG':
          '<svg xmlns="http://www.w3.org/2000/svg"><filter id="f&#237;lter"/></svg>',
        'image.webp': '',
      });
      expect(auditBuiltLinks({ root, base })).toEqual([]);
    }
  );

  it('checks nested SVG references and preserves case-sensitive XML attribute names', () => {
    const root = fixture({
      'index.html': '<img src="icons.svg#check">',
      'icons.svg': `
        <svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">
          <symbol ID="check"><use xlink:href="other.svg#Missing"/></symbol>
          <style><![CDATA[.icon { filter: url(other.svg#missing) }]]></style>
          <style>.icon { mask: url(other.svg#missing-mask) }</style>
        </svg>
      `,
      'other.svg': '<svg xmlns="http://www.w3.org/2000/svg"><filter id="present"/></svg>',
    });
    expect(auditBuiltLinks({ root, base: '/py-lintro/' })).toEqual([
      'icons.svg: other.svg#Missing: missing fragment: /py-lintro/other.svg#Missing',
      'icons.svg: other.svg#missing: missing fragment: /py-lintro/other.svg#missing',
      'icons.svg: other.svg#missing-mask: missing fragment: /py-lintro/other.svg#missing-mask',
      'index.html: icons.svg#check: missing fragment: /py-lintro/icons.svg#check',
    ]);
  });

  it('fails closed when an SVG asset is not well-formed XML', () => {
    const root = fixture({
      'index.html': '<img src="icons.svg">',
      'icons.svg': '<svg xmlns="http://www.w3.org/2000/svg"><symbol></svg>',
    });
    expect(() => auditBuiltLinks({ root, base: '/py-lintro/' })).toThrow(/Unexpected close tag/);
  });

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
