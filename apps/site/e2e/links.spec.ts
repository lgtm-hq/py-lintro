import { join } from 'node:path';
import { expect, test } from '@playwright/test';
import { auditBuiltLinks } from '../scripts/built-links.mjs';
import siteConfig from '../astro.config.mjs';

/** Inspect every generated HTML page, including pages outside the browser sample. */
test('all built internal links, fragments and assets resolve under the Pages base', ({
  baseURL,
}) => {
  expect(
    auditBuiltLinks({
      root: join(process.cwd(), 'dist'),
      base: new URL(baseURL!).pathname,
      origin: siteConfig.site,
    })
  ).toEqual([]);
});
