# Black Tool Analysis

## Overview

Black is the Python code formatter that provides opinionated, deterministic formatting.
This analysis compares Lintro's wrapper implementation with the core Black tool.

## Core Tool Capabilities

Black provides a stable set of formatting capabilities:

- Code formatting with stable, minimal-diff output
- Check mode (`--check`) and write mode (default)
- Configuration via `pyproject.toml`
- Options such as `--line-length`, `--target-version`, `--fast`, `--preview`, and
  `--diff`

## Lintro Implementation Analysis

### ✅ Preserved Features

- Formatting via Black with check and write flows
- Respect for Black's configuration in `pyproject.toml`
- Standard CLI behavior surfaced through the wrapper

### ⚙️ Runtime Options (Pass-through)

Lintro exposes a subset of Black's CLI options for controlled pass-through:

- `line_length` → `--line-length`
- `target_version` → `--target-version`
- `fast` → `--fast`
- `preview` → `--preview`
- `diff` → `--diff` (when formatting during fix)

These can be provided via `--tool-options` or through `[tool.lintro.black]` in
`pyproject.toml`.

```bash
# CLI overrides
lintro check . --tool-options "black:line_length=100,black:target_version=py313"
lintro format . --tool-options "black:fast=True,black:preview=True"
lintro format . --tool-options "black:diff=True"
```

```toml
[tool.lintro.black]
line_length = 100
target_version = "py313"
fast = false
preview = false
diff = false
```

### 🧩 Cooperation with Ruff

When Ruff and Black are both selected and Black is runnable, Ruff focuses on linting by
default while Black owns Python formatting. If Black is unavailable or fails its version
gate, Ruff's formatting stages stay enabled by default when Ruff is runnable. Explicit
Ruff `format` and `format_check` overrides still apply. Use
`lintro check --explain-order` to inspect resolved ownership. Legacy
`[tool.lintro.post_checks]` configuration is ignored.

Black also uses an optional Ruff E501 check to report long lines it cannot wrap. Missing
Ruff adds a visible skip note while preserving Black's own verdict. An E501 execution or
report failure fails the Black result; a timeout also sets `timed_out`. This includes
invalid Ruff configuration (exit code 2), even when Black's own configuration is valid.
A file Ruff could not read (Ruff warns `Failed to lint` and still exits 0) is an E501
failure too, not a clean measurement.

In a nested project the E501 check runs at the length Black itself uses (#3079). Without
`enforce.line_length` or a `line_length` option, lintro finds each file's Black
configuration by Black's rules (nearest `.git`, `.hg` or `pyproject.toml` with
`[tool.black]`, walking up) and runs Black and the E501 check once per distinct
configuration. The `pyproject.toml` lintro itself loads keeps its earlier behaviour: the
E501 check reads Ruff's own configuration. A configuration Black cannot parse fails the
result instead of falling back to a default length. If Ruff did not run for part of a
fix run's verification, E501 findings from before the fix stay in the remaining count
rather than counting as fixed.

During formatting, a failed initial E501 check stops the operation before Black writes
changes. If the final E501 check is unavailable, earlier E501 findings are retained and
only the measured reduction in Black formatting issues counts as fixed.

### Incomplete Black reports

Lintro reads Black's per-file text report, so a run whose report is incomplete cannot
certify inspection or fix counts:

- An incomplete initial check (for example, one file with a syntax error) makes
  `lintro format` change nothing, the same as prettier and oxfmt. An initial check that
  times out leaves the initial count unknown rather than reporting 0.
- If the formatting pass or the final check fails, the findings from the completed
  initial check (or, with `diff`, the completed diff preview) are kept and still read
  "Would reformat file". A final report that gives only a summary count adds findings
  only beyond the ones already kept.
- A reported file name that matches none of the files Black was given, such as a name
  split by a CR or LF character, counts as a parse failure.
- `quiet = true` in `[tool.black]` makes Black print no report at all. Lintro then fails
  the run and says so; remove the setting to check or format with lintro.

## Usage Comparison

### Core Black

```bash
# Check
black --check src/

# Format
black src/

# With options
black --line-length 100 --target-version py313 src/
```

### Lintro Wrapper

```bash
lintro check src/ --tools black

# Apply supported fixes
lintro format src/ --tools black
```

With CLI overrides:

```bash
lintro check src/ --tool-options "black:line_length=100,black:target_version=py313"
```

## Configuration Strategy

- Primary configuration via Black's own `pyproject.toml`
- Optional overrides via `[tool.lintro.black]` and `--tool-options`
- Black owns formatting on `*.py`; the derived order runs it after ruff

## ⚠️ Limited/Missing Features

- Black native diagnostics are parsed from text. Lintro can serialize the resulting
  findings as JSON.
- Only a curated subset of Black options are passed through at runtime
- No stdin-based formatting via wrapper (run core Black for advanced usage)

## Recommendations

- Select Black alongside Ruff for Python formatting; ownership depends on runnable tools
  and explicit Ruff overrides, not a separate post-check configuration
- Prefer `pyproject.toml` for defaults; use `--tool-options` for ad-hoc runs
