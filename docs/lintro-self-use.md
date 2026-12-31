# Lintro Self-Use: Eating Our Own Dog Food 🐕

This document explains how the Lintro project uses Lintro itself for code quality
assurance. This demonstrates the tool's capabilities and ensures we maintain high code
standards.

## 🎯 Philosophy

We believe in **"eating our own dog food"** - using Lintro on the Lintro codebase to:

- Validate the tool works correctly in real-world scenarios
- Maintain consistent code quality across the project
- Showcase Lintro's capabilities to users
- Catch issues early in development

## 🔧 Tools Used on This Project

Lintro runs multiple specialized tools on different file types:

### 🐍 Python Files (`lintro/`, `tests/`)

- **Ruff**: Fast Python linter and formatter
  - Checks import order, unused variables, code style
  - Auto-fixes many issues when possible
- **pydoclint**: Validates Python docstring completeness
  - Ensures all functions have proper documentation
  - Checks docstring format consistency

### 📄 YAML Files (`.github/`, configs)

- **Yamllint**: YAML syntax and style validation
  - Ensures proper indentation and structure
  - Catches common YAML errors

### 🟨 JavaScript/JSON Files

- **Prettier**: Code formatting for JS/JSON
  - Formats `package.json`, `renovate.json`
  - Ensures consistent JSON structure

### 🐳 Docker Files (when present)

- **Hadolint**: Dockerfile best practices
  - Security and optimization recommendations
  - Multi-stage build validation

## 🚀 GitHub Actions Integration

### 1. Quality-First Pipeline

Our CI pipeline runs Lintro **before** tests to catch quality issues early:

```yaml
jobs:
  quality-check: # 🔍 Lintro runs first
    name: 🔍 Code Quality (Lintro)
    steps:
      - run: uv run lintro check lintro/ tests/ --tools ruff,pydoclint

  test-coverage: # 🧪 Tests run after quality passes
    needs: quality-check
    name: 🧪 Tests & Coverage
```

### 2. Multi-Tool Analysis

Different tools for different file types:

```bash
# Python code quality
uv run lintro check lintro/ tests/ --tools ruff,pydoclint

# YAML validation
uv run lintro check .github/ --tools yamllint

# JSON formatting
uv run lintro check --tools prettier -- *.json
```

### 3. Auto-fixing

Lintro can automatically fix many issues:

```bash
# Auto-fix Python formatting issues
uv run lintro format lintro/ tests/ --tools ruff
```

## 📊 Current Quality Status

As of the latest run:

- **31 Python issues** detected by Ruff (mostly unused imports)
- **Auto-fixable**: Most issues can be resolved automatically
- **Docstring coverage**: Validated by pydoclint
- **YAML/JSON**: Well-formatted and valid

## 🔍 Local Development

Run the same checks locally during development:

```bash
# Check all Python files
uv run lintro check lintro/ tests/ --tools ruff,pydoclint

# Auto-fix issues
uv run lintro format lintro/ tests/ --tools ruff

# Check specific file types
uv run lintro check .github/ --tools yamllint
uv run lintro check package.json --tools prettier

# List all available tools
uv run lintro list-tools
```

## 🎨 Output Formats

Lintro provides multiple output formats for different use cases:

```bash
# Grid format (default) - nice tables
uv run lintro check lintro/

# Plain format - CI-friendly
uv run lintro check lintro/ --output-format plain

# JSON format - for tooling integration
uv run lintro check lintro/ --output-format json

# Markdown format - for documentation
uv run lintro check lintro/ --output-format markdown
```

## Where This Repository's `[tool.lintro]` Settings Go

Lintro's own settings will live only in `.lintro-config.yaml`; #1747 removes
`[tool.lintro]` from `pyproject.toml`. This repository still keeps these settings there.
Each row says where it moves, following the classification in
[Per-Tool Options](tool-options.md).

| Setting in `pyproject.toml`                    | Kind                       | Destination in `.lintro-config.yaml`                         |
| ---------------------------------------------- | -------------------------- | ------------------------------------------------------------ |
| `[tool.lintro] line_length`                    | Lintro-wide                | `enforce.line_length`, already set to the same 88            |
| `[tool.lintro.pip_audit] ignore_vulns`         | rule-without-native-home   | `tools.pip_audit.ignore_vulns`; works there today            |
| `[tool.lintro.pylint] include`                 | run                        | `tools.pylint.include`; works there today                    |
| `[tool.lintro.pylint] duplicate_code_baseline` | Lintro gate, not an option | A gate section #1747 adds; pylint never reads this key       |
| `[tool.lintro.module_size]` (all four keys)    | Lintro gate, not a tool    | A gate section #1747 adds; no tool owns the module-size gate |
| `[tool.lintro.ruff]`                           | None (the table is empty)  | Nothing to move; delete the table                            |

The two gate settings are not tool options, so they do not belong under `tools.<name>`.
Until #1747 gives them a home, `lintro/utils/duplicate_code.py` and
`lintro/utils/module_size.py` keep reading them from `pyproject.toml`.

## Where settings live

The configuration files at the top of the repository decide: `.lintro-config.yaml`,
`pyproject.toml` and the tools' own files. That is where people look, and it makes a
local run the same as one in CI.

A script or workflow only adds what depends on where it runs, such as the name of an
image or the format of a report. It never repeats or overrides a setting that a
configuration file can hold. When a setting really has to differ in CI, the workflow
says why.
