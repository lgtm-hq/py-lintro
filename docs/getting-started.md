# Getting Started with Lintro

Install the CLI, initialize your project, inspect availability, install the recommended
tools and check your code. The website presents these steps first and keeps the full
recipes in focused pages.

## First check in four steps

Start in your project directory. PyPI installs need [Python 3.11+](#python-version); see
[platform options](#installation) if you use Homebrew or a prebuilt binary.

1. **Install the CLI** in your Python environment:

   ```bash
   pip install lintro
   ```

2. **Initialize project configuration** after stack detection:

   ```bash
   lintro init
   ```

3. **Install the recommended tools** for that project:

   ```bash
   lintro install --profile recommended
   ```

4. **Run a check** from the project root:

   ```bash
   lintro check .
   ```

Review findings before using `lintro format .` to apply supported fixes. If a tool is
missing, run `lintro doctor`; a skipped tool has not checked your code.

Keep [native tool configuration](#using-tool-configuration-files) in the project. Read
[tool dependencies](#tool-dependencies), [external tools](#optional-external-tools) and
[Node package manager policy](configuration.md#nodejs-package-manager-policy) for
installation details. The sections below are the full workflow reference.

## What is Lintro?

Lintro is a unified CLI tool that brings together multiple code quality tools under a
single interface. Instead of learning and configuring dozens of different linting and
formatting tools, Lintro provides:

- **One command** to rule them all
- **Consistent interface** across all tools
- **Beautiful output** with grid formatting
- **Auto-fixing** capabilities where possible
- **Multi-language support** for modern development stacks
- **AI-powered insights** (optional) — summaries, fix suggestions, risk classification

## Installation

### Lightweight (recommended)

Install the CLI only; Lintro detects tools already on your system:

```bash
pip install lintro
# or: brew tap lgtm-hq/tap && brew install lintro
# (Homebrew ships a prebuilt binary on Apple silicon; Intel Macs install from PyPI)
```

### Full (bundled Python tools)

Install the CLI plus bundled Python linters (same behavior as older releases):

```bash
pip install 'lintro[full]'
# or: brew tap lgtm-hq/tap && brew install lintro-full
```

#### Using pydoclint with AI

Installing the `full` and `ai` extras together can leave pydoclint unable to start. Two
dependencies install files under the same name (`docstring_parser`), so the installation
order matters. A successful Lintro exit can hide a skipped check. Look for the pydoclint
result in the report. A skipped or unavailable tool did not check your file.

A plain installation of both extras with pip, uv pip or uv tool install does not apply
Lintro's project override. The simplest option is to keep `lintro[full]` and
`lintro[ai]` in separate environments. If you need both in one environment, start a
**fresh, dedicated uv project**. Add the following override to its `pyproject.toml`
before the first `uv add`, `uv sync` or `uv run`. Then run `uv add 'lintro[full,ai]'`.

```toml
[tool.uv]
override-dependencies = ["docstring-parser ; sys_platform == 'never'"]
```

This workaround lets pydoclint's fork provide the shared module. The override applies to
the entire project. It needs the `full` extra and does not repair files already
overwritten in an existing environment.

Set pydoclint's style to match your docstrings. For example, use the following settings
for Google-style docstrings with argument types in the function signature.

```toml
[tool.pydoclint]
style = "google"
arg-type-hints-in-docstring = false
```

Run `uv run lintro check --tools pydoclint --strict-missing-tools sample.py` on a file
with a documented function. A pass or a docstring finding shows the tool ran. The strict
flag makes a missing tool fail the check.

### Development Installation

```bash
git clone https://github.com/lgtm-hq/py-lintro.git
cd py-lintro
uv sync --dev --extra full
```

### First-run onboarding

```bash
lintro init                        # detect stack, write .lintro-config.yaml
lintro doctor                      # see installed / missing tools
lintro doctor --json               # machine-readable health for CI
lintro install --profile recommended
lintro check .
```

Inside a Node project, `lintro install` adds npm-managed tools as **dev dependencies**
using the manager your project already uses (`packageManager` field, then lockfile), not
whichever manager happens to be on `PATH`. Use `--global` for a machine-wide install and
`--node-package-manager` to force a specific manager — see
[Node.js Package Manager Policy](configuration.md#nodejs-package-manager-policy).

## Requirements

### Python Version

PyPI/source installations require **Python 3.11+**. Prebuilt npm binaries bundle their
own runtime: macOS arm64, Linux arm64 and Linux x64. There is no current Intel macOS or
Windows npm binary; use a supported Python installation where applicable. External
wrapped tools are separate dependencies.

Linux binaries built in the manylinux_2_28 container need **glibc 2.28** or newer: RHEL,
AlmaLinux and Rocky Linux 8, Ubuntu 20.04, Debian 12, or anything newer. That applies
from the first release built this way, which is gated at that floor and smoke-tested on
AlmaLinux 8 before it ships. Earlier releases, v0.185.0 included, were built on the
release runner and need a much newer system (Ubuntu 24.04, Debian 13 or RHEL 10). To
check an installed binary, run `lintro --version`: if your system is too old, it fails
at once with ``version `GLIBC_…' not found``. `ldd --version` prints your system's
glibc.

### Tool Dependencies

Bundled Python tools are available via the `lintro[full]` extra (or Homebrew
`lintro-full`). The default `pip install lintro` installs the CLI only. Tool versions
are centrally managed in `pyproject.toml` and the version sources the build-time
generator reads (#2176):

**Bundled Python Tools:**

- `ruff` - Fast Python linter and formatter
- `black` - Python code formatter
- `bandit` - Python security linter
- `mypy` - Python static type checker (runs in strict mode with
  `--ignore-missing-imports` by default unless you override via `set_options()` or
  `--tool-options`)
- `yamllint` - YAML linter
- `pydoclint` - Python docstring linter
- `import-linter` - Python import-contract checker (binary `lint-imports`); it reports a
  clean result when the project has no import-linter configuration, so it is safe to
  leave enabled
- `pylint` - Python static analyser. Lintro runs it project-scoped (one invocation over
  every discovered file) so cross-module checkers such as `duplicate-code` (R0801) can
  see the whole set. Configure it in `[tool.pylint.<section>]`; with no configuration
  pylint's own defaults apply and overlap heavily with ruff

### Optional External Tools

Some tools require separate installation. Their minimum versions are also managed in
`pyproject.toml`. Every Node.js tool resolves the same way — the checked project's
`node_modules/.bin` first, then a binary on `PATH`, then a version-pinned `bunx`/`npx`
fetch — so a project devDependency (`bun add -D <pkg>` / `npm install -D <pkg>`) is
always the best install, and a global (`-g`) or Homebrew install is a working fallback.
See [Node.js Tool Resolution](configuration.md#nodejs-tool-resolution) for the full
order and for what changed.

- `prettier` - JavaScript/TypeScript formatter (`bun add -D prettier` or
  `npm install -D prettier`)
- `commitlint` - Conventional Commits message linter
  (`bun add -D @commitlint/cli @commitlint/config-conventional` or
  `npm install -D @commitlint/cli @commitlint/config-conventional`); requires a
  commitlint config, skipped otherwise
- `hadolint` - Dockerfile linter (download from GitHub releases)
- `buf` - Protocol Buffer linter and formatter (`brew install bufbuild/buf/buf` or
  GitHub releases)
- `actionlint` - GitHub Actions linter (download from GitHub releases)
- `semgrep` - Security scanner and code analyzer (`./scripts/utils/install-semgrep.sh`
  from a checkout, `uv tool install semgrep`, or `brew install semgrep`). Not included
  in `lintro[tools]`.
- `checkov` - Infrastructure-as-Code security scanner for Terraform
  (`uv tool install checkov`). Not included in `lintro[tools]`: checkov pins
  `packaging<24` and cannot share lintro's environment.
- `gitleaks` - Secret detection in git repos (`brew install gitleaks` or GitHub
  releases)
- `trufflehog` - Secret detection for many credential types, verification disabled by
  default (`brew install trufflehog` or GitHub releases)
- `cppcheck` - C/C++ static analyzer (`brew install cppcheck` or
  `apt-get install cppcheck`)
- `golangci-lint` - Go meta-linter that runs many Go linters
  (`brew install golangci-lint` or <https://golangci-lint.run/welcome/install/>;
  requires the Go toolchain)
- `shellcheck` - Shell script analyzer (`brew install shellcheck` or GitHub releases)
- `shfmt` - Shell script formatter (`brew install shfmt` or GitHub releases)
- `dotenv-linter` - `.env` file linter and fixer (`brew install dotenv-linter`,
  `cargo install dotenv-linter`, or GitHub releases)
- `sqlfluff` - SQL linter and formatter (`pip install sqlfluff`)
- `stylelint` - CSS/SCSS/Sass/Less linter and fixer (`bun add -D stylelint` or
  `npm install -D stylelint`); skips cleanly when no stylelint config is found — add one
  (e.g. `.stylelintrc.json`) to enable linting
- `pip-audit` - Python dependency vulnerability scanner (`pip install pip-audit`,
  `uv add pip-audit`, or `brew install pip-audit`)
- `taplo` - TOML linter and formatter (`brew install taplo` or GitHub releases)
- `typos` - Source-code spell checker with auto-fix (`brew install typos-cli` or
  `cargo install typos-cli`). A no-config default `lintro check` only selects it when a
  `typos.toml`, `.typos.toml` or `_typos.toml` exists at a scan root. `--tools typos`
  and an unscoped Lintro config still run it; after `lintro init`, add it to
  `execution.enabled_tools` (the recommended profile's language allowlist omits it)
- `vale` - Prose/documentation linter (`brew install vale` or GitHub releases); requires
  a `.vale.ini`, otherwise lintro skips it as a non-error
- `cargo-audit` - Rust dependency vulnerability scanner (`cargo install cargo-audit`)
- `cargo-deny` - Rust dependency license/advisory checker (`cargo install cargo-deny`)
- `osv-scanner` - Multi-ecosystem vulnerability scanner using the OSV database
  (`go install github.com/google/osv-scanner/v2/cmd/osv-scanner@latest` or GitHub
  releases)
- `trivy` - Vulnerability, IaC misconfiguration, secret and license scanner, opt-in
  (`brew install trivy` or GitHub releases). Enable it with `tools: { trivy: true }` in
  `.lintro-config.yaml` or run `lintro check --tools trivy`. Vulnerability scans need
  Trivy's database (`trivy fs --download-db-only .`); without it the run fails as
  incomplete
- `typescript` - TypeScript compiler for type checking (`bun add -D typescript` or
  `npm install -D typescript`; a global install is used when no project-local one
  exists)
- `astro` - Astro type checker for `.astro` files (`bun add astro` and
  `bun add -D @astrojs/check`, or `npm install astro` and
  `npm install -D @astrojs/check`)
- `svelte-check` - Svelte type checker for `.svelte` files (install locally with
  `bun add -D svelte-check` or `npm install -D svelte-check`)
- `vue-tsc` - Vue TypeScript type checker for `.vue` files (`bun add -D vue-tsc` or
  `npm install -D vue-tsc`)
- `spectral` - OpenAPI/AsyncAPI/JSON Schema linter (`bun add -D @stoplight/spectral-cli`
  or `npm install -D @stoplight/spectral-cli`). Select it with `--tools spectral`, a
  scan-root `.spectral.yaml`/`.yml`/`.json`/`.js` on a no-config run, or
  `execution.enabled_tools` (add `spectral` after `lintro init`); after selection it
  skips when no ruleset is found.

### Checking Versions

You can verify all tool versions with:

```bash
lintro list-tools
```

This command will show the current installed version of each tool alongside the minimum
required version, helping you identify any version mismatches.

### Docker Installation

For containerized environments or if you prefer not to install dependencies locally:

```bash
# Clone and setup
git clone https://github.com/lgtm-hq/py-lintro.git
cd py-lintro
chmod +x scripts/**/*.sh

# Use Lintro via Docker
./scripts/docker/docker-lintro.sh check --output-format grid
```

## First Steps

### 1. Verify Installation

```bash
# Check if Lintro is installed
lintro --help

# List available tools
lintro list-tools
```

### 2. Basic Usage

Start with checking your code:

```bash
# Check current directory
lintro check

# Auto-fix issues where possible
lintro format

# Check again to see remaining issues
lintro check
```

### 3. Understanding the Output

Lintro provides clear, structured output:

```text
┌─────────────────────┬──────┬───────┬─────────────────────────────────────┐
│ File                │ Line │ Code  │ Message                             │
├─────────────────────┼──────┼───────┼─────────────────────────────────────┤
│ src/main.py         │   12 │ F401  │ 'os' imported but unused           │
│ src/utils.py        │   25 │ E302  │ expected 2 blank lines             │
│ tests/test_main.py  │    8 │ D100  │ Missing docstring in public module │
└─────────────────────┴──────┴───────┴─────────────────────────────────────┘
```

## Output System: Auto-Generated Reports

During a logged check or format run, Lintro writes `report.md`, `report.html` and
`summary.csv` under a timestamped `.lintro/run-…/` directory. `console.log` is written
when there is captured console output.

JSON is available, but is not a default local run report. For an explicit JSON file:

```bash
lintro check --output-format json --output lintro-results.json
```

For an additional JSON artifact, configure `execution.artifacts: [json]` in the Lintro
configuration. It is written to `.lintro/artifacts/json/results.json`. When
`GITHUB_ACTIONS=true`, JSON and SARIF artifacts are emitted automatically; this does not
change the console output format. Other configured artifacts are written alongside them.
An artifact is separate from the timestamped run reports.

## Supported Languages and Tools

### Python Projects

```bash
# Check Python files
lintro check src/ tests/ --tools ruff,pydoclint

# Format Python code
lintro format src/ --tools ruff

# Check formatting with Black explicitly
lintro check src/ --tools black

# Override Black on the fly
lintro check src/ --tool-options "black:line_length=100,black:target_version=py313"
```

**Tools:**

- **Ruff** - Fast Python linter and formatter
- **Black** - Python formatter; selection and Ruff cooperation follow tool-ordering
  configuration
- **pydoclint** - Docstring validation

### JavaScript/TypeScript Projects

```bash
# Check JS/TS files with Oxlint
lintro check src/ --tools oxlint

# Format JS/TS files with Oxfmt
lintro format src/ --tools oxfmt

# Combined lint + format
lintro check src/ --tools oxlint,oxfmt
```

**Tools:**

- **Oxlint** - Fast Rust-based linter for JS/TS
- **Oxfmt** - Fast Rust-based formatter for JS/TS
- **Prettier** - Code formatter for JSON, CSS, HTML, YAML, Markdown

### TypeScript Type Checking

```bash
# Type check TypeScript files with tsc
lintro check src/ --tools tsc

# With strict mode enabled
lintro check src/ --tools tsc --tool-options "tsc:strict=True"

# Use specific tsconfig
lintro check src/ --tools tsc --tool-options "tsc:project=tsconfig.app.json"

# Auto-install dependencies if node_modules is missing
lintro check src/ --tools tsc --auto-install
```

**Tools:**

- **TypeScript Compiler (tsc)** - Static type checking for TypeScript files

**Note:** If you see errors about missing modules (TS2307, TS2688, TS7016), your
`node_modules` may not be installed. Use the `--auto-install` flag to automatically run
`bun install` or `npm install` before checking, or install dependencies manually first.

### Markdown Files

```bash
# Check Markdown files
lintro check docs/ --tools markdownlint
```

**Tools:**

- **Markdownlint-cli2** - Markdown style validation

### YAML Files

```bash
# Check YAML configuration files
lintro check .github/ config/ --tools yamllint
```

**Tools:**

- **Yamllint** - YAML syntax and style validation
- **Actionlint** - GitHub Actions workflow validation (files under `.github/workflows/`)

```bash
# Validate GitHub workflows
lintro check --tools actionlint
```

### Docker Files

```bash
# Check Dockerfiles
lintro check --tools hadolint -- Dockerfile*
```

**Tools:**

- **Hadolint** - Dockerfile best practices

### Rust Projects

```bash
# Check Rust files with Clippy
lintro check src/ --tools clippy

# Auto-fix Clippy issues where possible
lintro format src/ --tools clippy

# Combined check and fix
lintro check src/ --tools clippy
```

**Tools:**

- **Clippy** - Official Rust linter with hundreds of lint rules

### Mixed Projects

```bash
# Check everything at once
lintro check

# Or be more specific
lintro check src/ --tools ruff,prettier
```

## Common Workflows

### Daily Development

```bash
# Check your changes before committing
lintro check

# Auto-fix what can be fixed
lintro format

# Check again to see remaining issues
lintro check
```

### Project Setup

```bash
# Initial project scan
lintro check --output initial-scan.txt

# Fix auto-fixable issues
lintro format

# Generate final report
lintro check --output final-report.txt
```

### CI/CD Integration

```bash
# CI-friendly check (no grid formatting)
lintro check --output ci-results.txt

# Exit with error if issues found
lintro check || exit 1

# PR-scoped check: only scan files changed vs the base branch
lintro check --diff origin/main --output-format github
```

### Checking Only Changed Files (`--diff`)

Both `check` and `format` accept `--diff [BASE]` to limit scanning to files changed
relative to a git base ref. On large codebases this turns full-repo scans into
seconds-long PR-scoped checks that only surface issues you introduced.

```bash
lintro check --diff             # diff vs the repository default branch
lintro check --diff main        # diff vs an explicit local ref
lintro check --diff origin/dev  # diff vs a specific remote ref
lintro format --diff            # format only changed files
```

**Default base resolution.** Bare `--diff` (no value) resolves the base in this order,
using the first ref that exists: `origin/HEAD` (the remote's default branch), then
`origin/main`, `origin/master`, `main`, `master`.

**What counts as changed.** The scanned set is the union of:

- commits on your branch since it diverged from the base (`git diff <base>...HEAD`),
- staged changes,
- unstaged working-tree changes, and
- untracked (not ignored) files.

Renamed files are scanned at their new path only, and deleted files are never included,
so tools are never pointed at paths that no longer exist.

**Fallbacks and errors.** Outside a git repository — or when none of the default base
candidates can be resolved — lintro prints a warning and falls back to a full scan.
Passing an explicit ref that does not resolve (for example, a branch that was never
fetched) is a hard error: lintro prints the failing ref and exits with code 1.

`--diff` composes with other flags, for example
`lintro check --diff main --tools ruff --output-format github`.

## Configuration

### Using Tool Configuration Files

Lintro respects each tool's native configuration:

**Python (Ruff):**

```toml
# pyproject.toml
[tool.ruff]
line-length = 88
select = ["E", "F", "W", "I"]
```

**YAML (Yamllint):**

```yaml
# .yamllint
extends: default
rules:
  line-length:
    max: 120
```

**Prettier:**

```json
{
  "tabWidth": 2,
  "semi": true,
  "singleQuote": true
}
```

### Lintro-Specific Options

Prettier formatting width belongs in native configuration as `printWidth`. The
`prettier:print_width` spelling is accepted by the generic parser but is not consumed by
this wrapper in 0.180.34.

```bash
# Tool options use key=value (lists with |, booleans True/False)
lintro check --tool-options "ruff:line_length=88,prettier:timeout=60"

# Exclude patterns
lintro check --exclude "migrations,node_modules,dist"

# Include virtual environments (not recommended)
lintro check --include-venv

# Group output by error type
lintro check --output-format grid --group-by code
```

### Performance Profiling

Add `--profile` to `check` or `format` to see how long each main-phase tool took.
Executors always record those timings (including under parallel execution); the flag
only controls whether they are rendered. Post-checks are omitted. The table is human and
JSON only — csv/sarif/markdown stdout stay unchanged. The `CUMULATIVE` row is the sum of
per-tool seconds, not parallel wall-clock.

```bash
# Show a per-tool timing table with optimization suggestions
lintro check --profile

# Machine-readable timings under a "profile" key in the JSON payload
lintro check --profile --output-format json
```

Example output:

```text
Performance Profile

Tool Timing (sorted by duration):
┌────────────┬──────────┬─────────────┬────────┐
│ Tool       │ Duration │ Issue files │ Issues │
├────────────┼──────────┼─────────────┼────────┤
│ mypy       │ 12.34s   │ 2           │ 3      │
│ ruff       │ 0.42s    │ 5           │ 5      │
├────────────┼──────────┼─────────────┼────────┤
│ CUMULATIVE │ 12.76s   │             │ 8      │
└────────────┴──────────┴─────────────┴────────┘

Suggestions:
  - mypy is slowest (97% of total time)
  - mypy: consider incremental mode or the mypy daemon (dmypy)
```

The `Issue files` column (JSON `files_with_issues`) counts the distinct files each tool
reported issues on — not files scanned — so a clean run reports 0. `issues_found` uses
the same detected/remaining merge as JSON `results[]`. In JSON mode the profile is added
additively under a top-level `profile` key (`cumulative_tool_duration`, `tools[]`,
`suggestions[]`) and the existing `results`/`summary` schema is unchanged.

The `profile` key also carries `observations[]`: one entry per tool with its version,
`duration_ms`, timeout budget, percentage of that budget, file count, outcome and cache
state. A tool that used 80% or more of its timeout is named in a
`Timeout budget warning:` line and in `summary.timeout_budget_warnings`, with or without
`--profile`. The warning only reports; no timeout is changed and nothing is retried. See
[Run Observations and Timeout-Budget Warnings](configuration.md#run-observations-and-timeout-budget-warnings).

To keep the caches of mypy, ruff and pylint under one directory, for example one a CI
job saves and restores, pass `--cache-dir <path>` or set `LINTRO_CACHE_DIR`. See
[Unified Tool Cache Directory](configuration.md#unified-tool-cache-directory---cache-dir).

## Tips and Tricks

### 1. Use Grid Formatting

Always use `--output-format grid` for better readability:

```bash
lintro check
```

### 2. Group by Error Type

When fixing multiple similar issues:

```bash
lintro check --group-by code
```

### 3. Focus on Specific Tools

For faster checks in large codebases:

```bash
# Only check Python formatting
lintro check --tools ruff

# Only check documentation
lintro check --tools pydoclint
```

### 4. Save Results for Analysis

```bash
# Save detailed report
lintro check --output quality-report.txt

# Review offline
cat quality-report.txt
```

### 5. Incremental Fixing

Fix issues incrementally by tool type:

```bash
# Fix formatting issues first (auto-fixable)
lintro format --tools ruff,prettier

# Then address linting issues
lintro check --tools pydoclint,yamllint
```

## Integration Examples

### Pre-commit Hook

Create `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: local
    hooks:
      - id: lintro
        name: Lintro Quality Check
        entry: lintro check --output-format grid
        language: system
        pass_filenames: false
```

### Makefile Integration

<!-- markdownlint-disable MD010 -- Makefile code block requires literal hard tabs -->

```makefile
.PHONY: lint fix check

lint:
	lintro check --output-format grid

fix:
	lintro format --output-format grid

check: lint
	@echo "Quality check completed"
```

<!-- markdownlint-enable MD010 -->

### VS Code Integration

Add to `.vscode/tasks.json`:

```json
{
  "version": "2.0.0",
  "tasks": [
    {
      "label": "Lintro Check",
      "type": "shell",
      "command": "lintro",
      "args": ["check", "--output-format", "grid"],
      "group": "test",
      "presentation": {
        "echo": true,
        "reveal": "always",
        "focus": false,
        "panel": "shared"
      }
    }
  ]
}
```

## Troubleshooting

### Common Issues

**1. Tool not found:**

```bash
# Check which tools are available
lintro list-tools

# Install missing tools
pip install ruff pydoclint
```

**2. No files to check:**

```bash
# Check file patterns
lintro check --output-format grid .

# Include specific file types
lintro check --output-format grid "**/*.py"
```

**3. Too many issues:**

```bash
# Focus on specific tools
lintro check --tools ruff

# Exclude problematic directories
lintro check --exclude "legacy,migrations"
```

**4. Permission errors:**

```bash
# Check file permissions
ls -la

# Run as the project owner; correct file ownership rather than running checks as root.
```

### Getting Help

- **Command help:** `lintro --help` or `lintro check --help`
- **List tools:** `lintro list-tools`
- **GitHub Issues:** Report bugs or request features
- **Documentation:** Check other guides in the `docs/` directory

## AI-Powered Features

AI is optional and off by default, with no default provider. Choose a provider and
transport explicitly. Anthropic and OpenAI support API and CLI transports; Cursor
supports CLI and the optional beta SDK/API via `lintro[cursor]`. Credentials and billing
depend on the selected transport and effective key/session.

If you already installed the `full` extra, read
[Using pydoclint with AI](#using-pydoclint-with-ai) before adding the AI extra.

```bash
# Install SDK dependencies for Anthropic or OpenAI
pip install 'lintro[ai]'
# For Cursor SDK/API instead: pip install 'lintro[cursor]'
```

For an Anthropic API summary, set `ANTHROPIC_API_KEY` and opt in explicitly:

```yaml
# .lintro-config.yaml
ai:
  enabled: true
  lint: true
  provider: anthropic
  transport: api
```

```bash
lintro check
# Request interactive fix suggestions in addition to enabled AI summaries
lintro check --fix
```

Diff review has its own `ai.review` opt-in. Request counts can vary with retries and fix
attempts; neither CLI transport nor subscription metadata guarantees free usage. Follow
the [AI Features Guide](ai-features.md) and [transport guide](ai-review-transports.md)
for credentials, dependencies and budgets.

## Next Steps

Now that you're familiar with the basics:

1. **Explore advanced features** - Check out the [Configuration Guide](configuration.md)
2. **Enable AI features** - See the [AI Features Guide](ai-features.md)
3. **Set up CI/CD** - See the [GitHub Integration Guide](github-integration.md)
4. **Use Docker** - Read the [Docker Usage Guide](docker.md)
5. **Contribute** - Check the [Contributing Guide](contributing.md)
6. **Look up a tool** - Open the [tool reference](tool-analysis/) for each integration's
   options, limits and comparison with the native tool

Welcome to the Lintro community! 🚀
