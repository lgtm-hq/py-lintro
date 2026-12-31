# Adding a New Tool to Lintro

This guide walks through every change required to add a new linting or formatting tool
to Lintro. Verify that each file path referenced below exists in the repository before
modifying it — this document reflects the current architecture; do not copy from stale
guides.

## Before You Start

**Read first:**

- [Rules for Wrapping a Tool](wrapping-tools.md) — what Lintro may and may not do with a
  tool
- [Contributing Guide](../contributing.md) — conventional commits, DCO sign-off, merge
  discipline
- [Style Guide](../style-guide.md) — code conventions, type hints, docstrings
- [Testing Guide](../testing.md) — test layout, staging pattern, fixtures

**Pick a reference implementation.** Do not write plugin/parser code from scratch.
Mirror the closest existing tool:

| Tool type              | Reference                               |
| ---------------------- | --------------------------------------- |
| Simple linter (no fix) | `lintro/tools/actionlint/definition.py` |
| Linter + formatter     | `lintro/tools/ruff/definition.py`       |
| Security scanner       | `lintro/tools/bandit/definition.py`     |
| Shell tool             | `lintro/tools/shellcheck/definition.py` |

Read all files for that reference tool (definition, parser package, unit tests,
integration test, test samples) before writing any new code.

---

## Dogfooding Requirement (mandatory)

> **The tool must lint something real in this repository.** Every tool added to Lintro
> must be exercised on the repo's own code as part of the standard dogfooding runs.

In the **same PR** that adds the tool, do one of the following:

1. **Add repo configuration** — create or extend the tool's config file (e.g.
   `.shellcheckrc`, `.hadolint.yaml`) so the tool runs against the relevant source files
   in CI dogfooding jobs without errors.
2. **Add an allowlist entry** — if the tool genuinely cannot lint any file in this
   repository (e.g. it targets a language not present here), add an entry with a written
   rationale to the dogfood skip allowlist introduced in
   [#1510](https://github.com/lgtm-hq/py-lintro/issues/1510). A rationale-free entry
   will be rejected in review.

The dogfooding jobs (`docker-ci.yml` `dogfooding-quality` job and `dogfood-nightly.yml`)
verify this at merge time. See [`docs/lintro-self-use.md`](../lintro-self-use.md) for an
overview of how Lintro dogfoods its own codebase.

---

## Step 1 — Plugin definition

Every tool is one package under `lintro/tools/<tool>/` (see `lintro/tools/ruff/`). There
is no central definitions module to edit and no registration list to append to —
discovery finds the package (#2311):

- `lintro/tools/<tool>/definition.py` — the plugin and its `ToolDefinition`, next to the
  helper modules it delegates to. The file name matters: discovery enters a tool package
  through its `definition` module, so `@register_tool` must be reachable from there.
- `lintro/tools/<tool>/__init__.py` — the package's import surface: re-export the plugin
  class, its module-level constants and every helper other packages import, and list
  them in `__all__`, so no caller reaches past the package. Importing `definition` runs
  this module, which is how the package's other modules come along — and why a module
  left out of it is never loaded by discovery. A tool package must not import
  `lintro.ai`: the layers contract puts `ai` above `tools`, and moving the import into a
  function body is not a fix, because import-linter counts those too.
- `pyproject.toml` — append `lintro/tools/<tool>` to `[tool.lintro.pylint] include`, and
  add the same path to `GATE_PACKAGES` in `tests/unit/test_duplicate_code_baseline.py`,
  in the same change. The duplicate-code gate's scope follows the files, so a package
  left out of `include` is a definition that silently escapes the ratchet, and the test
  asserts the two lists are equal.
- `pyproject.toml` — the import-linter `layers` contract lists the `tools -> plugins`
  edges a tool package needs (`lintro.tools.<tool>.definition -> lintro.plugins.base`,
  `.protocol` and `.registry`) under `[tool.importlinter]` `ignore_imports`. Add exactly
  those three; never a new kind of edge.

Helper modules that two tools share and neither owns go in their own package with no
`definition.py` — `lintro/tools/ts_checker/` behind `tsc` and `vue-tsc` is the only one.
Discovery lists every public module of such a package instead of a single entry point.

Structure (mirrored from your reference tool):

```python
from __future__ import annotations

from dataclasses import dataclass

from lintro._tool_versions import get_min_version
from lintro.enums.tool_name import ToolName
from lintro.enums.tool_type import ToolType
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import ToolDefinition
from lintro.plugins.registry import register_tool

@register_tool
@dataclass
class <Tool>Plugin(BaseToolPlugin):
    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="<tool>",
            description="...",
            can_fix=False,
            tool_type=ToolType.LINTER,         # see ToolType options below
            file_patterns=["*.ext"],
            claims=[                            # see "Claims" below
                Claim(patterns=["*.ext"], capabilities={Cap.CHECK}),
            ],
            reads_tree=True,
            partitionable=True,
            native_configs=[".toolrc"],
            version_command=["<tool>", "--version"],
            min_version=get_min_version(ToolName.<TOOL>),
            default_options={"timeout": 30},
            default_timeout=30,
        )
```

**ToolType values** (may be combined with `|`):

| Value                     | When to use                          |
| ------------------------- | ------------------------------------ |
| `ToolType.LINTER`         | Code quality checker                 |
| `ToolType.FORMATTER`      | Code formatter                       |
| `ToolType.TYPE_CHECKER`   | Static type checker (mypy, tsc)      |
| `ToolType.DOCUMENTATION`  | Docstring/doc checker                |
| `ToolType.SECURITY`       | Security scanner (bandit, semgrep)   |
| `ToolType.INFRASTRUCTURE` | IaC/CI linter (hadolint, actionlint) |
| `ToolType.TEST_RUNNER`    | Test framework (pytest)              |

**Key implementation notes:**

- `check()` must return a `ToolResult`; call `self.prepare(paths, options)` first and
  return its result unchanged when it hands back a `ToolResult`
  (`if isinstance(ctx, ToolResult): return ctx`).
- `fix()` raises `NotImplementedError` when `can_fix=False`.
- Always use list args in subprocess calls, never `shell=True`; add `# nosec B404` on
  the `import subprocess` line.
- `prepare()` handles file discovery and filtering by `file_patterns`. Use
  `ctx.rel_files` for the filtered list. It hands a path that could be read as an option
  or argument file (`-x`, `@x`, …) over as `./<path>`; if you build your own relative
  paths, pass them through `lintro.utils.option_paths.option_safe_paths` (#3584).
- If the tool has per-rule documentation URLs, implement `doc_url(self, code)` and add a
  `DocUrlTemplate` entry (see Step 3).

---

## Step 2 — Parser package

Create the three-file parser package in `lintro/parsers/<tool>/`:

```text
lintro/parsers/<tool>/__init__.py          # re-exports parser + issue class
lintro/parsers/<tool>/<tool>_issue.py      # issue dataclass (inherits BaseIssue)
lintro/parsers/<tool>/<tool>_parser.py     # parse_<tool>_output() function
```

The parser function signature must be:

```python
def parse_<tool>_output(output: str | None) -> list[<Tool>Issue]:
    ...
```

Issue classes inherit from `BaseIssue` and define `DISPLAY_FIELD_MAP` for custom column
labels. Mirror the issue and parser files from your reference tool exactly.

---

## Step 3 — Enums

### ToolName (required)

Add an entry to `lintro/enums/tool_name.py` in **alphabetical order**:

```python
class ToolName(StrEnum):
    ...
    <TOOL> = auto()
    ...
```

### DocUrlTemplate (if the tool has per-rule URLs)

Add an entry to `lintro/enums/doc_url_template.py`:

```python
class DocUrlTemplate(StrEnum):
    ...
    <TOOL> = "https://example.com/rules/{code}"
    ...
```

Use `{code}` as the placeholder for the (possibly normalized) rule identifier.

---

## Step 4 — Version management

Choose the path that matches the tool's distribution mechanism.

### Path A — Binary / Cargo / Rustup (e.g. shellcheck, hadolint, gitleaks)

1. **`lintro/_tool_versions.py`** — add to `TOOL_VERSIONS` dict:

   ```python
   TOOL_VERSIONS: dict[ToolName | str, str] = {
       ...
       ToolName.<TOOL>: "x.y.z",   # in alphabetical order
       ...
   }
   ```

2. **`lintro/tools/manifest.src.json`** — add the hand-authored tool entry with **no
   `version` key**; the generator renders `lintro/tools/manifest.json` from it with the
   version injected from `_tool_versions.py`:

   ```json
   {
     "name": "<tool>",
     "install": { "type": "binary" },
     "tier": "tools",
     "category": "external",
     "version_command": ["<tool>", "--version"],
     "languages": ["<lang>"],
     "tags": ["linter"]
   }
   ```

3. **`renovate.json`** — add a custom manager entry for the pin in `_tool_versions.py`,
   copying the pattern from an existing binary tool. The rendered manifest follows via
   the generator at build time — no second manager is needed.

4. **`scripts/utils/install-tools.sh`** — four sync points (see Step 8).

### Path B — npm (e.g. markdownlint-cli2, oxlint, prettier)

1. **`lintro/enums/tool_name.py`** — add `ToolName` member (already done in Step 3).

2. **`lintro/_tool_packages.py`** — add mapping in `NPM_PACKAGE_OWNERS`:

   ```python
   NPM_PACKAGE_OWNERS: dict[str, ToolName | None] = {
       ...
       "<npm-package>": ToolName.<TOOL>,
       ...
   }
   ```

   If the tool requires companion packages (plugins that ship alongside it), add them
   too with `None` as the value.

3. **`package.json`** — pin the package in `devDependencies` using a caret prefix:

   ```json
   "<npm-package>": "^x.y.z"
   ```

4. **`lintro/tools/manifest.src.json`** — add the tool entry with `install.type = "npm"`
   and `install.package` set, and **no `version` key**; the generator injects the
   version from `package.json`.

5. **Run `just generate`** (see Step 9) to refresh the derived artifacts in your working
   tree (they are gitignored — nothing to commit). The generator errors when a seeded
   package has no manifest entry, so the src entry must exist first.

### Path C — Bundled Python (e.g. ruff, bandit, yamllint)

1. **`lintro/_tool_packages.py`** — add mapping in `PYPI_PACKAGE_OWNERS`:

   ```python
   PYPI_PACKAGE_OWNERS: dict[str, ToolName | None] = {
       ...
       "<pypi-package>": ToolName.<TOOL>,
       ...
   }
   ```

2. **`pyproject.toml`** — add to the appropriate optional-dependency group (typically
   `full`):

   ```toml
   [project.optional-dependencies]
   full = [
     ...
     "<pypi-package>>=x.y.z",
   ]
   ```

   Exception: semgrep is **not** in any extra. Pin it in `requirements-semgrep.in` and
   recompile the hash-pinned lockfile:

   ```bash
   ./scripts/ci/compile-semgrep-lock.sh
   ```

   Commit the recompiled lockfile with the `.in` change: nothing regenerates it
   automatically. When the two drift apart, docker-ci's 🔐 Semgrep Lockfile Drift check
   (`scripts/ci/check-semgrep-lock.sh`) goes red with the diff and the recompile
   command, and the image `publish` job refuses to run.

   Keep the package listed in `REQUIREMENTS_PYPI_SOURCES` in
   `lintro_build/versions/generate.py` so the generator still reads the pin from
   `requirements-semgrep.txt`.

   Checkov is the second exception and takes **Path A** instead, despite being a PyPI
   distribution. It requires `packaging<24` while lintro requires `packaging>=25`, so
   any pyproject entry makes `uv lock` unsatisfiable; and a `requirements-checkov.txt`
   would be scanned and transitively resolved by this repository's own osv-scanner
   dogfood, reporting advisories for a tree lintro never installs. Its pin therefore
   lives in `TOOL_VERSIONS` with a pypi-datasource Renovate manager, its manifest entry
   says `install.type = "binary"` (the manifest's label for "an executable
   `install-tools.sh` puts on PATH", not a claim about upstream packaging), and the
   installer uses `uv tool install checkov==<pin>`. Take this path for any PyPI tool
   that cannot share lintro's resolution.

   A tool on this path lands as a _split tree_: `uv tool install` puts the shim in
   `UV_TOOL_BIN_DIR` and the interpreter in `UV_TOOL_DIR` (default
   `/root/.local/share/uv/tools`, unreadable to the image's non-root `lintro` user). So
   Step 10 has extra work for it, beyond what the "npm/bun tools only" wording there
   says: point `UV_TOOL_DIR` at a world-readable location under `/opt` (checkov uses
   `/opt/uv-tools`, next to `/opt/semgrep-venv`), and add that directory to the
   `chgrp`/`chmod` block that enumerates the `/opt` tool directories in **both**
   Dockerfiles. In `Dockerfile` that block is part of the `RUN` that also does
   `useradd lintro`; in `docker/tools.Dockerfile` it is a standalone
   `RUN chgrp -R tools /opt/...` after the `install-tools.sh --docker` step (that image
   creates no `lintro` user). `/opt/semgrep-venv` is the worked example in both. Then
   add the tool to the non-root verification block — root being able to run the shim
   says nothing about whether `lintro` can reach the interpreter behind it. The
   checklist's "binary tools only" Renovate line applies to this path too: the pin lives
   in `TOOL_VERSIONS`, so it needs a custom manager, with `pypi` as the datasource
   rather than `github-releases`.

3. **`lintro/tools/manifest.src.json`** — add the tool entry with `install.type = "pip"`
   and `install.package = "<pypi-package>"`, and **no `version` key**; the generator
   injects the version from `pyproject.toml`.

4. **Run `just generate`** (see Step 9) — the generator errors when a seeded package has
   no manifest entry, so the src entry must exist first.

---

## Step 5 — Version parsing and install hints

### TOOLS_WITH_SIMPLE_VERSION_PATTERN

If the tool prints a plain version number (e.g. `1.2.3`) to stdout, add it to
`TOOLS_WITH_SIMPLE_VERSION_PATTERN` in `lintro/tools/core/version_parsing.py`. Tools
with non-standard version output (e.g. a multi-line header) require a custom extraction
branch in that same module.

### Install hints

Add the tool to `get_install_hints()` in `lintro/tools/core/version_checking.py` so
`lintro doctor` can display context-aware install instructions.

**Claims** declare what the tool touches and what it does to it (epic #1735). Pair the
tool's `file_patterns` with the capabilities it applies:

| Capability   | When to use                                             |
| ------------ | ------------------------------------------------------- |
| `Cap.FIX`    | The tool rewrites files to remove diagnostics           |
| `Cap.FORMAT` | The tool rewrites files to a canonical layout           |
| `Cap.CHECK`  | The tool reports diagnostics without rewriting anything |

`Cap.FIX`/`Cap.FORMAT` must be declared if and only if `can_fix=True`, and at most one
tool may hold `Cap.FORMAT` for a given pattern — a second one is dual formatting
authority. Set `reads_tree=False` only for a tool that does not read the working tree at
all, and `partitionable=False` when the tool's verdict depends on seeing the whole
project (type checkers, contract checkers, dependency audits).
`tests/unit/plugins/test_tool_claims.py` enforces all of this.

---

## Step 6 — Execution order (nothing to do)

Execution order is derived from the `claims` you declared in Step 5, so there is no
priority to pick and no table to edit. Run `lintro check --explain-order` after
registering the tool to see where it lands and which claim put it there.

---

## Step 7 — pyproject.toml: packaging (usually nothing to do)

Nothing is needed for the parser package itself. `pyproject.toml` discovers packages
automatically, so `lintro.parsers.<tool>` ships as soon as it has an `__init__.py`:

```toml
[tool.setuptools.packages.find]
where = ["."]
include = ["lintro*"]
exclude = ["lintro_build*", "tests*", "..."]  # keep repo-only trees out
namespaces = false                            # setuptools defaults to true
```

`exclude` and `namespaces` are load-bearing, so copy the real table from
`pyproject.toml` rather than this excerpt if you ever edit it: `namespaces = false` is
what keeps `lintro/ascii-art` and the prompt-template data directories out of the
package list, and `exclude` is what keeps the in-tree build backend out of the wheel —
`include = ["lintro*"]` matches `lintro_build` too.

Only two cases need an edit:

- **Non-Python files** the tool ships (templates, schemas, corpora) must be declared in
  `[tool.setuptools.package-data]`; discovery covers modules, not data.
- **A new top-level directory** whose name starts with `lintro` (like `lintro_build`)
  must be added to the `exclude` list, or it lands in the wheel.

Verify with `uv build` and `unzip -l dist/*.whl` when in doubt.

---

## Step 8 — scripts/utils/install-tools.sh

Four places require editing (keep alphabetical order throughout):

1. **Help text** — add the tool to the description block in the `--help` section.
2. **`SUPPORTED_TOOLS` array** — add the tool's binary name.
3. **Installation block** — add a `should_install` block that reads the version via
   `get_tool_version "<tool>"` and installs from the appropriate upstream source. Copy
   the pattern from an existing tool of the same distribution type.
4. **`tools_to_verify` array** (near end of file) — add the binary name so the
   post-install verification step checks it.

---

## Step 9 — Regenerate the derived artifacts

After any version-related or definition edits, refresh your working tree:

```bash
just generate
```

This regenerates `lintro/_generated_versions.py`, renders `lintro/tools/manifest.json`
from `manifest.src.json`, and rewrites `lintro/plugins/_builtin_index.py` so the new
tool package is discoverable from frozen (Nuitka onefile) binaries. **All three outputs
are gitignored** — they are generated at package build time (#2176), so there is nothing
to commit and no drift gate to satisfy. Editable installs regenerate them automatically
on `uv pip install -e .` / `just setup`; after editing a version source locally, run
`just generate` to keep your working tree current.

To check your tree is in sync without writing:

```bash
python3 scripts/ci/generate-tool-versions.py --check
python3 scripts/ci/generate-builtin-tool-index.py --check
```

---

## Step 10 — Docker

### `docker/tools.Dockerfile`

Add the tool's version verification to the `RUN` block at the end of the file (the block
that verifies every installed binary):

```dockerfile
<tool> --version && \
```

### Root `Dockerfile`

Add the tool's binary to **both** verify blocks in the root `Dockerfile`:

- **Root-user block** (around line 60): `<tool> --version && \`
- **Non-root block** (around line 78): `gosu lintro <tool> --version && \` (only needed
  for npm/bun-managed tools that install under a user prefix)

> **Note:** The root `Dockerfile` pulls the pre-built `lintro-tools` image (built from
> `docker/tools.Dockerfile`) via a digest-pinned `FROM`. Adding a tool to
> `tools.Dockerfile` is the primary change; the root `Dockerfile`'s verify blocks are a
> second guard.

---

## Step 11 — Tests

### Unit tests — parser

```text
tests/unit/parsers/test_<tool>_parser.py
```

Cover at minimum: single-issue output, multi-issue output, empty/None output,
`to_display_row()` format, and at least one edge case (e.g. truncated line, unknown
severity). Mirror the structure from your reference tool's parser test.

### Unit tests — plugin

```text
tests/unit/tools/<tool>/__init__.py
tests/unit/tools/<tool>/test_options.py        # definition attrs, default opts, set_options
tests/unit/tools/<tool>/test_execution.py      # check/fix with mocked subprocess
tests/unit/tools/<tool>/test_error_handling.py # (if your reference has one)
```

Mock the version check:

```python
patch("lintro.plugins.execution_preparation.verify_tool_version", return_value=None)
```

Mock subprocess calls:

```python
patch.object(plugin, "_run_subprocess", return_value=(True, "<output>"))
```

### Integration tests

```text
tests/integration/tools/test_<tool>_integration.py
```

or a subdirectory:

```text
tests/integration/tools/<tool>/
    __init__.py
    conftest.py
    test_check.py
    test_definition.py
    test_options.py
```

Use `pytest.mark.skipif(shutil.which("<tool>") is None, reason="<tool> not installed")`
(or the `skip_if_tool_unavailable` fixture) to gate integration tests. Integration tests
must pass in CI/Docker where every tool is installed.

### Test samples

```text
test_samples/tools/<language>/<tool>/<tool>_violations.<ext>
test_samples/tools/<language>/<tool>/<tool>_clean.<ext>
```

The violations file must trigger real tool errors when run directly:
`<tool> <violations_file>`. The clean file must pass without errors.

`test_samples/` is listed in `.lintro-ignore` so Lintro never lints it during
dogfooding; tests that scan a sample file must stage a copy into a temp directory (see
the staging pattern in [`docs/testing.md`](../testing.md)).

---

## Step 12 — Documentation

### README.md

Add a row to the **Supported Tools** table near the top of `README.md`.

### docs/configuration.md

Add a full configuration section covering:

- Tool description and purpose
- Installation instructions (all distribution methods)
- Native config file example and location
- Available `--tool-options` table (CLI flags only — do not document config-file-only
  options as `--tool-options`; they will cause runtime errors)
- Usage examples

### docs/getting-started.md

Add the tool to the **Optional External Tools** section with install instructions and a
short usage example.

### docs/tool-analysis/\<tool\>-analysis.md

Create a tool analysis document following the standard format from existing analyses:

- Overview and purpose
- Core tool capabilities (native features)
- Lintro implementation analysis: preserved features, limitations, enhancements
- Usage comparison (native vs lintro commands)
- Configuration strategy and priority
- Recommendations

### apps/site (docs website)

The docs website at `apps/site` is **auto-mirrored** from `docs/` by
`scripts/ci/site/migrate-docs-content.py`; do not edit files under
`apps/site/src/content/docs/` directly. Changes in `docs/` propagate automatically.

---

## Step 13 — Homebrew (optional, for Homebrew-installable tools)

If the tool is available as a Homebrew formula and its version matches what
`_tool_versions.py` pins:

1. Add `depends_on "<tool>"` to `scripts/ci/homebrew/templates/lintro.rb.template` in
   alphabetical order under the appropriate category.
2. Update the caveats section in the same file to list the new tool.
3. Bundled Python tools (ruff, black, mypy, bandit, yamllint) are excluded from the
   Homebrew venv — they install as separate Homebrew formulae and are discovered via
   `PATH`, not `python -m`.

> If the Homebrew package version does not match the pinned version in
> `_tool_versions.py`, omit `depends_on` and document alternative install instructions
> in `docs/configuration.md`.

---

## Definition of Done

A new-tool PR is **not mergeable** until all three gates pass:

| Gate                                                                                   | What it checks                                                                                                                                                                      |
| -------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [**#1509**](https://github.com/lgtm-hq/py-lintro/issues/1509) — plugin completeness    | Parametrized test suite asserts that every registered plugin has an integration surface, `tool_type`/manifest tags agree, and docs references exist                                 |
| [**#1510**](https://github.com/lgtm-hq/py-lintro/issues/1510) — dogfood skip allowlist | Dogfooding CI fails if any enabled tool reports SKIP without an entry in the committed allowlist; every allowlist entry must have a written rationale                               |
| [**#1511**](https://github.com/lgtm-hq/py-lintro/issues/1511) — manifest vs image      | `scripts/ci/verify-manifest-tools.py` runs inside the freshly built CI image; if the manifest declares the tool but the image cannot execute its `version_command`, the build fails |

Until those gates are live, satisfy their intent manually by working through the
[pre-submit checklist](#pre-submit-checklist) below.

---

## Pre-submit checklist

Run these locally before opening a PR:

```bash
# Format and lint
uv run lintro fmt && uv run lintro chk

# Unit tests
uv run pytest tests/unit/parsers/test_<tool>_parser.py tests/unit/tools/<tool>/ -v

# Full suite (stops at 3 failures by default; use --maxfail=0 to see all)
uv run pytest --maxfail=0

# Verify the tool appears and doctor shows a clean version
uv run lintro list-tools | grep <tool>
uv run lintro doctor

# Verify the version generator is in sync (no diff = clean)
python3 scripts/ci/generate-tool-versions.py --check

# Verify the builtin tool index is in sync (no diff = clean)
python3 scripts/ci/generate-builtin-tool-index.py --check
```

Implementation checklist:

- [ ] `lintro/tools/<tool>/definition.py` — `@register_tool`, `BaseToolPlugin`,
      `ToolDefinition`; `lintro/tools/<tool>/__init__.py` re-exports them
- [ ] `pyproject.toml` — `[tool.lintro.pylint] include` gains `lintro/tools/<tool>`, and
      `GATE_PACKAGES` in `tests/unit/test_duplicate_code_baseline.py` gains the same
      path (duplicate-code gate scope follows the files, and the test asserts the two
      lists are equal)
- [ ] `pyproject.toml` — import-linter `ignore_imports` gains the three
      `lintro.tools.<tool>.definition -> lintro.plugins.{base,protocol,registry}` edges
- [ ] `lintro/parsers/<tool>/` — `__init__.py`, `<tool>_issue.py`, `<tool>_parser.py`
- [ ] `lintro/enums/tool_name.py` — `ToolName.<TOOL>` (alphabetical)
- [ ] `lintro/enums/doc_url_template.py` — `DocUrlTemplate.<TOOL>` (if applicable)
- [ ] Version registration (Path A / B / C, see Step 4)
- [ ] `lintro/tools/manifest.src.json` — tool entry with install type and **no version
      key**
- [ ] `lintro/tools/core/version_parsing.py` — `TOOLS_WITH_SIMPLE_VERSION_PATTERN` (if
      applicable)
- [ ] `lintro/tools/core/version_checking.py` — install hints
- [ ] `claims`, `reads_tree` and `partitionable` declared on the `ToolDefinition`
- [ ] `pyproject.toml` — parser package added to `packages` list
- [ ] `scripts/utils/install-tools.sh` — 4 sync points (help, SUPPORTED_TOOLS, install
      block, tools_to_verify)
- [ ] `docker/tools.Dockerfile` — verify step
- [ ] `Dockerfile` — root block and non-root block (for npm/bun tools)
- [ ] `renovate.json` — custom manager for `_tool_versions.py` (binary tools only)
- [ ] `just generate` runs cleanly (derived artifacts are gitignored, not committed)
- [ ] Unit tests (parser + plugin) added
- [ ] Integration tests added (with `skipif` guard)
- [ ] Test samples added (`violations.<ext>` and `clean.<ext>`)
- [ ] README.md — Supported Tools table row added
- [ ] `docs/configuration.md` — full configuration section
- [ ] `docs/getting-started.md` — Optional External Tools entry
- [ ] `docs/tool-analysis/<tool>-analysis.md` — tool analysis document
- [ ] **Dogfooding** — repo config added **or** allowlist entry with rationale (#1510)
- [ ] `uv run lintro fmt && uv run lintro chk` passes
- [ ] `uv run pytest --maxfail=0` passes
- [ ] Homebrew template updated (if Homebrew-installable)
