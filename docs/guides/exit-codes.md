# Exit Codes

`lintro check` and `lintro format` report their results through the process exit code.
Use `--exit-code-detail` to distinguish findings from runs without a usable verdict. See
[format exit codes](#format-exit-codes) for fixes and dry runs.

## Default contract

| Code | Meaning                                                                       |
| ---- | ----------------------------------------------------------------------------- |
| `0`  | Every tool that ran passed. Skipped and (non-strict) unavailable tools pass.  |
| `1`  | Findings, or a tool failed for any reason.                                    |
| `2`  | Usage error: an unknown option, a bad option value or an invalid `ai:` setup. |

Under the default contract a tool that crashed, timed out or could not load its own
configuration exits `1`, exactly like a lint finding. The difference is visible only in
the report: JSON carries `execution_failed`, `timed_out` and `status`. The default does
not change; making the detailed contract the default would be a major release.

With `--fail-if-no-tool-could-run`, a run in which no tool could run exits `1`, or `3`
under the detailed contract below.

## Detailed contract

Turn it on for one run with the flag, or for every `lintro check` run in the config:

```bash
lintro check --exit-code-detail
```

```yaml
# .lintro-config.yaml
execution:
  exit_code_detail: true
```

The flag wins over the config key; `--no-exit-code-detail` turns a configured `true` off
for one run.

| Code | Meaning                                                                  |
| ---- | ------------------------------------------------------------------------ |
| `0`  | Pass.                                                                    |
| `1`  | Findings only: every tool that ran gave a complete verdict.              |
| `2`  | Usage error: a bad option, `--tools` value, lintro config or named file. |
| `3`  | At least one tool has no usable verdict. `3` wins over `1`.              |

### Usage error or no verdict

The rule: if the input the user gave lintro is wrong, the run is a usage error (`2`); if
the input was fine but something the run needs was missing or failed, there is no
verdict (`3`).

- `2`: an unknown option or option value (Click reports these); a `--tools` value lintro
  rejects (an unknown tool, an advisory tool such as an AI finder, or `pytest`, which
  belongs to `lintro test`); a `.lintro-config.yaml` or `ai:` section that fails
  validation; a lintro config file that is missing or cannot be read, including a
  `LINTRO_GLOBAL_CONFIG` path that does not exist; a tool option lintro rejects, from
  `--tool-options` or `[tool.lintro.<tool>]` (for example a `line_length` that is not a
  positive integer); a file the user named that cannot be loaded, such as the
  `--baseline` file or the one the `baseline:` config key names.
- `3`: a tool that crashed, timed out or could not load its own configuration file; an
  unavailable tool under strict mode; a module the module-size gate could not read; a
  `--diff` base that cannot be resolved, including a mistyped ref, because without a
  base no file set and so no verdict is possible.

A tool has **no usable verdict** when its result fails the run and one of these holds:

- it failed to execute (a crash, a refused command, a config file it could not load);
- it timed out;
- its findings are incomplete and that blocks the run (part of its report could not be
  parsed, or it failed without reporting a single finding);
- it was unavailable (not installed, below the minimum version, or a refused version)
  and [strict mode](../configuration.md#strict-mode-for-missing-tools) is on, or it is a
  refused security scanner.

These do **not** produce `3`:

- a skipped tool, or a tool with no files to check;
- an unavailable tool without strict mode, which passes as it does by default;
- a coverage gap the configuration downgraded to a warning (for example
  `semgrep:incomplete=warn`): the tool's result passes, so it is not a blocking gap.
- Semgrep taint fixpoint timeouts, which depend on machine load and never fail the run
  (see [Incomplete Semgrep scans](../configuration.md#incomplete-semgrep-scans)).

`3` is decided from each tool's outcome, never from `findings_complete`, which older
plugins leave at its default.

## Interaction with other features

- **Fingerprint baseline.** A [baseline](baseline.md) never turns `3` into `1`, and an
  incomplete run under the detailed contract is not mistaken for a forced failure. A
  baseline only removes acknowledged findings, so a run whose only failures were those
  findings can still go from `1` to `0`.
- **AI policy gates.** `ai.fail_on_unfixed` and `ai.fail_on_ai_error` force at least
  `1`. They never lower a `3`: when `ai.fail_on_ai_error` aborts a run whose result is
  already `3`, the AI error is printed and the run still exits `3`. Under the default
  contract the AI error propagates as before.
- **Runs that stop before any tool runs.** An invalid `--tools` selection exits `1` by
  default and `2` under the detailed contract. A `--diff` base that cannot be resolved
  exits `1` by default and `3` under the detailed contract. Declining the confirmation
  prompt still exits `0`.
- **Lintro configuration errors.** A `.lintro-config.yaml` that cannot be parsed or
  read, a missing `LINTRO_GLOBAL_CONFIG` file, or a baseline file that cannot be loaded,
  exits `1` by default and `2` under the detailed contract. A rejected lintro tool
  option stops the run before any tool starts under the detailed contract and exits `2`;
  by default it is reported as that tool's failure and exits `1`. Which contract
  applies: the `--exit-code-detail` / `--no-exit-code-detail` flag when given; otherwise
  `execution.exit_code_detail` when the config loaded (so a configured `true` covers an
  unloadable baseline); otherwise the default, because a config that failed to load
  cannot turn the detailed contract on.
- **commitlint's stdin mode.** With `commitlint:message_from=stdin`, a message that
  breaks an error-level rule exits `1`, and one with only warnings exits `0`. A missing
  or unloadable commitlint config, a rule that throws, or a commitlint that is not
  installed exits `3`. Selecting another tool beside commitlint, a terminal or closed
  stdin and an empty message exit `2`. See
  [Linting one message from stdin](../configuration.md#linting-one-message-from-stdin).
- **Chained commands.** `lintro fmt , chk --exit-code-detail` exits with the highest
  code of its commands, so a `3` from any of them wins over `1` and also over a `2` from
  another command in the chain.
- **`execution.fail_fast`.** It does not stop the run today, so it has no effect on the
  exit code.
- **`lintro test`.** It keeps the default 0/1 contract.
- **The Python API.** `lintro.api.check()` reads `execution.exit_code_detail` from the
  config, so `LintroResult.exit_code` can be `3` when it is on.

## Format exit codes

Use `lintro fmt --exit-code-detail` to apply fixes or
`lintro fmt --dry-run --exit-code-detail` to preview them without editing source files.
The same flag works with `format` and `fix`. The `execution.exit_code_detail` config key
applies only to `check`, so format runs require the flag.

| Code | `fmt`                                        | `fmt --dry-run`   |
| ---- | -------------------------------------------- | ----------------- |
| `0`  | Clean or fully fixed                         | No changes needed |
| `1`  | Issues remain after fixing                   | Changes pending   |
| `2`  | Invalid arguments, lintro config or baseline | Same              |
| `3`  | No usable verdict                            | Same              |

A crash, timeout, unreadable module or unavailable tool under `--strict-missing-tools`
takes precedence over findings. Without the flag these failures still exit `1`.

## `lintro review` is different

`lintro review` has its own contract and ignores `exit_code_detail`: `0` reviewed with
no P1 findings, `1` reviewed and found P1 findings (or reviewed nothing), `2` could not
review because of a context or provider failure. Its `2` means "no verdict", where
`lintro check` uses `3` and keeps `2` for usage errors.
