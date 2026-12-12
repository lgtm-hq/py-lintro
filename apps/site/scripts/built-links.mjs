import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { rehype } from 'rehype';
import { visit } from 'unist-util-visit';
import parseSrcset from 'parse-srcset';
import { transform, transformStyleAttribute } from 'lightningcss';
import sax from 'sax';

const SVG_URL_ATTRIBUTES = [
  'filter',
  'fill',
  'stroke',
  'mask',
  'clip-path',
  'marker',
  'marker-start',
  'marker-mid',
  'marker-end',
  'cursor',
  'color-profile',
];
const SVG_HTML_INTEGRATION_POINTS = new Set(['foreignObject', 'desc', 'title']);

/** Use the CSS parser to handle imports, escaped URLs and data URLs correctly. */
function cssUrls(source, inline = false) {
  const parse = inline ? transformStyleAttribute : transform;
  const { dependencies } = parse({
    filename: 'asset-audit.css',
    code: Buffer.from(source),
    analyzeDependencies: true,
  });
  return (dependencies ?? [])
    .filter(({ type }) => type === 'url' || type === 'import')
    .map(({ url }) => url);
}

/** Presentation attributes are CSS values, with camel-cased property names in HAST. */
function svgPresentationUrls(properties, isHast = false) {
  return SVG_URL_ATTRIBUTES.flatMap((attribute) => {
    const property = isHast
      ? attribute.replace(/-([a-z])/g, (_match, letter) => letter.toUpperCase())
      : attribute;
    const value = properties[property];
    return typeof value === 'string' ? cssUrls(`${attribute}: ${value}`, true) : [];
  });
}

/** Collect URL-bearing HTML attributes and embedded CSS without splitting data URLs. */
function assetUrls(node) {
  const urls = ['href', 'src', 'poster', 'xLinkHref']
    .map((property) => node.properties[property])
    .filter((value) => typeof value === 'string');
  for (const property of ['srcSet', 'imageSrcSet']) {
    const value = node.properties[property];
    if (typeof value === 'string') urls.push(...parseSrcset(value).map(({ url }) => url));
  }
  const metadata = String(node.properties.property ?? node.properties.name).toLowerCase();
  if (
    node.tagName === 'meta' &&
    /^(?:og:image(?::(?:url|secure_url))?|twitter:image(?::src)?)$/.test(metadata) &&
    typeof node.properties.content === 'string'
  )
    urls.push(node.properties.content);
  if (typeof node.properties.style === 'string') urls.push(...cssUrls(node.properties.style, true));
  if (node.tagName === 'style')
    urls.push(
      ...cssUrls(
        node.children
          .filter(({ type }) => type === 'text')
          .map(({ value }) => value)
          .join('')
      )
    );
  return urls;
}

/** Preserve XML case, namespaces and CDATA when checking SVG IDs and references. */
function inspectSvg(source) {
  const ids = new Set();
  const urls = [];
  const parser = sax.createStream(true, { xmlns: true });
  let style;
  parser.on('opentag', (node) => {
    const properties = Object.fromEntries(
      Object.values(node.attributes).map(({ uri, local, name, value }) => [
        uri === 'http://www.w3.org/1999/xlink' && local === 'href' ? 'xLinkHref' : name,
        value,
      ])
    );
    if (typeof properties.id === 'string') ids.add(properties.id);
    urls.push(...assetUrls({ tagName: node.local, properties, children: [] }));
    if (!node.uri || node.uri === 'http://www.w3.org/2000/svg')
      urls.push(...svgPresentationUrls(properties));
    if (node.local === 'style') style = [];
  });
  const collectStyle = (text) => style?.push(text);
  parser.on('text', collectStyle);
  parser.on('cdata', collectStyle);
  parser.on('closetag', (name) => {
    if (name.split(':').at(-1) !== 'style' || !style) return;
    urls.push(...cssUrls(style.join('')));
    style = undefined;
  });
  parser.write(source);
  parser.end();
  return { ids, urls, bookmarks: new Map() };
}

/** Inspect one document's links, redirects and saved-bookmark destinations. */
function inspectDocument(source) {
  const tree = rehype().parse(source);
  const ids = new Set();
  const urls = [];
  const bookmarks = new Map();
  const svgNodes = new WeakSet();
  let redirect;
  visit(tree, 'element', (node, _index, parent) => {
    if (typeof node.properties.id === 'string') ids.add(node.properties.id);
    urls.push(...assetUrls(node));
    if (
      node.tagName === 'svg' ||
      (svgNodes.has(parent) && !SVG_HTML_INTEGRATION_POINTS.has(parent.tagName))
    ) {
      svgNodes.add(node);
      urls.push(...svgPresentationUrls(node.properties, true));
    }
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
 * @param {{ root: string, base: string, origin?: string }} options
 * @returns {string[]}
 */
export function auditBuiltLinks({ root, base, origin: site = 'https://site.test' }) {
  const origin = new URL(site).origin;
  const walk = (path) =>
    readdirSync(path).flatMap((name) => {
      const entry = join(path, name);
      return statSync(entry).isDirectory() ? walk(entry) : [entry];
    });
  const files = new Set(walk(root).map((path) => relative(root, path).split(sep).join('/')));
  const documents = new Map(
    [...files]
      .filter((path) => path.endsWith('.html') || /\.svg$/i.test(path))
      .map((path) => {
        const inspect = /\.svg$/i.test(path) ? inspectSvg : inspectDocument;
        return [path, inspect(readFileSync(join(root, path), 'utf8'))];
      })
  );
  const stylesheets = [...files]
    .filter((path) => path.endsWith('.css'))
    .map((path) => [path, { urls: cssUrls(readFileSync(join(root, path), 'utf8')) }]);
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
  for (const [path, document] of [...documents, ...stylesheets]) {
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
