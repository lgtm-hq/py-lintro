'use strict';

const { describe, it, expect } = require('bun:test');
const {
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
} = require('../lib/resolve.js');

describe('packageForPlatform', () => {
  it('maps every supported platform to its scoped package', () => {
    expect(packageForPlatform('darwin', 'arm64')).toBe('@lgtm-hq/lintro-darwin-arm64');
    expect(packageForPlatform('linux', 'arm64')).toBe('@lgtm-hq/lintro-linux-arm64');
    expect(packageForPlatform('linux', 'x64')).toBe('@lgtm-hq/lintro-linux-x64');
  });

  it('returns null for unsupported platforms', () => {
    expect(packageForPlatform('darwin', 'x64')).toBeNull();
    expect(packageForPlatform('win32', 'x64')).toBeNull();
    expect(packageForPlatform('linux', 'ia32')).toBeNull();
    expect(packageForPlatform('freebsd', 'arm64')).toBeNull();
  });

  it('is not fooled by prototype keys', () => {
    expect(packageForPlatform('constructor', 'x64')).toBeNull();
    expect(packageForPlatform('__proto__', 'x64')).toBeNull();
  });
});

describe('unsupportedPlatformHint', () => {
  it('points Intel Macs at Homebrew and PyPI', () => {
    const hint = unsupportedPlatformHint('darwin', 'x64');
    expect(hint).toContain('brew install lintro');
    expect(hint).toContain('pip install lintro');
  });

  it('recommends Homebrew over the PyPI route on Intel Macs', () => {
    const hint = unsupportedPlatformHint('darwin', 'x64');
    expect(hint).toContain('recommended route');
    // The recommendation must come before the PyPI alternative it outranks.
    expect(hint.indexOf('brew install lintro')).toBeLessThan(hint.indexOf('pip install lintro'));
  });

  it('warns that the Intel PyPI route builds cryptography from source', () => {
    const hint = unsupportedPlatformHint('darwin', 'x64');
    expect(hint).toContain('cryptography from source');
    expect(hint).toContain('Rust toolchain');
  });

  it('returns null for platforms with no documented alternative', () => {
    expect(unsupportedPlatformHint('win32', 'x64')).toBeNull();
    expect(unsupportedPlatformHint('constructor', 'x64')).toBeNull();
  });

  it('never hints for a platform that ships a binary', () => {
    for (const key of Object.keys(UNSUPPORTED_PLATFORM_HINTS)) {
      expect(PLATFORM_PACKAGES).not.toHaveProperty(key);
    }
  });
});

describe('supportedPlatforms', () => {
  it('lists exactly the three documented platforms', () => {
    expect(supportedPlatforms().sort()).toEqual(['darwin-arm64', 'linux-arm64', 'linux-x64']);
  });

  it('matches the PLATFORM_PACKAGES keys', () => {
    expect(supportedPlatforms().sort()).toEqual(Object.keys(PLATFORM_PACKAGES).sort());
  });
});

const GLIBC_OK = { family: 'glibc', version: MIN_GLIBC_VERSION };

describe('compareVersions', () => {
  it('orders dotted versions numerically, not lexically', () => {
    expect(compareVersions('2.27', '2.28')).toBeLessThan(0);
    expect(compareVersions('2.9', '2.28')).toBeLessThan(0);
    expect(compareVersions('2.100', '2.28')).toBeGreaterThan(0);
    expect(compareVersions('3.0', '2.28')).toBeGreaterThan(0);
    expect(compareVersions('10.0', '9.99')).toBeGreaterThan(0);
  });

  it('treats missing trailing parts as zero', () => {
    expect(compareVersions('2.28', '2.28.0')).toBe(0);
    expect(compareVersions('2.28.1', '2.28')).toBeGreaterThan(0);
  });
});

describe('detectLibc', () => {
  const fakeFs = (entries) => ({
    readdirSync: (dir) => {
      if (!(dir in entries)) {
        throw new Error('ENOENT');
      }
      return entries[dir];
    },
  });
  const noLoaders = fakeFs({});
  const fakeProcess = (data) => ({ report: { excludeNetwork: false, getReport: () => data } });

  it('reads the glibc version from the report header', () => {
    const proc = fakeProcess({ header: { glibcVersionRuntime: '2.35' }, sharedObjects: [] });
    expect(detectLibc(proc, noLoaders)).toEqual({ family: 'glibc', version: '2.35' });
  });

  it('accepts a report delivered as a JSON string', () => {
    const proc = fakeProcess(JSON.stringify({ header: { glibcVersionRuntime: '2.39' } }));
    expect(detectLibc(proc, noLoaders)).toEqual({ family: 'glibc', version: '2.39' });
  });

  it('recognises musl from the loaded shared objects', () => {
    const proc = fakeProcess({
      header: {},
      sharedObjects: ['/usr/bin/node', '/lib/ld-musl-x86_64.so.1'],
    });
    expect(detectLibc(proc, noLoaders)).toEqual({ family: 'musl' });
  });

  it('returns null when the C library cannot be told', () => {
    expect(
      detectLibc(fakeProcess({ header: {}, sharedObjects: ['/usr/bin/node'] }), noLoaders)
    ).toBeNull();
    expect(detectLibc({}, noLoaders)).toBeNull();
    expect(detectLibc({ report: {} }, noLoaders)).toBeNull();
  });

  it('returns null when the report throws or is not JSON', () => {
    const throwing = {
      report: {
        getReport: () => {
          throw new Error('no report');
        },
      },
    };
    expect(detectLibc(throwing, noLoaders)).toBeNull();
    expect(detectLibc(fakeProcess('not json'), noLoaders)).toBeNull();
  });

  it('restores the report network setting after reading it', () => {
    const proc = fakeProcess({ header: { glibcVersionRuntime: '2.38' } });
    detectLibc(proc, noLoaders);
    expect(proc.report.excludeNetwork).toBe(false);
  });

  it('falls back to the loader files when the report says nothing (bun on Alpine)', () => {
    const alpine = fakeFs({ '/lib': ['ld-musl-x86_64.so.1', 'libc.musl-x86_64.so.1'] });
    expect(detectLibc({}, alpine)).toEqual({ family: 'musl' });
  });

  it('does not call a system musl when a glibc loader is present too', () => {
    const both = fakeFs({ '/lib': ['ld-musl-x86_64.so.1'], '/lib64': ['ld-linux-x86-64.so.2'] });
    expect(detectLibc({}, both)).toBeNull();
  });

  it('prefers the report over the loader files', () => {
    const proc = fakeProcess({ header: { glibcVersionRuntime: '2.38' } });
    const alpine = fakeFs({ '/lib': ['ld-musl-x86_64.so.1'] });
    expect(detectLibc(proc, alpine)).toEqual({ family: 'glibc', version: '2.38' });
  });

  // A version that does not parse is unknown, not old: refusing would block a
  // system that may be fine (the old comparison turned "unknown" into 0.0).
  for (const version of ['unknown', 'glibc 2.41', '2.x']) {
    it(`lets the binary run when the report gives glibc version "${version}"`, () => {
      const proc = fakeProcess({ header: { glibcVersionRuntime: version } });
      const alpine = fakeFs({ '/lib': ['ld-musl-x86_64.so.1'] });
      const libc = detectLibc(proc, alpine);
      expect(libc).toBeNull();
      expect(libcProblem('linux', libc)).toBeNull();
      expect(libcProblem('linux', { family: 'glibc', version })).toBeNull();
      expect(resolveBinary(() => ({ path: '/bin/lintro' }), 'linux', 'x64', libc)).toBe(
        '/bin/lintro'
      );
    });
  }

  it('lets the binary run when the runtime is musl but a glibc loader exists too', () => {
    const proc = fakeProcess({ header: {}, sharedObjects: ['/lib/ld-musl-x86_64.so.1'] });
    const both = fakeFs({ '/lib': ['ld-musl-x86_64.so.1'], '/lib64': ['ld-linux-x86-64.so.2'] });
    const libc = detectLibc(proc, both);
    expect(libc).toBeNull();
    expect(resolveBinary(() => ({ path: '/bin/lintro' }), 'linux', 'x64', libc)).toBe(
      '/bin/lintro'
    );
  });

  it('refuses a musl runtime when no glibc loader is on the system', () => {
    const proc = fakeProcess({ header: {}, sharedObjects: ['/lib/ld-musl-aarch64.so.1'] });
    const alpine = fakeFs({ '/lib': ['ld-musl-aarch64.so.1'] });
    expect(detectLibc(proc, alpine)).toEqual({ family: 'musl' });
  });

  it('does not take a shared object merely named after musl for the musl loader', () => {
    const proc = fakeProcess({ header: {}, sharedObjects: ['/opt/libmusl-helper.so'] });
    expect(detectLibc(proc, noLoaders)).toBeNull();
  });
});

describe('libcProblem', () => {
  it('uses the minimum glibc version shipped in the manifest', () => {
    expect(MIN_GLIBC_VERSION).toBe(require('../package.json').lintro.minGlibcVersion);
  });

  it('names musl and points at pip/uv and Docker', () => {
    const message = libcProblem('linux', { family: 'musl' });
    expect(message).toContain('musl');
    expect(message).toContain('uv tool install lintro');
    expect(message).toContain('pip install lintro');
    expect(message).toContain('docker run');
  });

  // Neighbours of the floor, whatever it is: 2.27 / 2.28 / 2.29 today.
  const [major, minor] = MIN_GLIBC_VERSION.split('.').map(Number);

  for (const version of [`${major}.${minor - 1}`, `${major}.${minor - 1}.99`, `${major}.9`]) {
    it(`refuses glibc ${version}, below the floor, naming both versions`, () => {
      const message = libcProblem('linux', { family: 'glibc', version });
      expect(message).toContain(`glibc ${MIN_GLIBC_VERSION} or newer`);
      expect(message).toContain(`this system has glibc ${version}.`);
      expect(message).toContain('uv tool install lintro');
      expect(message).toContain('docker run');
    });
  }

  for (const version of [
    MIN_GLIBC_VERSION,
    `${MIN_GLIBC_VERSION}.1`,
    `${major}.${minor + 1}`,
    `${major}.100`,
    `${major + 1}.0`,
  ]) {
    it(`accepts glibc ${version}, at or above the floor`, () => {
      expect(libcProblem('linux', { family: 'glibc', version })).toBeNull();
    });
  }

  // Debian 12 and Ubuntu 22.04, which v0.195.0's launcher refused (#3908).
  for (const version of ['2.35', '2.36']) {
    it(`accepts the supported distributions on glibc ${version}`, () => {
      expect(libcProblem('linux', { family: 'glibc', version })).toBeNull();
    });
  }

  it('lets an unknown C library through', () => {
    expect(libcProblem('linux', null)).toBeNull();
  });

  it('ignores the C library on other platforms', () => {
    expect(libcProblem('darwin', { family: 'musl' })).toBeNull();
  });
});

describe('resolveBinary', () => {
  it('refuses musl before looking for the platform package', () => {
    let required = false;
    const fakeRequire = () => {
      required = true;
      return { path: 'x' };
    };
    expect(() => resolveBinary(fakeRequire, 'linux', 'x64', { family: 'musl' })).toThrow(/musl/);
    expect(required).toBe(false);
  });

  it('refuses a glibc older than the floor on arm64 too', () => {
    expect(() =>
      resolveBinary(() => ({ path: 'x' }), 'linux', 'arm64', { family: 'glibc', version: '2.17' })
    ).toThrow(/glibc 2\.17/);
  });

  it('does not run the Linux check for macOS', () => {
    const result = resolveBinary(() => ({ path: '/mac/bin/lintro' }), 'darwin', 'arm64', {
      family: 'musl',
    });
    expect(result).toBe('/mac/bin/lintro');
  });

  it('returns the path exported by the resolved platform package', () => {
    const fakeRequire = (name) => {
      expect(name).toBe('@lgtm-hq/lintro-linux-x64');
      return { path: '/somewhere/node_modules/@lgtm-hq/lintro-linux-x64/bin/lintro' };
    };
    const result = resolveBinary(fakeRequire, 'linux', 'x64', GLIBC_OK);
    expect(result).toBe('/somewhere/node_modules/@lgtm-hq/lintro-linux-x64/bin/lintro');
  });

  it('throws a helpful error for unsupported platforms', () => {
    expect(() => resolveBinary(() => ({ path: 'x' }), 'win32', 'x64')).toThrow(
      /unsupported platform win32-x64/
    );
  });

  it('points Intel Macs at Homebrew or PyPI instead of a bare failure', () => {
    let message = '';
    try {
      resolveBinary(() => ({ path: 'x' }), 'darwin', 'x64');
    } catch (err) {
      message = err.message;
    }
    expect(message).toMatch(/unsupported platform darwin-x64/);
    expect(message).toContain('brew install lintro');
    expect(message).toContain('pip install lintro');
    expect(message).toContain('Supported platforms: darwin-arm64, linux-arm64, linux-x64.');
  });

  it('leaves the Intel hint off unsupported platforms that have none', () => {
    let message = '';
    try {
      resolveBinary(() => ({ path: 'x' }), 'linux', 'riscv64', GLIBC_OK);
    } catch (err) {
      message = err.message;
    }
    expect(message).toMatch(/unsupported platform linux-riscv64/);
    expect(message).not.toContain('Intel Macs');
    expect(message).not.toContain('brew install lintro');
    expect(message).not.toContain('pip install lintro');
    expect(message).toContain('Supported platforms: darwin-arm64, linux-arm64, linux-x64.');
  });

  const moduleNotFoundRequire = () => {
    const err = new Error('Cannot find module');
    err.code = 'MODULE_NOT_FOUND';
    throw err;
  };

  it('throws when the platform package is not installed', () => {
    expect(() => resolveBinary(moduleNotFoundRequire, 'darwin', 'arm64')).toThrow(
      /platform package "@lgtm-hq\/lintro-darwin-arm64" is not installed/
    );
  });

  it('mentions the cross-platform lockfile pitfall when not installed', () => {
    expect(() => resolveBinary(moduleNotFoundRequire, 'linux', 'x64', GLIBC_OK)).toThrow(
      /lockfile was generated on a different OS/
    );
  });

  it('rethrows non-MODULE_NOT_FOUND errors unchanged', () => {
    const brokenPackageRequire = () => {
      throw new Error('boom from inside the platform package');
    };
    expect(() => resolveBinary(brokenPackageRequire, 'linux', 'x64', GLIBC_OK)).toThrow(
      /boom from inside the platform package/
    );
  });

  it('throws when the platform package exports no path', () => {
    const badRequire = () => ({});
    expect(() => resolveBinary(badRequire, 'darwin', 'arm64')).toThrow(
      /did not export a binary path/
    );
  });
});

describe('ensureExecutable', () => {
  const X_OK = 1;

  const FD = 7;
  const fakeFs = ({ executable, chmodError, openError, directory }) => {
    const calls = [];
    return {
      calls,
      constants: { X_OK, O_RDONLY: 0, O_NOFOLLOW: 0x100 },
      accessSync(path, mode) {
        calls.push(['accessSync', path, mode]);
        if (!executable) {
          const err = new Error('EACCES: permission denied');
          err.code = 'EACCES';
          throw err;
        }
      },
      openSync(path, flags) {
        calls.push(['openSync', path, flags]);
        if (openError) {
          const err = new Error(`${openError}: open failed`);
          err.code = openError;
          throw err;
        }
        return FD;
      },
      fstatSync(fd) {
        calls.push(['fstatSync', fd]);
        return { isFile: () => !directory };
      },
      fchmodSync(fd, mode) {
        calls.push(['fchmodSync', fd, mode]);
        if (chmodError) {
          throw chmodError;
        }
      },
      closeSync(fd) {
        calls.push(['closeSync', fd]);
      },
    };
  };

  const chmodCalls = (fs) => fs.calls.filter(([name]) => name === 'fchmodSync');

  it('refuses to chmod a symlink (open without following links fails with ELOOP)', () => {
    const fs = fakeFs({ executable: false, openError: 'ELOOP' });
    expect(() => ensureExecutable('/bin/x', fs)).toThrow(/is a symlink/);
    expect(chmodCalls(fs)).toEqual([]);
  });

  it('refuses to chmod something that is not a regular file, and closes the descriptor', () => {
    const fs = fakeFs({ executable: false, directory: true });
    expect(() => ensureExecutable('/bin/x', fs)).toThrow(/not a regular file/);
    expect(chmodCalls(fs)).toEqual([]);
    expect(fs.calls.at(-1)).toEqual(['closeSync', FD]);
  });

  it('reports a missing binary distinctly', () => {
    const fs = fakeFs({ executable: false, openError: 'ENOENT' });
    expect(() => ensureExecutable('/bin/x', fs)).toThrow(/is missing/);
    expect(chmodCalls(fs)).toEqual([]);
  });

  it('reports other open failures as such, not as a missing binary', () => {
    const fs = fakeFs({ executable: false, openError: 'EACCES' });
    expect(() => ensureExecutable('/bin/x', fs)).toThrow(/could not be opened: EACCES/);
    expect(chmodCalls(fs)).toEqual([]);
  });

  it('leaves an executable binary untouched', () => {
    const fs = fakeFs({ executable: true });
    expect(ensureExecutable('/bin/x', fs)).toBe(false);
    expect(fs.calls).toEqual([['accessSync', '/bin/x', X_OK]]);
  });

  it('restores 0755 when the binary lost its exec bit', () => {
    // The artifact handoff between publish jobs lands every file as 0644.
    const fs = fakeFs({ executable: false });
    expect(ensureExecutable('/bin/x', fs)).toBe(true);
    expect(fs.calls).toEqual([
      ['accessSync', '/bin/x', X_OK],
      ['openSync', '/bin/x', 0x100],
      ['fstatSync', FD],
      ['fchmodSync', FD, 0o755],
      ['closeSync', FD],
    ]);
  });

  it('throws a helpful error when the mode cannot be repaired', () => {
    const fs = fakeFs({ executable: false, chmodError: new Error('EROFS: read-only file system') });
    expect(() => ensureExecutable('/ro/bin/x', fs)).toThrow(
      /platform binary at "\/ro\/bin\/x" is not executable and could not be made executable: EROFS/
    );
  });
});
