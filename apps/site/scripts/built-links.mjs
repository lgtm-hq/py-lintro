import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { rehype } from 'rehype';
import { visit } from 'unist-util-visit';

/** Inspect one document's links, redirects and saved-bookmark destinations. */
function inspectDocument(source) {
  const tree = rehype().parse(source);
  const ids = new Set();
  const urls = [];
  const bookmarks = new Map();
  let redirect;
  visit(tree, 'element', (node) => {
    if (typeof node.properties.id === 'string') ids.add(node.properties.id);
    const property = node.tagName === 'a' || node.tagName === 'link' ? 'href' : 'src';
    const url = node.properties[property];
    if (typeof url === 'string') urls.push(url);
    if (node.tagName === 'meta' && String(node.properties.httpEquiv).toLowerCase() === 'refresh') {
      const target = String(node.properties.content).match(
        /^\s*[\d.]+\s*;\s*url\s*=\s*(.+?)\s*$/i
      )?.[1];
      if (target) {
        redirect = { href: target.replace(/^['"]|['"]$/g, ''), preserveHash: false };
        urls.push(redirect.href);
      }
    }
    if (
      node.tagName !== 'details' ||
      !node.properties.className?.some(
        (name) => name === 'ai-saved-sections' || name === 'configuration-legacy'
      )
    )
      return;
    visit(node, 'element', (item) => {
      if (item.tagName !== 'li' || typeof item.properties.id !== 'string') return;
      const link = item.children.find((child) => child.type === 'element' && child.tagName === 'a');
      if (link && typeof link.properties.href === 'string')
        bookmarks.set(item.properties.id, link.properties.href);
    });
  });
  // The retired-route hook preserves query and hash before the noscript refresh.
  const scripted = source.match(/const target=new URL\(("(?:[^"\\]|\\.)*"),location.origin\)/);
  if (redirect && scripted) {
    redirect = {
      href: JSON.parse(scripted[1]),
      preserveHash: /target\.hash\s*=\s*location\.hash/.test(source),
    };
    urls.push(redirect.href);
  }
  return { ids, urls, redirect, bookmarks };
}

/**
 * Check every generated URL through redirects to its final file and fragment.
 * @param {{ root: string, base: string }} options
 * @returns {string[]}
 */
export function auditBuiltLinks({ root, base }) {
  const origin = 'https://site.test';
  const walk = (path) =>
    readdirSync(path).flatMap((name) => {
      const entry = join(path, name);
      return statSync(entry).isDirectory() ? walk(entry) : [entry];
    });
  const files = new Set(walk(root).map((path) => relative(root, path).split(sep).join('/')));
  const documents = new Map(
    [...files]
      .filter((path) => path.endsWith('.html'))
      .map((path) => [path, inspectDocument(readFileSync(join(root, path), 'utf8'))])
  );
  const resolve = (url, seen = new Set()) => {
    if (url.origin !== origin) return;
    if (!url.pathname.startsWith(base)) return `outside base: ${url.pathname}`;
    if (seen.has(url.href)) return `redirect cycle: ${url.href}`;
    seen.add(url.href);
    const target = decodeURIComponent(url.pathname.slice(base.length));
    const file = files.has(target)
      ? target
      : `${target.replace(/\/$/, '')}/index.html`.replace(/^\//, '');
    if (!files.has(file)) return `missing target: ${url.pathname}`;
    const document = documents.get(file);
    if (!document) return;
    const fragment = decodeURIComponent(url.hash.slice(1));
    if (document.redirect || document.bookmarks.has(fragment)) {
      const redirect = document.redirect ?? {
        href: document.bookmarks.get(fragment),
        preserveHash: false,
      };
      const destination = new URL(redirect.href, url);
      destination.search = url.search;
      if (redirect.preserveHash) destination.hash = url.hash;
      return resolve(destination, seen);
    }
    if (fragment && !document.ids.has(fragment))
      return `missing fragment: ${url.pathname}${url.hash}`;
  };
  const errors = [];
  for (const [path, document] of documents) {
    for (const href of document.urls) {
      try {
        const error = resolve(new URL(href, `${origin}${base}${path}`));
        if (error) errors.push(`${path}: ${href}: ${error}`);
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        errors.push(`${path}: invalid URL ${href}: ${message}`);
      }
    }
  }
  return errors;
}
