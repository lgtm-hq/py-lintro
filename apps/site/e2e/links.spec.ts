import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { rehype } from 'rehype';
import { visit } from 'unist-util-visit';
import { expect, test } from '@playwright/test';

/** Inspect every generated HTML page, including pages outside the browser sample. */
test('all built internal links, fragments and assets resolve under the Pages base', ({
  baseURL,
}) => {
  const root = join(process.cwd(), 'dist');
  const base = new URL(baseURL!).pathname;
  const walk = (path: string): string[] =>
    readdirSync(path).flatMap((name) => {
      const entry = join(path, name);
      return statSync(entry).isDirectory() ? walk(entry) : [entry];
    });
  const files = new Set(walk(root).map((path) => relative(root, path)));
  const documents = new Map(
    [...files]
      .filter((path) => path.endsWith('.html'))
      .map((path) => {
        const source = readFileSync(join(root, path), 'utf8');
        const tree = rehype().parse(source);
        const ids = new Set<string>();
        const urls: string[] = [];
        visit(tree, 'element', (node) => {
          if (typeof node.properties.id === 'string') ids.add(node.properties.id);
          const property = node.tagName === 'a' || node.tagName === 'link' ? 'href' : 'src';
          const url = node.properties[property];
          if (typeof url === 'string') urls.push(url);
        });
        return [
          path,
          { ids, urls, redirect: /http-equiv="refresh"|location\.replace\(/.test(source) },
        ] as const;
      })
  );
  const errors: string[] = [];
  for (const [path, document] of documents) {
    for (const href of document.urls) {
      const url = new URL(href, `https://site.test${base}${path}`);
      if (url.origin !== 'https://site.test') continue;
      if (!url.pathname.startsWith(base)) {
        errors.push(`${path}: outside base: ${href}`);
        continue;
      }
      const target = decodeURIComponent(url.pathname.slice(base.length));
      const file = files.has(target)
        ? target
        : `${target.replace(/\/$/, '')}/index.html`.replace(/^\//, '');
      if (!files.has(file)) errors.push(`${path}: missing target: ${href}`);
      else if (url.hash && documents.has(file)) {
        const destination = documents.get(file)!;
        if (!destination.redirect && !destination.ids.has(decodeURIComponent(url.hash.slice(1)))) {
          errors.push(`${path}: missing fragment: ${href}`);
        }
      }
    }
  }
  expect(errors).toEqual([]);
});
