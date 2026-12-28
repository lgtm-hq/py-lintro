'use strict';

/**
 * Platform resolution for the lintro meta-package.
 *
 * Maps a Node `process.platform`/`process.arch` pair to the scoped
 * `@lgtm-hq/lintro-<platform>` package that ships the matching self-contained
 * binary. The resolution logic is kept pure and side-effect free so it
 * can be unit-tested without a binary present on disk.
 */

/**
 * Mapping from a `${platform}-${arch}` key to the scoped package name that
 * provides the binary for that platform. Keys use Node's `process.arch`
 * values (`x64`, `arm64`), which match the npm `cpu` field.
 *
 * @type {Readonly<Record<string, string>>}
 */
const PLATFORM_PACKAGES = Object.freeze({
  'darwin-arm64': '@lgtm-hq/lintro-darwin-arm64',
  'linux-arm64': '@lgtm-hq/lintro-linux-arm64',
  'linux-x64': '@lgtm-hq/lintro-linux-x64',
});

/**
 * Platforms that ship no npm binary but have a supported install route
 * elsewhere. Intel macOS lost its prebuilt binary in #2579: the `cryptography`
 * dependency the MCP bundle needs ships no Intel macOS wheel from 49.0.0 on.
 * Homebrew is the recommended route there because the formula's `on_intel`
 * branch owns the PyPI install; a bare `pip install` works too but compiles
 * cryptography from source, which needs a Rust toolchain on the machine.
 *
 * @type {Readonly<Record<string, string>>}
 */
const UNSUPPORTED_PLATFORM_HINTS = Object.freeze({
  'darwin-x64':
    'Intel Macs have no npm binary. Install with Homebrew ' +
    '(`brew tap lgtm-hq/tap && brew install lintro`), which is the ' +
    'recommended route. Installing from PyPI (`pip install lintro` or ' +
    '`uv tool install lintro`) also works, but on an Intel Mac it builds ' +
    'cryptography from source and needs a Rust toolchain.',
});

/**
 * Minimum glibc the prebuilt Linux binaries need. Never state it here: the
 * authority is `GLIBC_FLOOR` in `scripts/build/glibc_floor.py`, which also
 * gates the binaries. `scripts/ci/npm/sync_npm_version.py` copies it into
 * this package's manifest when the package set is staged, and its `--check`
 * mode fails on drift (#3908). The `libc` field in the Linux package
 * manifests cannot carry a version, so the launcher enforces it.
 */
const MIN_GLIBC_VERSION = require('../package.json').lintro.minGlibcVersion;

/**
 * A glibc version the launcher can compare: `major.minor` with optional
 * further numeric components. Anything else (`"unknown"`, `"glibc 2.41"`,
 * `"2.x"`) is treated as an unknown C library, so the binary runs.
 */
const NUMERIC_VERSION = /^\d+\.\d+(?:\.\d+)*$/;

/**
 * Whether a version string is dotted numeric (see {@link NUMERIC_VERSION}).
 *
 * @param {unknown} version - Candidate version.
 * @returns {version is string} `true` when the version can be compared.
 */
function isNumericVersion(version) {
  return typeof version === 'string' && NUMERIC_VERSION.test(version);
}

/**
 * Compare two dotted numeric versions (`"2.9"` vs `"2.28"`). Both must pass
 * {@link isNumericVersion}; callers check first.
 *
 * @param {string} a - Left version.
 * @param {string} b - Right version.
 * @returns {number} Negative when `a < b`, positive when `a > b`, else `0`.
 */
function compareVersions(a, b) {
  const left = String(a).split('.').map(Number);
  const right = String(b).split('.').map(Number);
  const len = Math.max(left.length, right.length);
  for (let i = 0; i < len; i += 1) {
    const diff = (left[i] || 0) - (right[i] || 0);
    if (diff !== 0) {
      return diff;
    }
  }
  return 0;
}

/**
 * Identify the C library of the running Linux system.
 *
 * Reads Node's diagnostic report header, which exposes the glibc version the
 * process runs against (`glibcVersionRuntime`) without spawning anything or
 * assuming `ldd` exists. On musl that field is absent and the loaded shared
 * objects include an `ld-musl-*` loader. Network enumeration is switched off
 * for the duration of the call because it is the slow part of a report.
 *
 * The result is a refusal only when it is certain: a musl-linked runtime on
 * a system that also has a glibc loader (a glibc compat layer, or a musl
 * Node on a glibc host) is unknown, because the separate glibc binary may
 * still run there.
 *
 * @param {{report?: {getReport?: Function, excludeNetwork?: boolean}}} [proc] -
 *   Injectable `process` (testing).
 * @param {typeof import('fs')} [fsModule] - Injectable `fs` for the loader
 *   scan (testing).
 * @returns {{family: 'glibc', version: string} | {family: 'musl'} | null}
 *   `null` when the C library cannot be determined; callers must then let the
 *   binary run rather than block a system that may be fine.
 */
function detectLibc(proc, fsModule) {
  const fromReport = detectFromReport(proc || process);
  if (fromReport && fromReport.family === 'glibc') {
    // The runtime itself is glibc-linked. An unparseable version is unknown,
    // not old, and the loader scan cannot tell more than the runtime does.
    return isNumericVersion(fromReport.version) ? fromReport : null;
  }
  const loaders = scanLoaders(fsModule);
  if (loaders.glibc) {
    return null;
  }
  if ((fromReport && fromReport.family === 'musl') || loaders.musl) {
    return { family: 'musl' };
  }
  return null;
}

/**
 * Look for the dynamic loader files in the loader directories. Alpine ships
 * `ld-musl-*` and no `ld-linux-*`; a glibc system ships `ld-linux-*`. This is
 * the fallback for runtimes with no usable diagnostic report (bun reports
 * nothing on Alpine), and it confirms a musl report: a glibc loader on the
 * system means the glibc binary may run, so musl is not certain then.
 *
 * @param {typeof import('fs')} [fsModule] - Injectable `fs` (testing).
 * @returns {{musl: boolean, glibc: boolean}} Which loaders were found.
 */
function scanLoaders(fsModule) {
  const fs = fsModule || require('fs');
  /** @type {string[]} */
  let names = [];
  for (const dir of ['/lib', '/lib64', '/usr/lib']) {
    try {
      names = names.concat(fs.readdirSync(dir));
    } catch {
      // Directory absent or unreadable: nothing to learn from it.
    }
  }
  return {
    musl: names.some((n) => n.startsWith('ld-musl-')),
    glibc: names.some((n) => n.startsWith('ld-linux')),
  };
}

/**
 * Read the C library from Node's diagnostic report.
 *
 * @param {{report?: {getReport?: Function, excludeNetwork?: boolean}}} p - A
 *   `process`-shaped object.
 * @returns {{family: 'glibc', version: string} | {family: 'musl'} | null}
 *   The runtime's C library as the report states it (the glibc version is
 *   not validated here), or `null` when the report says nothing.
 */
function detectFromReport(p) {
  const report = p.report;
  if (!report || typeof report.getReport !== 'function') {
    return null;
  }
  const hadExcludeNetwork = report.excludeNetwork;
  let data;
  try {
    report.excludeNetwork = true;
    data = report.getReport();
  } catch {
    return null;
  } finally {
    try {
      report.excludeNetwork = hadExcludeNetwork;
    } catch {
      // Best effort: the setting only trims report cost.
    }
  }
  // Older Node versions return a JSON string.
  if (typeof data === 'string') {
    try {
      data = JSON.parse(data);
    } catch {
      return null;
    }
  }
  const header = data && data.header;
  if (header && typeof header.glibcVersionRuntime === 'string' && header.glibcVersionRuntime) {
    return { family: 'glibc', version: header.glibcVersionRuntime };
  }
  /** @type {unknown[]} */
  const objects = data && Array.isArray(data.sharedObjects) ? data.sharedObjects : [];
  if (objects.some((o) => typeof o === 'string' && /(?:^|\/)ld-musl-/.test(o))) {
    return { family: 'musl' };
  }
  return null;
}

/**
 * Explain why the prebuilt Linux binary cannot run on this C library.
 *
 * @param {string} platform - Value of `process.platform`.
 * @param {{family: string, version?: string} | null} libc - Result of
 *   {@link detectLibc}.
 * @returns {string | null} An actionable message, or `null` when the binary
 *   can run or the C library (or its version) is unknown.
 */
function libcProblem(platform, libc) {
  if (platform !== 'linux' || !libc) {
    return null;
  }
  const alternatives =
    'Install lintro from PyPI instead (`uv tool install lintro` or ' +
    '`pip install lintro`), or run the Docker image ' +
    '(`docker run --rm -v $(pwd):/code ghcr.io/lgtm-hq/py-lintro:latest check`).';
  if (libc.family === 'musl') {
    return (
      `lintro: the prebuilt Linux binary needs glibc ${MIN_GLIBC_VERSION} or newer, ` +
      `but this system uses musl libc (for example Alpine). ${alternatives}`
    );
  }
  if (
    libc.family === 'glibc' &&
    isNumericVersion(libc.version) &&
    compareVersions(libc.version, MIN_GLIBC_VERSION) < 0
  ) {
    return (
      `lintro: the prebuilt Linux binary needs glibc ${MIN_GLIBC_VERSION} or newer, ` +
      `but this system has glibc ${libc.version}. ${alternatives}`
    );
  }
  return null;
}

/**
 * Resolve the scoped package name for a platform/arch pair.
 *
 * @param {string} platform - Value of `process.platform` (e.g. `"darwin"`).
 * @param {string} arch - Value of `process.arch` (e.g. `"arm64"`).
 * @returns {string | null} The scoped package name, or `null` when the
 *   platform is unsupported.
 */
function packageForPlatform(platform, arch) {
  const key = `${platform}-${arch}`;
  return Object.prototype.hasOwnProperty.call(PLATFORM_PACKAGES, key)
    ? PLATFORM_PACKAGES[key]
    : null;
}

/**
 * Explain why a platform has no npm binary and where to install from.
 *
 * @param {string} platform - Value of `process.platform` (e.g. `"darwin"`).
 * @param {string} arch - Value of `process.arch` (e.g. `"x64"`).
 * @returns {string | null} A one-line pointer to another install route, or
 *   `null` when the platform has none documented.
 */
function unsupportedPlatformHint(platform, arch) {
  const key = `${platform}-${arch}`;
  return Object.prototype.hasOwnProperty.call(UNSUPPORTED_PLATFORM_HINTS, key)
    ? UNSUPPORTED_PLATFORM_HINTS[key]
    : null;
}

/**
 * List of platform keys supported by the current distribution.
 *
 * @returns {string[]} Supported `${platform}-${arch}` keys.
 */
function supportedPlatforms() {
  return Object.keys(PLATFORM_PACKAGES);
}

/**
 * Resolve the absolute path to the lintro binary for the running platform.
 *
 * @param {NodeJS.Require} [requireFn] - Injectable `require` used to resolve
 *   the platform package (defaults to this module's `require`).
 * @param {string} [platform] - Override for `process.platform` (testing).
 * @param {string} [arch] - Override for `process.arch` (testing).
 * @param {{family: string, version?: string} | null} [libc] - Override for
 *   the detected C library (testing); `null` means unknown.
 * @returns {string} Absolute path to the binary.
 * @throws {Error} When the platform is unsupported, the C library is musl or
 *   an older glibc than {@link MIN_GLIBC_VERSION}, or the platform package
 *   is not installed.
 */
function resolveBinary(requireFn, platform, arch, libc) {
  const req = requireFn || require;
  const plat = platform || process.platform;
  const cpu = arch || process.arch;
  const pkg = packageForPlatform(plat, cpu);

  if (!pkg) {
    const hint = unsupportedPlatformHint(plat, cpu);
    throw new Error(
      `lintro: unsupported platform ${plat}-${cpu}. ` +
        (hint ? `${hint} ` : '') +
        `Supported platforms: ${supportedPlatforms().join(', ')}.`
    );
  }

  // Check the C library before requiring the package: npm skips the glibc
  // package on musl (its `libc` field), so the require below would only say
  // "not installed" and hide the real reason.
  if (plat === 'linux') {
    const problem = libcProblem(plat, libc === undefined ? detectLibc() : libc);
    if (problem) {
      throw new Error(problem);
    }
  }

  let mod;
  try {
    mod = req(pkg);
  } catch (caught) {
    const err = /** @type {NodeJS.ErrnoException} */ (caught);
    if (err && err.code !== 'MODULE_NOT_FOUND') {
      throw err;
    }
    throw new Error(
      `lintro: the platform package "${pkg}" is not installed. ` +
        'This usually means optional dependencies were skipped during ' +
        'install, or the lockfile was generated on a different OS and ' +
        "omits this platform's package (see npm/cli#4828). Reinstall with " +
        'optional dependencies enabled (e.g. `npm install @lgtm-hq/lintro` ' +
        'or `bun add @lgtm-hq/lintro`), or refresh the lockfile on this ' +
        'platform ' +
        `(e.g. \`npm install --force\`). Cause: ${err.message}`
    );
  }

  if (!mod || typeof mod.path !== 'string') {
    throw new Error(`lintro: platform package "${pkg}" did not export a binary path.`);
  }
  return mod.path;
}

/**
 * Make sure the platform binary carries its executable bit.
 *
 * The publish pipeline hands the staged package set between jobs as a
 * workflow artifact, and that zip drops file modes: every file lands as
 * 0644, so the tarball npm publishes can ship the binary without `+x`.
 * npm only restores modes for a package's own `bin` entries, and the
 * platform packages declare none, so the launcher repairs it here. A
 * binary that is already executable is left untouched.
 *
 * @param {string} binaryPath - Absolute path to the platform binary.
 * @param {typeof import('fs')} [fsModule] - Injectable `fs` (testing).
 * @returns {boolean} `true` when the mode had to be repaired.
 * @throws {Error} When the binary is not executable and cannot be made so.
 */
function ensureExecutable(binaryPath, fsModule) {
  const fs = fsModule || require('fs');
  try {
    fs.accessSync(binaryPath, fs.constants.X_OK);
    return false;
  } catch {
    // Not executable (or not accessible): fall through to the repair.
  }
  // Repair through a descriptor opened without following symlinks, so the
  // mode change lands on the file that was inspected: a tampered platform
  // package or a race cannot redirect it to another path.
  const flags = fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0);
  let fd;
  try {
    fd = fs.openSync(binaryPath, flags);
  } catch (caught) {
    const err = /** @type {NodeJS.ErrnoException} */ (caught);
    if (err.code === 'ENOENT') {
      throw new Error(`lintro: the platform binary at "${binaryPath}" is missing`);
    }
    if (err.code === 'ELOOP') {
      throw new Error(
        `lintro: the platform binary at "${binaryPath}" is a symlink; ` +
          'refusing to change its mode'
      );
    }
    throw new Error(
      `lintro: the platform binary at "${binaryPath}" could not be opened: ${err.message}`
    );
  }
  try {
    if (!fs.fstatSync(fd).isFile()) {
      throw new Error(
        `lintro: the platform binary at "${binaryPath}" is not a regular file; ` +
          'refusing to change its mode'
      );
    }
    try {
      fs.fchmodSync(fd, 0o755);
    } catch (caught) {
      const err = /** @type {Error} */ (caught);
      throw new Error(
        `lintro: the platform binary at "${binaryPath}" is not executable ` +
          `and could not be made executable: ${err.message}`
      );
    }
  } finally {
    fs.closeSync(fd);
  }
  return true;
}

module.exports = {
  PLATFORM_PACKAGES,
  UNSUPPORTED_PLATFORM_HINTS,
  MIN_GLIBC_VERSION,
  compareVersions,
  detectLibc,
  libcProblem,
  packageForPlatform,
  unsupportedPlatformHint,
  supportedPlatforms,
  resolveBinary,
  ensureExecutable,
};
