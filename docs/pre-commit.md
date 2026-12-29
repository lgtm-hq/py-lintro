# Pre-commit Integration

Lintro ships hook definitions for the [pre-commit](https://pre-commit.com) framework so
you can run quality checks and formatting automatically before every commit in **your
own** repository.

> This is opt-in. Adding lintro to your `.pre-commit-config.yaml` is entirely up to you
> — py-lintro itself does not enforce pre-commit.

The default hooks use your **system-installed lintro** (`language: system`). Lintro is
written in Python but it's not a Python-only tool: it drives native binaries such as
`hadolint` and `shellcheck` that a pip-isolated hook environment cannot provide, so a
system install gives you the full tool set.

## Quick Start

1. Install lintro so it is on your `PATH` (once, per machine):

   ```bash
   uv tool install lintro
   # or: brew tap lgtm-hq/tap && brew install lintro
   # or: npm install -g @lgtm-hq/lintro
   ```

2. Install the pre-commit framework (once, per machine):

   ```bash
   pip install pre-commit
   # or: uv tool install pre-commit
   ```

3. Add lintro to your project's `.pre-commit-config.yaml`:

   ```yaml
   repos:
     - repo: https://github.com/lgtm-hq/py-lintro
       rev: v0.69.0 # pin to a released tag
       hooks:
         - id: lintro-check
   ```

4. Install the git hook and run it:

   ```bash
   pre-commit install       # wire lintro into your git commit flow
   pre-commit run --all-files
   ```

From now on, `git commit` runs `lintro check` against your staged files and blocks the
commit if any issues are found.

## Available Hooks

| Hook ID                | Runs                                  | Environment                                  |
| ---------------------- | ------------------------------------- | -------------------------------------------- |
| `lintro-check`         | `lintro check`                        | System lintro (full tool set) — **default**  |
| `lintro-check-strict`  | `lintro check --strict-missing-tools` | System lintro; every selected tool must run  |
| `lintro-format`        | `lintro format`                       | System lintro (full tool set) — **default**  |
| `lintro-check-python`  | `lintro check`                        | Isolated env; native tools only if on `PATH` |
| `lintro-format-python` | `lintro format`                       | Isolated env; native tools only if on `PATH` |

All hooks pass the staged filenames to lintro, so only the files you are committing are
inspected. lintro applies each underlying tool only to the file types it supports, so a
mixed set of staged files is fine.

### When a tool cannot run

A tool cannot run when it is not installed, is older than lintro's minimum version or
lacks its `node_modules`. The hooks in this repository handle that as follows:

- **No tool could run: the hook fails.** The hooks pass `--fail-if-no-tool-could-run`,
  and lintro names the tools that could not start. A commit with nothing to check, or
  where at least one tool ran, is not affected.
- **Any-file tools alone do not fail a commit.** `gitleaks`, `trufflehog`, `typos`,
  `commitlint`, `osv_scanner` and `trivy` take any file or scan the whole tree. When the
  file-type tools find nothing to check, such as for a commit of only `LICENSE` or a
  `.txt` file, a missing any-file tool does not fail the hook. It is still listed in the
  output. It does count when a file-type tool could not start either, or when only
  any-file tools are selected. So a secret scanner that is not installed can be passed
  over on such a commit; use `lintro-check-strict` to require it.
- **Some tools could not run: the hook passes and says so.** The hooks set
  `verbose: true`, so pre-commit prints lintro's summary, where each such tool is marked
  `UNAVAIL` or `SKIP`. Setting `verbose: false` in your config hides that again.
- **Every selected tool must be installed:** use `lintro-check-strict` instead of
  `lintro-check`. It fails on a tool that is missing or too old. A tool that only lacks
  its `node_modules` is still a skip there, so it fails that hook when no tool ran.

`lintro doctor` lists what is missing and `lintro install` installs it. To stop a tool
from being selected, set `tools.<name>.enabled: false` in `.lintro-config.yaml`.

The `system` hooks need an installed lintro that knows `--fail-if-no-tool-could-run`. An
older one stops with `No such option`; upgrade it.

The isolated `-python` hooks only receive the files their Python tools handle:
`lintro-check-python` takes Python and YAML files, `lintro-format-python` takes Python
files. pre-commit skips them for other commits, so native tools on `PATH` do not see
those files either. To lint them too, set `types_or: [file]` on the hook; a commit of
only shell or Markdown files then fails unless a tool for them is on `PATH`.

### Keep filenames separate from options

The hooks in this repository pass `--` by default. If you set your own `args`, you
replace that default. End them with `"--"`, for example
`args: ["--tools", "ruff", "--"]`. Use the same separator before filenames in
lint-staged, lefthook, xargs or any other wrapper. For older pins or mirror hooks
without the default, set `args: ["--"]` explicitly.

Lintro exits with code 2 if a dash-prefixed argument before the separator also names a
file, directory or broken symlink. It cannot tell whether you meant an option or a path.
Put `--` before filenames or write the path as `./-name`. This includes option values.
If `-out.json` exists, use `--output ./-out.json` instead of `--output -out.json`. If a
file named `--` exists, pass it after the separator as `-- --`.

### Check only (recommended default)

```yaml
repos:
  - repo: https://github.com/lgtm-hq/py-lintro
    rev: v0.69.0
    hooks:
      - id: lintro-check
```

### Auto-format then check

`lintro-format` rewrites files in place. When it changes a file, pre-commit marks the
run as failed so you can review and re-stage the result:

```yaml
repos:
  - repo: https://github.com/lgtm-hq/py-lintro
    rev: v0.69.0
    hooks:
      - id: lintro-format
      - id: lintro-check
```

### Scoping to specific files

Use pre-commit's standard `files`/`exclude`/`types` overrides to narrow a hook:

```yaml
repos:
  - repo: https://github.com/lgtm-hq/py-lintro
    rev: v0.69.0
    hooks:
      - id: lintro-check
        files: ^src/
```

## Hermetic hooks: the `lintro-pre-commit` mirror (recommended)

If you want pre-commit to manage lintro itself — no system install required — use the
dedicated mirror repository
[`lgtm-hq/lintro-pre-commit`](https://github.com/lgtm-hq/lintro-pre-commit):

```yaml
repos:
  - repo: https://github.com/lgtm-hq/lintro-pre-commit
    rev: v0.69.0 # matches the pinned lintro version
    hooks:
      - id: lintro-check
      # - id: lintro-format  # opt in for auto-formatting
```

The mirror is a tiny repo whose only job is to pin the published `lintro` wheel.
pre-commit installs that wheel from [PyPI](https://pypi.org/project/lintro/) into its
isolated environment, so the hook provisions in **seconds** and never builds py-lintro
from source. This is the endorsed hermetic path — the same model
[astral-sh/ruff-pre-commit](https://github.com/astral-sh/ruff-pre-commit) uses.

The mirror's `rev:` tracks the lintro version it pins. For each **stable** py-lintro
release, the tag publish pipeline calls `mirror-release.yml` after creating the GitHub
Release: CI waits for the published wheel on PyPI, verifies its digest and attestation
against the release, bumps the mirror pin with a `lgtm-mirror-bot` App commit
(GitHub-signed and attributed, as the mirror's rulesets require), and tags the mirror
automatically. Prerelease tags are skipped. `mirror-release.yml` also accepts a
`workflow_dispatch` with a `release_tag` for manual backfill.

## Alternative: isolated Python environment from this repo

The `-python` hook variants also run in a pre-commit-managed Python env, but they
install lintro by building **py-lintro from source** at the pinned `rev` (pre-commit
clones this repository and runs a source build). That is slower and heavier than the
mirror above; prefer the mirror for hermetic hooks and reach for these variants only if
you specifically need to run against unreleased py-lintro code at a given `rev`:

```yaml
repos:
  - repo: https://github.com/lgtm-hq/py-lintro
    rev: v0.69.0
    hooks:
      - id: lintro-check-python
```

Both the mirror and the `-python` variants use `language: python`, so they share one
important limitation:

> **The isolated env does not install native tools.** Binaries such as `hadolint`,
> `shellcheck` or `prettier` run only if they are already on your `PATH`. The `-python`
> hooks install the Python-based tools (ruff, yamllint, ...). The mirror installs plain
> `lintro`, without those. If you rely on a full tool set, use the default system hooks
> instead.

The mirror's hooks do not yet fail when no tool could run, and pre-commit hides their
output when they pass. Once the pinned release knows the flag, set both yourself:

```yaml
hooks:
  - id: lintro-check
    args: ['--fail-if-no-tool-could-run', '--']
    verbose: true
```

The first run of an isolated hook is also slower because pre-commit provisions the
environment; subsequent runs are cached.

## Notes

- The default (`system`) hooks require lintro on `PATH`; pre-commit fails with an
  "Executable `lintro` not found" error otherwise — install it first (see Quick Start
  step 1).
- Always pin `rev:` to a released tag (not a branch) so hook runs are reproducible;
  `pre-commit autoupdate` can bump it for you.
- With `language: system`, the `rev:` selects which hook _definitions_ are used; the
  lintro _version_ that runs is whatever is installed on the machine. With the mirror
  and the `-python` variants, `rev:` also pins the lintro version itself.
