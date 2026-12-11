# Exit Codes

`lintro check` reports its result through the process exit code. By default the contract
has two values. An opt-in detailed contract adds a third, so automation can tell "the
code has lint findings" apart from "a tool could not give a verdict".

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

| Code | Meaning                                                     |
| ---- | ----------------------------------------------------------- |
| `0`  | Pass.                                                       |
| `1`  | Findings only: every tool that ran gave a complete verdict. |
| `2`  | Usage error (unchanged; Click owns this code).              |
| `3`  | At least one tool has no usable verdict. `3` wins over `1`. |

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

`3` is decided from each tool's outcome, never from `findings_complete`, which older
plugins leave at its default.

## Interaction with other features

- **Fingerprint baseline.** A [baseline](baseline.md) never turns `3` into `1`, and an
  incomplete run under the detailed contract is not mistaken for a forced failure. A
  baseline only removes acknowledged findings, so a run whose only failures were those
  findings can still go from `1` to `0`.
- **AI policy gates.** `ai.fail_on_unfixed` and `ai.fail_on_ai_error` force at least
  `1`. They never lower a `3`.
- **Runs that stop before any tool runs.** An invalid `--tools` selection or a `--diff`
  base that cannot be resolved exits `1` by default and `3` under the detailed contract.
  Declining the confirmation prompt still exits `0`.
- **Lintro configuration errors.** A `.lintro-config.yaml` that cannot be parsed exits
  `1`, or `3` when `--exit-code-detail` is on the command line. The config key cannot
  apply here, because the config never loaded.
- **Chained commands.** `lintro fmt , chk --exit-code-detail` exits with the highest
  code of its commands, so a `3` from any of them wins over `1` and over `2`.
- **`execution.fail_fast`.** It does not stop the run today, so it has no effect on the
  exit code.
- **`lintro fmt`, `lintro fmt --dry-run` and `lintro test`.** They keep the default 0/1
  contract; the flag exists on `lintro check` only, and the config key applies to
  `check` runs only.
- **The Python API.** `lintro.api.check()` reads `execution.exit_code_detail` from the
  config, so `LintroResult.exit_code` can be `3` when it is on.

## `lintro review` is different

`lintro review` has its own contract and ignores `exit_code_detail`: `0` reviewed with
no P1 findings, `1` reviewed and found P1 findings (or reviewed nothing), `2` could not
review because of a context or provider failure. Its `2` means "no verdict", where
`lintro check` uses `3` and keeps `2` for usage errors.
