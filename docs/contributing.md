# Contributing to Lintro

Thank you for your interest in contributing to Lintro! This document provides guidelines
and information for contributors.

## Conventional Commits (required)

We use Conventional Commits (Angular style) to drive automated versioning and releases.

- Format: `type(scope): subject` (scope optional)
- Types: feat, fix, docs, refactor, perf, test, chore, ci, style, revert
- Use imperative mood (e.g., "add", not "added").

Examples:

```text
feat: add new configuration option

- support for custom tool paths
- update documentation
- add integration tests
```

PR titles must also follow Conventional Commits. A PR check enforces this and will
comment with guidance if invalid.

### PR titles and version bumps

Semantic versioning is determined from the PR title (we squash-merge so the PR title
becomes the merge commit):

- **minor**: `feat(...)`
- **patch**: `fix(...)`, `perf(...)`
- **major**: add `!` after type or include a `BREAKING CHANGE:` footer
- **no bump**: `docs`, `chore`, `refactor`, `style`, `test`, `ci`, `build` (unless
  marked breaking)

Examples:

```text
feat(cli): add --group-by option            # minor
fix(parser): handle empty config            # patch
perf(ruff): speed up large file handling    # patch
refactor(core)!: rewrite execution model    # major (breaking)
chore: update dependencies                  # no bump

# Footer form for breaking change
refactor(core): unify plugin interfaces

BREAKING CHANGE: plugins must implement run() and report()
```

Notes:

- Use imperative mood (e.g., "add", not "added").
- If work is ambiguous (e.g., a large refactor), explicitly signal with `!` or a
  `BREAKING CHANGE:` footer.
- The PR title validator (`.github/workflows/semantic-pr-title.yml`) enforces the format
  before merge.

## Developer Certificate of Origin (required)

All contributions must be signed off under the Developer Certificate of Origin (DCO).
Use `git commit -s` (or `--signoff`) so your commit message contains a line like:

```text
Signed-off-by: Your Name <your.email@example.com>
```

See `DCO.md` for details. Pull requests without DCO sign-offs will be asked to amend
commits before merge.

## Quick Start

1. Clone the repository:

   ```bash
   git clone https://github.com/lgtm-hq/py-lintro.git
   cd py-lintro
   ```

2. Install dependencies:

   ```bash
   uv sync --dev
   ```

   `[dependency-groups] dev` in `pyproject.toml` is the project's only dev dependency
   list; there is no `dev` or `test` extra. It already carries ruff, black, mypy, bandit
   and yamllint. Add `--extra full` to also install the wrapped tools the group lacks
   (pylint, pydoclint, import-linter), which CI installs for dogfooding.

   `pyproject.toml` marker-disables anthropic's `docstring-parser` dependency via
   `[tool.uv] override-dependencies` so it cannot collide with pydoclint's
   `docstring-parser-fork` — both install the same `docstring_parser` module, and
   installing both silently breaks pydoclint. Because that override also strips the
   fork's only route into an `ai`-without-`full` sync, the uv-only `ai-runtime`
   dependency-group puts it back — and it is listed in `[tool.uv] default-groups`, so
   every sync gets it without a flag. See issue #2378 before touching either
   declaration.

   `uv sync --dev --extra full --extra ai` gives you the linters and the AI providers in
   one environment, which is what `lintro review` work wants. A bare
   `uv sync --extra ai` is not additive — it rebuilds `.venv` without `full`, dropping
   pylint, pydoclint and import-linter. If you want the AI extra on its own, put it in a
   separate environment with `UV_PROJECT_ENVIRONMENT=.venv-ai uv sync --extra ai`, and
   keep that variable set for the follow-up `uv run` commands.

3. Run tests:

   ```bash
   ./scripts/local/run-tests.sh
   ```

4. Run Lintro on the codebase:

   ```bash
   ./scripts/local/local-lintro.sh check --output-format grid
   ```

## Common tasks with `just`

Common development tasks are wrapped as [`just`](https://github.com/casey/just) recipes
in the repository `justfile`. Install `just` once:

```bash
# macOS
brew install just

# Linux
cargo install just
```

Then list and run recipes:

```bash
just --list            # Show all available recipes
just setup             # Set up the dev environment (uv sync + editable install)
just lint              # Run lintro check (runs mypy first)
just format            # Format the codebase with lintro
just test              # Run the full test suite with coverage
just test-unit -- -v   # Run unit tests only; `--` forwards pytest args
just pre-commit        # Lint, then run the test suite
just clean             # Remove build/test artifacts
```

Each recipe delegates to the existing `uv`/`scripts/` commands, so you can always run
those directly if you prefer not to install `just`. Makefile-era aliases
`just lintro-check` and `just lintro-format` still map to `lint` and `format`;
`just chk` and `just fmt` are shorter names for the same recipes.

## More Information

Release automation:

- Merges to `main` run `release-version-pr.yml` to open a version bump PR; after merge,
  `release-auto-tag.yml` creates the tag.
- Tag push publishes to PyPI (OIDC) and creates a GitHub Release with artifacts.
- There is no TestPyPI staging lane. Releases are verified by installing the published
  package from PyPI, plus the binary and MCP gates.
- The `lintro-pre-commit` mirror bump is skipped with a visible warning in the run
  summary until the `MIRROR_APP_ID` / `MIRROR_APP_PRIVATE_KEY` secrets exist; the
  release itself stays green.

For detailed contribution guidelines, see the project documentation or contact a
maintainer.

---

## Tool Integration Guidelines

This section describes how to add a new external tool to Lintro while keeping a
consistent UX and maintainable implementation.

### Principles

- Minimal defaults: invoke the native CLI without forcing special formats.
- Predictable discovery: put file-discovery rules into the tool implementation (e.g.,
  Actionlint filters to `/.github/workflows/`).
- Wrapper, not replacement: rely on tool defaults and parse its standard output; only
  add switches when strictly necessary for parsing.

### Implementation Steps

<!-- markdownlint-disable MD029 -- numbering restarts after nested blocks -->

1. Core code

- Create a tool package `lintro/tools/<tool>/` with the plugin in its `definition.py`
  (subclass `BaseToolPlugin`, use `@register_tool`) and the package's import surface in
  `__init__.py`.
- Implement `definition` property returning `ToolDefinition`.
- Implement `check()` (and `fix()` only if the tool supports auto-fixes).
- Add a parser module in `lintro/parsers/<tool>/` for the tool's default output.
- Use unified formatter in `lintro/formatters/unified` (no tool-specific formatter
  needed).

2. Tests

- Put minimal violation samples in `test_samples/`.
- Add unit tests for the parser.
- Add integration tests that:
  - Run the tool directly (CLI) on the sample
  - Run the tool via Lintro and compare parity (issue counts, status)
  - Use realistic paths (e.g., `.github/workflows/` for Actionlint)
- Allow local skip when a system binary is missing (CI/Docker installs tools).

3. Installer support

- Update `scripts/utils/install-tools.sh` to install the binary.
- Prefer upstream installers when available (uv/pip, npm, official script, Homebrew).
  For OS/arch tarballs, encapsulate download/extract in a helper.
- Verify checksums when possible.

### Generated artifacts

Three files are derived and **not committed** (#2176), each from its own inputs:
`lintro/_generated_versions.py` (from the per-install-type version sources),
`lintro/tools/manifest.json` (rendered from `manifest.src.json` with resolved versions
injected), and `lintro/plugins/_builtin_index.py` (from the per-tool packages under
`lintro/tools/`). They are generated at package build time by the in-tree PEP 517
backend (`lintro_build/backend.py`), so every wheel, sdist, editable install, Docker
image, and frozen binary carries current copies. `just setup` (via
`uv pip install -e .`) generates them into your gitignored working tree; after editing a
version source locally, run `just generate` to refresh them.

### Tool Version Sources (Including Companion Packages)

- `lintro/_tool_versions.py` (binary tools), `package.json` (npm tools), and
  `pyproject.toml` (bundled Python tools) are the canonical version sources. New tool
  binaries get a hand-authored entry in `lintro/tools/manifest.src.json` (no `version`
  key); the generator renders `lintro/tools/manifest.json` from it at build time.
- npm-managed tool versions come from `package.json` via `_NPM_PACKAGE_TO_TOOL` in
  `lintro/_tool_versions.py`.
- If a tool requires companion npm packages (for example, a shared config or checker
  plugin that ships alongside the main tool), pin each one in `package.json` and seed it
  as `None` in `lintro/_tool_packages.py`.
- In `scripts/utils/install-tools.sh`, take a tool's companions from
  `get_companion_specs "<tool>"`, which reads `install.companions` from
  `manifest.src.json` with versions from `_tool_versions.py`. Do not name a companion in
  the script; a test fails if a command there does.
- For `lintro install` to add a companion with its tool, list the package name under
  `install.companions` in the tool's `manifest.src.json` entry
  (`"companions": ["@commitlint/config-conventional"]`). Write names only: the generator
  renders each version from `package.json`, which Renovate updates. A companion is not a
  manifest tool entry of its own unless it provides a standalone binary.
- Each manifest tool entry has `version` (recommended/tested) and optional `min_version`
  (hard parser compatibility floor). If you change a parser, verify whether
  `min_version` must be bumped. Renovate updates `version` only.
- An npm tool whose `--version` prints another package's version (vue-tsc prints
  TypeScript's) declares `"version_source": "npm-package-json"` and a `version_command`
  that names only the executable. Every version check then reads the `version` of the
  tool's own `package.json` and never runs the tool; the generator and the registry both
  reject the field on a non-npm tool or with an unknown value.

4. Docs checklist

- Update `README.md` Supported Tools table and CLI examples.
- Update `docs/getting-started.md` with a short usage example.
- Update `docs/configuration.md` with discovery notes and usage tips.

5. CI and Docker

- The Docker image installs all supported tools; integration tests should run without
  skipping inside Docker/CI.

### Pass-through Options (optional)

Expose native flags via `--tool-options tool:key=value` only after the core behavior is
stable. Keep defaults minimal to avoid surprising users and to maintain parity with
direct CLI behavior.

---

## Review Checklist Corpus

The built-in review checklist corpus lives in `lintro/ai/review/checklist/corpus/` as
YAML that the loader validates against the Python enums at import time (categories,
domains, languages); there is no generated schema (#2720). Only evidence-backed core
items (logic-bug, silent-failure, security, integration) are built in; user-defined
items come from review agents.

---

## Code Review Process

All contributions go through code review:

1. **Automated checks**: CI runs tests, linting, and security audits
2. **Manual review**: A maintainer reviews code quality and design
3. **Approval required**: At least one approval before merge
4. **Squash merge**: PRs are squash-merged with the PR title as commit message

### Compare AI reviewer changes

For a change to review logic or prompts, show whether it catches more real defects.
Changing the definition of "Ready" can change the verdict without finding an extra bug.
Score findings and verdicts separately. For a refactor with no behaviour change, explain
how you checked equivalence instead.

Anyone can create a synthetic bug and clean control like the example below. The
[public review matrix](https://github.com/lgtm-hq/py-lintro/tree/main/evals/review-efficacy)
compares provider and model settings on PRs. Run it once per checkout to measure
repeatability and agreement. Accuracy requires labelled examples. If you lack access to
a model or restricted evaluation, describe your local tests, leave the checkbox unticked
with the reason and ask a maintainer for paired results. No private access or paid
account is required to contribute.

1. **Pin the comparison.** Record the one change and success criteria first. Build the
   candidate on an exact target commit and compare against that commit. To isolate a
   shipped change, compare its parent with the commit that introduced it. Verify
   effective settings. For example, `p1+low-confidence` now maps to `p1+inline-p2`, so
   switching between those names on one revision tests the same behaviour.
2. **Prepare the same inputs.** Choose labelled development changes and clean controls.
   Match the base, head and PR text. For time-sensitive cases, use the same test clock
   so an expiry cannot change the answer. When testing file selection, include a large
   change and a planned interruption. Score the interrupted case after it resumes to
   completion. Keep the answers, later fixes and related history outside the reviewer's
   checkout.
3. **Isolate each run.** Use fresh checkouts and empty state, or identical seeded state
   for resume tests. Disable personal instructions, connected services and inherited
   sessions. Check the
   [CLI isolation limits](ai-features.md#agent-cli-isolation-on---pr-reviews). Match
   model, provider, effort, transport, limits, permissions and verdict rules except for
   the intended variable. Check settings, files read and tool activity.
4. **Repeat and grade blind.** Run each pair at least twice, or more if the issue
   requires it. Alternate which version runs first. Shuffle reports and hide version
   labels from an independent grader. Grade against a fixed rubric before revealing
   versions. Check unexpected findings against the code.
5. **Account for missing evidence.** If either run fails, skips work, is incomplete or
   uses unintended context, exclude both halves from paired quality scores. Report each
   side's failures, gaps, spend and retry reasons, including excluded attempts. A
   missing review cannot count as clean. Investigate unequal completion rates before
   drawing conclusions.

Count each known defect at most once per attempt, regardless of severity. Exact recall
divides exact matches by known defect opportunities across paired attempts. An exact
match explains the defect and consequence. Report partial matches and questions
separately. Blocking precision divides valid blocking findings, including verified
unexpected defects, by all blocking findings under the same posting rules. Count
duplicate reports of the same defect once and report duplicates separately. Use
"unavailable" for an empty denominator. Show variation by repeat. Treat a gap within
that variation as inconclusive.

**Synthetic example.** Remove the empty-input guard before reading the first item. Keep
the guard in a clean control. Catching the crash once in two complete paired attempts
gives 1/2 exact recall. Asking about empty input is a question. If the clean control
times out on one side, report that gap on the affected side and exclude that pair from
the clean comparison.

Copy this aggregate summary into the PR details. Keep private evaluation code, inputs,
credentials, internal identifiers and transcripts out of public reports. Reserve unseen
examples for a separate evaluation under the restricted policy. Never tune on them or
add paid evaluation runs to CI.

```text
Base and candidate commits, change, matched settings and verdict rules:
Distinct changes (buggy / clean), repeats, completed pairs and exclusions:
Base vs candidate (totals and range by repeat):
  Exact matches / opportunities, partial matches, questions, minor comments:
  Valid / total blocking findings, duplicates:
  False findings on clean changes, clean runs blocked / clean runs:
  Unread files, unanswered checks, incomplete, skipped and failed runs:
  Cost and elapsed time per review, including unsuccessful attempts:
Conclusion, limitations and any verdict rule changes:
```

### What reviewers look for

- Code follows the [style guide](style-guide.md)
- Tests cover new functionality
- Documentation is updated if needed
- No security vulnerabilities introduced
- Commit messages follow Conventional Commits

---

## Merge Discipline

Passing CI and clean reviews are enforced, not merely encouraged. The following norms
are mandatory for every PR merged to `main`.

### All required checks must be green

- Every status check marked as required by branch protection or repository rulesets must
  pass before merge. Use the exact check-run names reported by GitHub when configuring
  or auditing the required-check list.
- **Never merge red.** A failing or in-progress required check blocks the merge. Do not
  merge past a failure "to fix it in a follow-up" — fix it first, or revert.
- Admin bypass of a failing check is not a normal workflow. If an override is ever
  unavoidable, it must be explicit and logged, with the reason recorded on the PR.

### All review threads must be resolved

- Every review conversation must be **resolved** before merge, not just replied to.
  Replying to a comment is not the same as resolving it.
- Resolve a thread only when the underlying concern is actually addressed (code changed,
  or the reviewer agrees no change is needed). Leave the resolution to reflect real
  agreement, not to clear the merge button.
- If a comment surfaces follow-up work that is genuinely out of scope, open a tracked
  issue and link it in the thread before resolving.

### No papering over linters

Do not weaken a gate to make a linter pass. Specifically, **without a written
justification in the diff** (a code comment or the PR description explaining why), do
not:

- Add `.lintro-ignore` entries (or equivalent per-tool ignore/suppression rules).
- Raise or add module-size baselines to absorb a new violation.
- Downgrade a quality gate — lower a severity threshold, disable a check, or loosen a
  failure condition — to get a green run.

The default is to fix the underlying issue. Suppressions and baseline bumps are a last
resort that must be visible and explained in the same change that introduces them, so a
reviewer can weigh the trade-off deliberately.

---

## Local Development Commands

> See [Quick Start](#quick-start) above for initial setup. This section covers
> additional development workflows.

### Run the test suite

```bash
# Run all tests
./scripts/local/run-tests.sh

# Run with coverage
uv run pytest --cov=lintro --cov-report=term-missing

# Run specific tests
uv run pytest tests/unit/tools/ -v
```

### Run linting locally

```bash
# Full lintro check on the codebase
./scripts/local/local-lintro.sh check --output-format grid

# Format code
./scripts/local/local-lintro.sh format

# Run specific tools
uv run ruff check .
uv run mypy lintro/
```

### Build and test locally

```bash
# Install in development mode
uv sync --dev

# Build package
uv run python -m build

# Test the built package
uv pip install dist/*.whl
lintro --version
```

---

## Additional Resources

- [Style Guide](style-guide.md) - Code style and conventions
- [Architecture](architecture/ARCHITECTURE.md) - System design and decisions
- [Troubleshooting](troubleshooting.md) - Common issues and solutions
