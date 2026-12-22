# Trivy Tool Analysis

## Overview

[Trivy](https://trivy.dev/) is Aqua Security's scanner for vulnerable dependencies, IaC
misconfigurations, secrets and licenses. Lintro wraps its filesystem mode (`trivy fs`)
on the working tree. The plugin is **opt-in**: osv-scanner stays the default lockfile
scanner, and a default `lintro check` skips Trivy until the config enables it. This
analysis compares Lintro's wrapper with the native CLI.

## Core Tool Capabilities

- **Targets**: filesystem, repository, container image, Kubernetes, cloud accounts and
  SBOMs
- **Scanners**: `vuln`, `misconfig`, `secret`, `license` (filesystem default:
  `vuln,secret`)
- **Policy**: `trivy.yaml` (scanners, severity, skip-dirs, exit code, ignore file) and
  `.trivyignore` / `.trivyignore.yaml` (ids, `exp:` dates, statements)
- **Output formats**: `table`, `json`, `sarif`, `cyclonedx`, `spdx`, templates
- **Databases**: a vulnerability database (and a Java database) downloaded on first use
  into `TRIVY_CACHE_DIR`; misconfiguration checks download a check bundle

## Lintro Implementation Analysis

### ✅ Preserved Features

- ✅ Every scanner Trivy runs in `fs` mode: vulnerabilities, misconfigurations, secrets
  and licenses all become issues
- ✅ All policy from `trivy.yaml`, `.trivy.yaml` and the ignore file they name
  (`.trivyignore` by default), applied by Trivy itself
- ✅ Trivy's own target discovery (lockfiles, IaC files, every file for secrets)
- ✅ Five-level severity (CRITICAL, HIGH, MEDIUM, LOW, UNKNOWN) kept on each issue

### ⚠️ Defaults and Notes

- ⚠️ **Opt-in**: `default_enabled=False`. Enable with `tools: { trivy: true }`,
  `execution.enabled_tools`, or `--tools trivy`
- ⚠️ **Pure pass-through**: lintro adds only `--format json --quiet --show-suppressed`,
  plus `--config .trivy.yaml` when that is the config present (Trivy looks for
  `trivy.yaml` alone); it never passes `--scanners`, `--severity`, `--skip-dirs`,
  `--ignorefile` or `--exit-code`. The target comes last, after `--` and with a leading
  `./`, so a directory named like an option (`--help`) is scanned as a directory
- ⚠️ Trivy runs as you would run it by hand: from the directory that holds your Trivy
  config, with the scanned directory as a relative target. That policy root is the
  nearest directory at or above the scanned one, up to the project root, that holds
  `trivy.yaml`, `.trivy.yaml` or `.trivyignore`; with none, it is the scanned directory
  itself and Trivy scans `.`. Trivy reads its config, the ignore file and everything
  they reference (`secret.config`, the default `trivy-secret.yaml`, path-qualified
  `skip-dirs`) itself, so they resolve exactly as natively. lintro reads the ignore file
  only to report what it suppressed
- ⚠️ An ignore file that a setting names explicitly (`ignorefile:` in the config, even
  as `.trivyignore`, or `TRIVY_IGNOREFILE`) and that is missing or not a regular file
  makes that directory's scan incomplete, naming the file. An ignore file outside the
  project is still read by Trivy, but lintro does not report its rules
- ⚠️ Scans each requested directory separately, never their common parent; refuses the
  whole run when an input has a symlink component (inside or outside the project, even
  one a later `..` cancels), does not exist, or is neither a directory nor a regular
  file. Pass the real path instead. The refusal comes before Trivy starts at all, even
  before `trivy --version`
- ⚠️ Relative inputs start at the real current directory, so a checkout reached through
  a symlink works for them. `$PWD` is never read: an absolute input is walked from `/`
  exactly as typed, so an absolute path spelled through a symlinked checkout (for
  example `"$PWD/src"` there) is refused; use `src` or the real path. Only root-owned
  `/tmp`, `/var` and `/etc` links (macOS) are resolved in an absolute input
- ⚠️ A file input scans its directory. If an input, a directory above it, or its ignore
  file is replaced before its scan starts, that directory is not scanned and the run is
  incomplete; lintro never falls back to the parent directory. Once Trivy has started,
  renaming or swapping names changes nothing it scans (see below)
- ⚠️ A directory named outside the current directory (such as `../outside`) is reported
  as `../outside/...` on screen (table formats, formatted JSON, GitHub annotations), as
  Ruff does. SARIF artifact URIs, the raw JSON results and the report files keep the
  absolute path. Both name the same file
- ⚠️ Bypasses lintro's file discovery; `.lintro-ignore` and `--exclude` filter the
  reported targets afterwards. Use `scan.skip-dirs` to keep Trivy out of a directory
- ⚠️ Default timeout 300 seconds (a first run downloads the database)
- ⚠️ A non-zero exit beside findings (from `exit-code` in `trivy.yaml`) is a normal
  verdict; a non-zero exit with no finding is an incomplete run

### 🔒 What lintro guarantees about the scanned directory

lintro guarantees that Trivy runs in the policy root that was validated when the run
started, whatever happens to names above it. Every directory from `/` through the policy
root down to the scanned directory is opened one component at a time with `O_NOFOLLOW`,
held by descriptor and checked against the device and inode seen when the inputs were
checked. Trivy is started inside the held policy root by a small launcher process that
calls `fchdir` and then becomes Trivy, so no Python code runs between fork and exec in
lintro's threaded process. After Trivy exits, the relative target must still lead to the
held scanned directory, or that scan is incomplete. Someone who can rename or modify
things inside the project tree during the scan is out of scope: they could equally edit
`trivy.yaml` or `.trivyignore`.

This needs `dir_fd`, `O_NOFOLLOW` and `fchdir` (Linux, macOS and other POSIX systems).
Windows has none of them, so lintro refuses to run Trivy there rather than fall back to
path checks that cannot give the guarantee.

The standalone lintro binary has no Python interpreter to start the launcher with, so it
runs its own extracted program again (Nuitka's `__compiled__.process_exe`, not the
onefile bootstrapper, which would stay as a second process). That program enters the
held directory and becomes Trivy, so the process a timeout stops is Trivy's. A build
with no such program reports the run as incomplete and points to the Python package or
the Docker image. The release jobs scan a secret and time out a hanging scanner through
every built binary (`scripts/build/drive_trivy_gate.py`).

### 🔒 Missing vulnerability database: fail-closed

The `lintro-tools` image installs the checksum-verified Trivy binary only, with no
database. When Trivy cannot load or download the database it prints
`FATAL ... DB error ...` and no report. Lintro reports that run as **incomplete**
(`execution_failed`, unknown inspection, never baseline-eligible), naming the fix:

- fetch the database with network access: `trivy fs --download-db-only .`
- or point `TRIVY_CACHE_DIR` at a cache that already holds it, with
  `db: skip-update: true` in `trivy.yaml` for offline runs

A run with no report, a report lintro cannot fully parse, or an unexplained error exit
is incomplete in the same way. An unknown result never reads as zero findings.

### 🔇 Suppressions

Lintro runs with `--show-suppressed`, so Trivy lists the findings it suppressed in
`ExperimentalModifiedFindings`. Each one is reported in the suppression table and the
JSON `suppressions` metadata as `active`, with its target, source (`.trivyignore`, a VEX
file) and reason; it does not fail the check. Lintro also reads the ignore file Trivy
used (`.trivyignore`, or `ignorefile` from `trivy.yaml`, text or YAML format) and flags
entries that matched nothing as `stale` and lapsed `exp:` entries as `expired`; an entry
whose file a failed or rejected scan also used is `not_evaluated`. Lintro reads that
file only through the planned scan root, once per real file, and only keeps its entries
from scans that finished. This mirrors osv-scanner's `.osv-scanner.toml` classification
without a second scan.

### Native JSON vs SARIF (fidelity checklist)

The checklist in `docs/design/sarif-ingestion-evaluation.md` was applied to Trivy 0.77.0
output from the same run (`--format json` and `--format sarif`, both with
`--show-suppressed`). **SARIF is lossy for Trivy**, so Lintro uses a native JSON parser
(`lintro/parsers/trivy/`):

| Signal                            | Native JSON                                     | Trivy SARIF                                        |
| --------------------------------- | ----------------------------------------------- | -------------------------------------------------- |
| Suppressed findings               | `ExperimentalModifiedFindings` with source      | **Dropped** (absent even with `--show-suppressed`) |
| Severity                          | 5 levels                                        | 3 levels: CRITICAL and HIGH both `error`           |
| Package, installed, fixed version | `PkgName`, `InstalledVersion`, `FixedVersion`   | Prose inside `message.text`                        |
| Vendor advisory ids               | `VendorIDs` (GHSA)                              | Not a structured field                             |
| CVSS                              | Per-vendor `CVSS` (lintro keeps the highest v3) | One score in rule `properties`                     |
| References                        | `PrimaryURL` + `References`                     | `helpUri` only                                     |
| Vulnerability id, title           | `VulnerabilityID`, `Title`                      | `ruleId`, rule `shortDescription` (preserved)      |

### 🚀 Enhancements

- ✅ `TrivyIssue` carries finding type, rule id, severity, title, package, installed and
  fixed versions, highest CVSS v3 score, vendor ids, primary URL and references
- ✅ Doc links to the Aqua Vulnerability Database for CVE and check ids
- ✅ Secret findings never copy the matched text into lintro's output
- ✅ Suppression reporting with Active/Stale/Expired classification

## Usage Comparison

### Core Trivy

```bash
trivy fs --scanners vuln,misconfig,secret .
trivy fs --format json --show-suppressed .
```

### Lintro Wrapper

```bash
# One run without opting in
lintro check --tools trivy

# Opt in for every run (.lintro-config.yaml)
# tools:
#   trivy: true
```

## Configuration Strategy

- Policy lives in `trivy.yaml` and `.trivyignore`; lintro has no Trivy policy option
- The only lintro option is `timeout`
- `TRIVY_CACHE_DIR` and other `TRIVY_*` environment variables reach Trivy unchanged

## ⚠️ Limited/Missing Features

- ⚠️ Image, Kubernetes, cloud and SBOM targets are out of scope (they have no
  working-directory input); image scanning stays a CI concern
- ⚠️ The database is never bundled in the tools image
- ⚠️ Overlaps osv-scanner on lockfile vulnerabilities; Trivy's in-repo differentiators
  are misconfiguration, secret and license scanning in one binary

## Recommendations

- Keep osv-scanner as the default dependency scanner; opt in to Trivy when you want IaC
  misconfiguration, secret or license scanning from one tool
- In CI, cache `TRIVY_CACHE_DIR` between runs, or run `trivy fs --download-db-only .`
  before `lintro check`
