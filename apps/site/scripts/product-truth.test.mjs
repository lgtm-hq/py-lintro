/**
 * Generated reader content must match the current product snapshot.
 * Expectations name the product source that decides the supported behavior.
 */
import { describe, expect, it } from 'vitest';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { TOOLS, TOOL_COUNT, FIXER_COUNT } from '../src/data/tools-catalog';
import { MCP_TOOLS, MCP_RESPONSES } from '../src/data/home-content';
import { toolCommand } from '../src/lib/catalog-detail';

const docs = new URL('../src/content/docs/', import.meta.url).pathname;
const read = (path) => readFileSync(`${docs}${path}`, 'utf8');
const snapshot = JSON.parse(
  readFileSync(new URL('../src/generated/product-snapshot.json', import.meta.url), 'utf8')
);
const walk = (dir) =>
  readdirSync(dir).flatMap((entry) => {
    const path = `${dir}${entry}`;
    if (statSync(path).isDirectory()) return walk(`${path}/`);
    return path.endsWith('.md') ? [path] : [];
  });
const pages = walk(docs).map((path) => ({
  path: path.slice(docs.length),
  text: readFileSync(path, 'utf8'),
}));

describe('current product facts drive reader-facing capabilities', () => {
  it('uses the complete snapshot for counts, commands and MCP examples', () => {
    expect(TOOL_COUNT).toBe(snapshot.tools.length);
    expect(FIXER_COUNT).toBe(snapshot.tools.filter(({ fixes }) => fixes).length);
    expect([...MCP_TOOLS].sort()).toEqual(Object.keys(MCP_RESPONSES).sort());
    const commands = new Set(snapshot.commands.map(({ name }) => name));
    for (const tool of TOOLS) {
      const command = toolCommand(tool).split(' ')[1];
      expect(commands.has(command), tool.registeredName).toBe(true);
      if (tool.category === 'test') expect(command).toBe('test');
      if (tool.category === 'ai') expect(command).toBe('review');
    }
    expect(snapshot.aiConfig.defaults.enabled).toBe(false);
  });

  it('publishes the supported pip-audit ignore option from kwargs validation', () => {
    const tool = snapshot.tools.find(({ name }) => name === 'pip_audit');
    expect(tool.options.map(({ name }) => name)).toContain('ignore_vulns');
    expect(read('tools/pip-audit.md')).toContain('| `ignore_vulns`');
    expect(read('tools/pip-audit.md')).not.toContain(
      'No Lintro automatic remediation or ignore_vulns'
    );
  });

  it('keeps canonical Markdown headings readable on GitHub without literal custom anchors', () => {
    const sources = walk(new URL('../../../docs/', import.meta.url).pathname);
    const offenders = sources.filter((path) =>
      /^#+ .*\{#[^}]+\}/m.test(readFileSync(path, 'utf8'))
    );
    expect(offenders).toEqual([]);
  });

  it('derives onboarding counts and Python requirements from the product snapshot', () => {
    const onboarding = read('start/getting-started.md');
    expect(onboarding).toContain(`All ${snapshot.tools.length} tool integrations`);
    expect(onboarding).toContain(`Python ${snapshot.requiresPython}`);
  });
});

describe('tool option surfaces (lintro/config/tool_config.py, lintro/utils/config.py)', () => {
  it('sends every tool page to the pyproject table and the CLI flag, never a YAML options key', () => {
    expect(snapshot.tools.length).toBeGreaterThan(40);
    for (const tool of snapshot.tools) {
      const page = read(`tools/${tool.name.replaceAll('_', '-')}.md`);
      expect(page, tool.name).toContain(`[tool.lintro.${tool.name}]`);
      expect(page, tool.name).toContain('--tool-options');
      expect(page, tool.name).toContain('reported as an unknown option and is not applied');
      expect(page, tool.name).not.toMatch(/options belong under `tools\./);
    }
  });

  it('shows no .lintro-config.yaml example that nests options under a tool', () => {
    const offenders = pages
      .filter(({ text }) => /^tools:\n(?: {2}\S.*\n)*? {2}[\w-]+:\n {4}options:/m.test(text))
      .map(({ path }) => path);
    expect(offenders).toEqual([]);
  });
});

describe('line length enforcement (lintro/config/tool_config_generator.py)', () => {
  it('never says enforce.line_length reaches Prettier as --print-width', () => {
    const offenders = pages
      .filter(
        ({ text }) =>
          /enforce\.line_length` as `--print-width`/.test(text) ||
          /\| Prettier\s*\| `--print-width/.test(text) ||
          /Injected as --line-length,? .*--print-width/.test(text)
      )
      .map(({ path }) => path);
    expect(offenders).toEqual([]);
  });

  it('describes the Prettier line_length option as the fallback it is', () => {
    const row = read('tools/prettier.md')
      .split('\n')
      .find((line) => line.startsWith('| `line_length`'));
    expect(row).toContain('Fallback only');
    expect(row).toContain('prefer native printWidth');
    expect(row).not.toContain('(maps to --print-width)');
  });
});

describe('project pages state the release they were checked against', () => {
  const projectPages = ['project/index.md', 'project/vision.md', 'project/architecture.md'];
  const versions = (text) => [...text.matchAll(/\b0\.\d+\.\d+\b/g)].map(([version]) => version);

  it('retains a declared release for historical product verification', () => {
    for (const path of projectPages) {
      const found = new Set(versions(read(path)));
      expect(found.size, path).toBeGreaterThan(0);
      expect(read(path), path).toMatch(/checked|Checked/);
    }
  });

  it('counts built-in tools from the snapshot (lintro/tools/*/definition.py)', () => {
    for (const path of ['project/vision.md', 'project/architecture.md']) {
      const counts = [...read(path).matchAll(/\b(\d+) built-in (?:tool )?integrations\b/g)];
      expect(counts.length, path).toBeGreaterThan(0);
      for (const [, count] of counts) expect(Number(count), path).toBe(snapshot.tools.length);
    }
  });

  it('lists every public top-level command in the architecture overview (lintro/cli.py)', () => {
    const overview = read('project/architecture.md').split('## Core Components')[0];
    const topLevel = snapshot.commands
      .map(({ name }) => name)
      .filter((name) => name && !name.includes(' '));
    expect(topLevel.length).toBeGreaterThan(10);
    for (const name of topLevel) expect(overview, name).toMatch(new RegExp(`\\b${name}\\b`));
  });

  it('does not carry the retired claims the rewrite removed', () => {
    for (const path of projectPages) {
      const text = read(path);
      expect(text, path).not.toMatch(/Today \(12 tools\)/);
      expect(text, path).not.toMatch(/Current:\*\* Python package via PyPI, requires Python/);
      expect(text, path).not.toMatch(/does \*\*not\*\* read environment variables/);
      expect(text, path).not.toMatch(/Explicit `--config` path/);
    }
  });
});

describe('decision record descriptions (scripts/ci/site/migrate-docs-content.py)', () => {
  it('describes each record with prose, not its status word', () => {
    const records = pages.filter(({ path }) => /^project\/adr\/\d{4}-/.test(path));
    expect(records.length).toBeGreaterThan(5);
    for (const { path, text } of records) {
      const description = text.match(/^description: "(.*)"$/m)?.[1] ?? '';
      expect(description.length, path).toBeGreaterThan(50);
      expect(description, path).not.toMatch(/^(Accepted|Proposed|Superseded|Rejected)\b/);
    }
  });
});
