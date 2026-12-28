// SPDX-License-Identifier: MIT
/**
 * Install the packed launcher and platform package, and prove they work (#3908).
 *
 * Run by smoke_test.sh from a scratch directory that holds the two tarballs and
 * the staged platform binary, on macOS or inside the glibc floor container:
 *
 *   node smoke_installed_launcher.mjs <meta.tgz> <platform.tgz> prettier@<version>
 *
 * EXPECTED_GLIBC, when set, must be exactly the glibc this process runs on.
 * Any failed assertion exits non-zero.
 */

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const [metaTarball, platformTarball, prettierSpec] = process.argv.slice(2);
assert.ok(prettierSpec, 'usage: smoke_installed_launcher.mjs <meta> <platform> <prettier>');

const root = process.cwd();
const project = path.join(root, 'project');
const platformKey = `${process.platform}-${process.arch}`;
const scope = path.join(project, 'node_modules', '@lgtm-hq');
const platformPackage = path.join(scope, `lintro-${platformKey}`);
const installedBinary = path.join(platformPackage, 'bin', 'lintro');

const { EXPECTED_GLIBC } = process.env;
if (EXPECTED_GLIBC) {
  // A floor image that drifted to a newer glibc would prove nothing.
  assert.equal(process.report.getReport().header.glibcVersionRuntime, EXPECTED_GLIBC);
}

// A decoy ahead of everything on PATH: whatever the host has is shadowed, and a
// launcher that fell back to PATH would print this instead of lintro's output.
const decoyDir = path.join(root, 'decoy');
fs.mkdirSync(decoyDir);
fs.writeFileSync(path.join(decoyDir, 'lintro'), '#!/bin/sh\necho HOST-FALLBACK\n', { mode: 0o755 });
const env = { ...process.env, PATH: `${decoyDir}:${process.env.PATH}` };

const run = (command, args) => {
  const result = spawnSync(command, args, {
    cwd: project,
    env,
    encoding: 'utf8',
    timeout: 180_000,
  });
  assert.ifError(result.error);
  return result;
};
const lintro = (...args) => {
  const result = run(path.join(project, 'node_modules', '.bin', 'lintro'), args);
  console.log(`==> lintro ${args.join(' ')}: exit ${result.status}`);
  return result;
};

fs.mkdirSync(project);
fs.writeFileSync(path.join(project, 'package.json'), '{ "name": "smoke", "private": true }\n');
const tarballs = [platformTarball, metaTarball].map((name) => path.join(root, name));
const install = run('npm', ['install', '--no-audit', '--no-fund', ...tarballs, prettierSpec]);
assert.equal(install.status, 0, install.stderr);
assert.deepEqual(fs.readdirSync(scope).sort(), ['lintro', `lintro-${platformKey}`]);
assert.ok(
  fs.readFileSync(installedBinary).equals(fs.readFileSync(path.join(root, 'staged-binary'))),
  'the installed binary is not the staged one'
);

// The artifact handoff drops file modes, so the published binary may arrive as
// 0644; the launcher must restore the exec bit.
fs.chmodSync(installedBinary, 0o644);
const manifest = JSON.parse(fs.readFileSync(path.join(scope, 'lintro', 'package.json'), 'utf8'));
// npm carries 1.2.3-rc.1 where lintro prints 1.2.3rc1 (sync_npm_version.py).
const expectedVersion = manifest.version.replace(
  /-(alpha|beta|rc)\.(\d+)$/,
  (_, kind, number) => ({ alpha: 'a', beta: 'b', rc: 'rc' })[kind] + number
);
const version = lintro('--version');
assert.equal(version.status, 0, version.stderr);
assert.equal(version.stdout.trim().split(' ').at(-1), expectedVersion);
fs.accessSync(installedBinary, fs.constants.X_OK);

// A real check: the same tool must fail one file and pass the other.
fs.writeFileSync(path.join(project, 'bad.json'), '{"a":1,\n\n\n"b":2}\n');
fs.writeFileSync(path.join(project, 'good.json'), '{ "a": 1 }\n');
const check = (file) => {
  const result = lintro('check', '--tools', 'prettier', '--output-format', 'json', file);
  if (result.stderr) process.stderr.write(result.stderr);
  const { results } = JSON.parse(result.stdout);
  assert.equal(results.length, 1, result.stdout);
  const [{ tool, status, issues = [] }] = results;
  return { exit: result.status, tool, status, files: issues.map((issue) => issue.file) };
};
assert.deepEqual(check('bad.json'), {
  exit: 1,
  tool: 'prettier',
  status: 'failed',
  files: ['bad.json'],
});
assert.deepEqual(check('good.json'), { exit: 0, tool: 'prettier', status: 'ok', files: [] });

// Without the platform package the launcher must refuse, not find another lintro.
fs.renameSync(platformPackage, path.join(root, 'removed-package'));
const orphan = lintro('--version');
assert.equal(orphan.status, 1);
assert.equal(orphan.stdout, '');
assert.match(orphan.stderr, /platform package "@lgtm-hq\/lintro-[a-z0-9-]+" is not installed/);

console.log(
  `Launcher smoke passed on ${platformKey}${EXPECTED_GLIBC ? `, glibc ${EXPECTED_GLIBC}` : ''}.`
);
