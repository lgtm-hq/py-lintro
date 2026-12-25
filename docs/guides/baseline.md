# Fingerprint baselines

A fingerprint baseline lets a legacy project acknowledge existing findings while failing
checks on new findings. Filtering is opt-in; without a CLI option or config entry,
findings remain unfiltered. The stricter execution checks described below apply to all
runs.

## Create, update, prune and show

### Create a reviewed baseline

```bash
lintro baseline create . --tools ruff,black
```

Creation refuses to overwrite an existing file. Review and commit the baseline with your
code; use the [certified producers](#supported-tools-and-scope).

### Check new findings

```bash
lintro chk . --tools ruff,black --baseline .lintro-baseline.json
```

### Update acknowledgements

```bash
lintro baseline update . --tools ruff
```

Update can accept new findings. Review the diff; do not use it automatically to make CI
pass. See [the update and prune rules](#update-and-prune-coverage-rules).

### Prune fixed acknowledgements

```bash
lintro baseline prune . --tools ruff
```

Prune never accepts new findings. Removal requires affirmative exact coverage; see
[pruning coverage](#update-and-prune-coverage-rules),
[rule changes](#rule-configuration-and-removal) and
[producer inspection limits](#exact-file-coverage-and-producer-limits).

### Show statistics without a scan

```bash
lintro baseline show
```

Show reads statistics without executing tools and can run from any directory.

## Invocation roots and baseline paths

Use `--baseline PATH` on these commands to choose a different file. Alternatively, set
`baseline: .lintro-baseline.json` in `.lintro-config.yaml` (or
`baseline = ".lintro-baseline.json"` under `[tool.lintro]`). CLI paths are relative to
the invocation directory; configured paths are relative to the project config. This also
applies to a `baseline` value inherited from global user config: it resolves at the
project config directory, or at cwd when there is no project config, rather than at the
global config directory. A `baseline` value must be a non-empty string; an empty
`baseline:` (null) means no baseline, and any other value fails configuration loading
with a one-line error.

### Global configuration and opt-out

A `baseline` key in the global user config opts every project into filtering. A project
without that file fails `lintro check` with an error that names the global config file;
set `baseline` in the project config, remove it from the global config, or pass
`baseline=False` (Python API) or `--no-baseline` (watch).

### Required invocation root

Filtering and `create`, `update`, and `prune` require running from the project config
directory. Without a project config, a `baseline` value from the global config resolves
at the invocation directory, which is then its root, so a value such as `sub/x.json`
works from the directory that contains `sub`. Otherwise, without a project config, they
require running from the resolved baseline file's directory, including when using an
explicit `--baseline` path. Other invocation directories fail before tools run, with the
required root in the error. This prevents an acknowledgement for root `a.py` from hiding
a new finding in `pkg/a.py` when invoked from `pkg`. To check a subdirectory, run from
the root and pass `pkg` as the scan path. With a project config, baseline files may live
in a separate directory without changing the root. Finding paths are relative to this
root and case-sensitive on every platform; case-only renames change their identity.
Commit the baseline alongside the code. Use one baseline per project root: version one
does not record its root, so sharing a baseline between different project configurations
can alias relative file identities. Creation refuses to overwrite a file. `show` reads
statistics without executing tools and can run from any directory.

### Review policy

Treat the baseline as a reviewed suppression policy. Review additions, changed
fingerprints, and increased occurrence counts alongside code changes: `update` can
acknowledge new regressions, so do not run it automatically to make a failing CI check
pass. Use `prune` to remove proven-fixed acknowledgements without accepting new ones.
Keep a separate unfiltered check for tools outside the supported selection.

## Supported tools and scope

Certified **check** findings currently come from `ruff`, `black`, `semgrep`, `bandit`,
and `pylint`. These producers certify native lint verdicts and complete reports. A
supported tool can still fail inspection or parsing; those errors cannot be
acknowledged. For `semgrep`, `bandit`, and `pylint` a report counts as complete only
when every record in it parsed: a report with even one record lintro had to drop is an
incomplete run (execution failed, findings not complete) that names the dropped records,
keeps the findings it could read, and cannot be baselined. The same holds for a Bandit
report naming files it could not scan, and for a Semgrep scan Semgrep could not fully
complete. That includes a Semgrep scan with taint fixpoint timeouts, which never fails
the run but is not accepted either, so a baseline write on a busy machine can be
refused: retry it with fewer jobs (`semgrep:jobs` 1 or 2). An existing baseline still
suppresses acknowledged findings in such a scan, and in one downgraded by
`semgrep:incomplete=warn`; only writing and pruning are refused. See
[Incomplete Semgrep scans](../configuration.md#incomplete-semgrep-scans).

A `pylint` run is complete only when pylint finished and analysed every file it was
handed. Its exit status is a bit field: the finding bits (2 error, 4 warning, 8
refactor, 16 convention) must each be explained by a message of that category in the
report, and the report must carry at least as many messages of each category as its own
`statistics.messageTypeCount` says. Every handed file must still be readable after the
run, because native configuration can disable the fatal message that would report it. A
fatal message (`F0001` for a missing file, `F0010` for an unreadable one, `F0002` for a
checker crash), an unexplained status bit 1, status bit 32 (usage error), a signal or
other crash, a missing or unparsable report, or a Python traceback on stderr all make
the run incomplete.

Status 1 is also how pylint reports a failed native gate. A `fail-on` gate whose only
messages are `info` messages (such as `locally-disabled`) is a complete lint failure,
and its findings can be baselined. A `fail-under` gate with no messages stays a failed
run, but it has no findings to acknowledge, so `lintro baseline` refuses it. A
`syntax-error` (`E0001`) finding is never acknowledged, like Ruff's `invalid-syntax`. An
incomplete pylint run also gives the duplicate-code gate no verdict, so its `R0801`
findings stay on the failing pylint result.

### Unsupported producers and incomplete reports

Other producers, including `shellcheck`, `hadolint`, `shfmt`, `dotenv-linter`,
`pydoclint`, `sqlfluff`, and `mypy`, do not yet certify failed findings for baselining.
Their findings stay visible and failing under `check --baseline`, even if the baseline
contains matching entries. A successful, fully inspected result with coherent findings
can participate without explaining a failure, but a nonzero native exit alone never
proves completeness.

The shared per-file runner does not certify reports from sequence-only parsers: some
parsers discard malformed records without counting them. Surviving findings and even a
zero report-level failure count cannot prove that no records were lost. These findings
remain unsuppressed until a complete-report statistics contract is available. Rejected
ShellCheck reports retain their full native output for diagnosis; the additional error
explanation includes only a bounded excerpt.

### Tool selection and transaction limits

Without `--tools`, management commands use the normal configured/default selection. If
**any active result** is incomplete or cannot certify its findings, `create`, `update`,
and `prune` abort the entire transaction and name the blocking tools and reasons. No
partial snapshot is written and no failing tool is silently dropped. For example,
`lintro baseline create . --tools ruff,mypy` aborts when mypy reports a type error, even
if Ruff's findings are complete. Use an explicit supported selection as above, and run
the remaining checks separately; their existing findings still need attention. Skipped
tools and tools with no matching files supply no coverage or acknowledgements; a scan
with no active tools also aborts.

This is a limited implementation of #438. A baseline across the full default tool set,
including the issue's mypy example, remains unsupported until those producers certify
their results. `fmt --baseline` additionally requires complete mutation and verification
results; unfixable residual findings may stay failing even for the check tools listed
above. The list is not a promise that every formatter can acknowledge residual findings.

## Design for #438

### Severity history and public quality counts

The existing `.lintro/severity-baseline.json` is an automatic, scoped record of severity
**counts** used for comparison with the previous check. It does not acknowledge
individual findings and is not a suppression list. The new explicit
`.lintro-baseline.json` is separate. Fingerprint-filtered runs do not compare or record
severity history, so raw and filtered populations are never mixed.

`lintro badge` always reports unfiltered severity counts. A configured fingerprint
baseline does not change this public quality claim, and a missing or invalid baseline
file does not prevent a badge scan. The Python API's `check`, `check_run`, `format`
(`fmt`), and `format_run` (`fmt_run`) accept `baseline=False` to explicitly disable
filtering, including loading the configured file. Omission or `baseline=None` uses the
project configuration; a string path overrides it. An unconfigured baseline file is
never loaded just because it exists. Callers publishing quality counts should opt out
explicitly, as the badge does.

The executor's `run_lint_tools_simple` also uses the configured baseline when its
`baseline` argument is omitted, and accepts the same `baseline=False` opt-out as the
public API. Watch mode passes `--no-baseline` through to it as `baseline=False`. Watch
validates the baseline once at startup and exits with an error, before watching, when
the file is missing or invalid; `--no-baseline` watches without it. Each run then
re-reads the file, so edits apply on the next batch.

### Fingerprint format and identity limits

Version 1 matches the tuple `(tool, relative file, rule code, SHA-256(message))`. Line
and column are excluded from identity; the stored line is only a hint. Messages
normalize CRLF to LF but preserve all other content, including numbers: removing
arbitrary numbers would also hide meaningful changes to a diagnostic. Counts preserve
multiplicity: acknowledging one occurrence cannot hide two. Entries are sorted
deterministically and contain no full messages. Relative finding paths allow reuse
between clones of the same project only when tool messages are stable: absolute paths,
clone-specific text, or changing numbers embedded in messages still change their hashes.
Paths outside the invocation root and findings exceeding the schema limits (including
paths longer than 4096 characters and rule codes longer than 1024 characters) cannot be
acknowledged and remain visible. File moves and changed messages or rule codes are new
findings.

### Filtering order and failure states

Filtering runs after execution, AI enhancement, and the format verify pass, before final
display or serialization. The order is deliberate: AI fixes can change files, so the
filter must see the final findings, and an AI gate stays independent of
acknowledgements. Baselined findings are therefore still sent to the AI when AI is
enabled. It filters detected and residual findings separately and recomputes totals,
severity counts, success, and measured fix accounting. Baselined findings are reported
separately, never counted as fixes. Timeout, parse-failure, unknown residual, unknown
inspection, and unexplained failure states remain failures. A failed producer must
explicitly certify that its findings fully explain the failure before they can be
acknowledged. The supported check tools above supply this proof from their native exit
statuses and reports. Other failed producers retain their findings until they supply
that proof. Whenever findings are acknowledged, cached display text and native
diagnostic output are cleared, including when retained findings keep the result failing.
Final display and serialization use the retained structured findings. Incomplete results
preserve their findings and execution-error output. Live diagnostic display is deferred
when a baseline is active so final structured findings reflect filtering.

What a user sees for an incomplete native report: the result keeps every finding and its
native output, filtering is skipped for that tool, and when it has findings a warning
such as `Baseline not applied to ruff: report has 1 parse failure(s)` names the reason.
The run fails. A clean result from a producer that does not certify failed findings is
still complete: it has nothing to filter, so it passes with no warning and a baselined
count of zero.

### Output formats and baselined counts

Baselined counts appear in the JSON output (`baselined_count` per tool and
`summary.total_baselined`, in both `--output-format json` and JSON report files) and in
the console summary line `N issues (M baselined)`, which every stdout format except
JSON, SARIF, CSV, and Markdown prints. SARIF, CSV, and Markdown output, and report files
other than JSON, list only the retained findings and carry no baselined count.

### Source-parse diagnostics

**Source-parse diagnostics.** A finding that says the producer could not parse the
source file (Ruff's `invalid-syntax`; older Ruff releases used a null code or `E999`) is
never acknowledged: `create` and `update` do not record it, and filtering leaves it
visible even if a matching entry exists. Ruff skips other rules for a file it cannot
parse while still listing that file as inspected, so such a file also supplies no exact
coverage: `update` and `prune` keep every entry for it until it parses again. An
existing `invalid-syntax` entry in a baseline no longer acknowledges anything.

### Format accounting limits

Format accounting matches fingerprint occurrences across the filtered initial and
residual lists, so line shifts do not cancel fix credit. If formatting introduces a new
residual identity or an extra occurrence, the initial count still describes only the
actual detected findings. The current result model requires
`initial = fixed + remaining` and has no introduced-finding counter, so such a result
uses explicit unknown accounting: `fixed` and `remaining` are null, both finding lists
are retained, the reason records matched fixes and introduced occurrences, and the run
fails. Unrepresentable identities also leave accounting unknown. Partial or already
unknown producer accounting is preserved without baseline suppression.

### Update and prune coverage rules

`update` adds currently observed findings and removes fixed entries only where there is
affirmative complete, exact file coverage. Unseen tools and files, unknown coverage,
skipped checks, execution failures, and incomplete reports retain their old entries.
`prune` only removes entries; it never acknowledges new findings. A partial tool
selection cannot discard the other tools' entries. User `--tool-options` overrides make
rule coverage unknown for each named tool, even when its file coverage is exact. For
those tools, `update` can add observations, but neither `update` nor `prune` removes old
entries or reduces occurrence budgets. Other tools retain their coverage claims.
Management scans ignore the configured fingerprint baseline and do not invoke AI or
install dependencies.

### Rule configuration and removal

Native project configuration and configured tool options (including
`[tool.lintro.<tool>]`) still determine which rules are observed. Rule coverage is not
compared with previous scans. Disabling a rule there can let `update` or `prune` remove
its entries on fully covered files; re-enabling the rule then exposes those findings
again. This is a decided limit of version one, not an oversight: recording the active
rule set needs a schema change and a per-producer rule listing that no certified
producer supplies yet. Review removals in the baseline diff after changing rule
configuration.

### Exact file coverage and producer limits

The boolean `inspected_files` proves that some work happened, not which files were
examined. Until #2609 supplies coverage throughout the tool registry, pruning must not
infer it from requested directories or the paths in diagnostics. The additive
`ToolResult.inspected_paths` contract names exact files a producer successfully
examined. The shared per-file check runner leaves exact coverage unknown: native
exclusions in tools such as pydoclint, sqlfluff, and dotenv-linter can skip even
explicit file arguments and exit successfully. These tools can acknowledge observed
findings, but cannot remove old entries until they supply affirmative per-file
inspection proof. Baseline management asks Ruff for its native `--show-files` list,
respecting native exclusions. Both Ruff discovery and formatter reports must match
actual invocation identities, without duplicate identities. Multiline names, terminal
control characters, and ambiguous resolved names make coverage unknown for the
invocation. Ruff's lint discovery alone does not prove formatter coverage. When the
format check completes, management also requires the formatter's verbose per-file
execution records and matching completion counts. Coverage is the intersection of the
lint and formatter file sets. Disabled format checks, formatter exclusions, unknown
trace formats, and incomplete reports cannot remove `FORMAT` acknowledgements.

### Black coverage and deleted files

Black management scans request verbose output and use only affirmative per-file native
verdicts: would reformat, already formatted, or unchanged according to Black's cache.
Requested inputs, discovery messages, exclusion messages, and summary counts alone do
not authorize pruning. Black's separate E501 supplement does not yet supply exact file
coverage, so E501 entries are retained. Other producers retain entries until they supply
exact coverage. Producers list uncovered codes in `uninspected_codes` to narrow their
coverage claim. Exact coverage must also be certified before it can prune: a result that
sets `inspected_paths` must set `findings_complete` or name `uninspected_codes`,
otherwise its findings may be partial and its entries are retained. After a completed
inspection proves a formatting finding fixed, `update` and `prune` remove its
acknowledgement; a later regression fails the check. An execution failure cannot remove
entries. Occurrence budgets shrink only over the same coverage. Deleted files are
retained because their absence alone is not a successful inspection.

### File validation, locking and recovery

Baseline JSON is untrusted input. Unknown schema versions, unexpected or duplicate JSON
members, repeated entries, non-canonical paths, parent traversal, absolute paths,
invalid hashes or counts, and oversized files fail closed before tools run. Writes use
an exclusive sibling lock and an atomic replacement; an error leaves the existing
baseline intact. `update` and `prune` take the lock before their scan and hold it until
the write, so another writer cannot change the file between the scan and the merge; a
concurrent management command fails with the lock error instead. After the replacement,
the writer also flushes the parent directory on POSIX so the new file survives a crash.
If the filesystem does not support a directory fsync (some network mounts), the write
still succeeds and a debug line is logged. Replacements preserve the existing file's
permission mode only: the replacement is owned by the user and group of the writing
process, not the previous owner. Creation uses ordinary file permissions restricted by
the process umask. Ctrl-C and errors release the lock, but a writer killed by a signal
such as SIGTERM, including a CI timeout, can leave a sibling `.lock` file. Confirm that
no baseline management command is active before removing that lock and retrying; locks
are never removed automatically by a later writer. No rule packs (#3023), provenance, or
broader ignore system (#1610) are introduced here.

## Execution checks for all runs

These fail-closed checks also apply without a fingerprint baseline:

- Ruff's lint check requires a structured report, including `[]` for a clean result.
  Empty stdout fails, and diagnostics without positive line and column locations count
  as parse failures rather than a complete report. A run that prints no report (empty
  stdout, or non-JSON output behind an exit other than 0 or 1) is logged as an execution
  or configuration error with Ruff's own message, not as unparsed diagnostic records.
- Bandit treats a run that could not execute, printed no usable JSON (including empty
  stdout at exit 0), listed files it could not scan, reported a non-list `errors`
  container (one parse failure), or contained finding records lintro could not parse
  (one parse failure each, whether or not other findings parsed) as an execution
  failure. Inspection stays unknown, so such a run never updates a baseline. Files
  Bandit could not scan and dropped records are named instead of the raw report. When no
  Python files match, the result is still "no files", not a failure.
- Stylelint, html-validate and Vale print a report on every completed run, even a clean
  one (`[]`, or `{}` for Vale). Empty output, a failed exit with nothing parsed, Vale's
  runtime-error object (one parse failure, not one per key) and a report with malformed
  records are execution failures with unknown inspection. Real findings are kept, and
  the output names the reason with the tool's first message lines instead of the raw
  report. A missing Stylelint or Vale configuration is still a skip. Stylelint's report
  extraction treats JSON-like text inside a log line (a `[12:00:01]` timestamp, a
  `[1/3]` counter, a quoted `"["`) as log text unless it looks like a report record. A
  Stylelint fix stage that measured nothing leaves fixed and remaining counts unknown
  instead of guessing them. Stylelint prints a report from `--fix` and from the re-check
  on every completed run, so empty output from either stage, at any exit code, counts as
  measuring nothing, as does a crash with nothing parsed.
- SQLFluff keeps its lint diagnostics per execution instead of on the cached plugin
  instance. A lint invocation without a usable report or verdict is an execution failure
  named with SQLFluff's own message (for a Python traceback, the exception line), not a
  malformed report or a clean file, and it leaves fix accounting unknown. That covers
  empty stdout at any exit (for example a `.sqlfluff` with a broken section header), a
  failed exit that prints text instead of JSON (`Error: Unknown dialect 'bogus'`), any
  exit other than 1 with violations, and a timeout.
- golangci-lint prints its JSON report on every completed run and writes its logs and
  errors to stderr. A failed exit without an `Issues` report (a broken `.golangci.yml`,
  a build or lock error), empty output, a malformed report, and a failed exit beside a
  valid report with no findings (the concurrency exit 3) are execution failures with
  unknown inspection. Only a malformed report counts parse failures. The output names
  the reason, and the module when several ran, instead of the raw report. In `fmt`, a
  stage without a complete report leaves fixed and remaining counts unknown, and merging
  several modules keeps that unknown residual, the execution failure and any timeout. A
  `--fix` run that logs an error beside a valid report (for example
  `Failed to fix issues: ... permission denied` for a read-only file) is incomplete the
  same way, and its output quotes that error.
- OSV-Scanner runs with `--verbosity error`, so a scan that went well prints nothing on
  standard error. A run is a complete scan only when stdout is exactly one JSON scan
  report (a `results` list, only the top-level keys osv-scanner's report has, nothing
  before or after it) and either standard error is empty (exit 0, or exit 1 with
  vulnerabilities in the report) or everything on it is the one allow-listed message: a
  failed transitive-dependency resolution
  (`extracting as transitivedependency/requirements` or `.../pomxml`; from osv-scanner
  2.8.0, `Error running transitivedependency/requirements enricher`,
  `failed resolution for <path>: ...`) naming one existing file, whose whole error is
  the registry's answer that it has no such package or version or that no version
  satisfies the requirements. Such a run (exit 127 without findings, 1 with them) is
  complete and carries a note naming the manifest: the console prints it under the
  tool's result, the summary table's Notes column says "indirect dependencies not
  resolved", the Markdown, HTML and plain-text reports print it, CSV reports carry it in
  a `notes` column, and JSON keeps it under `metadata.notes`, while `output` stays
  OSV-Scanner's raw report. An `Error during extraction` (2.8.0: `Error running`) error
  that names exactly one path, an existing file under an excluded path, is dropped, as a
  finding for that file would be; one that also names another path is kept. Anything
  else on standard error, at any exit code and in any order, makes the run an execution
  failure with unknown inspection: an unreadable or malformed lockfile, a resolver or
  OSV API outage, a broken configuration, an error lintro has never seen. The findings
  OSV-Scanner reported are kept and its standard error is quoted verbatim. A failed exit
  with nothing on standard error, and a run without a complete report, are execution
  failures too. "No package sources found, --help for usage information." as the whole
  of standard error at exit 128 is a no-files run; beside an extraction error, or with
  any other text on its line, it is incomplete. OSV-Scanner does not report every source
  it under-reads: a lockfile in a format version it does not support
  (`"lockfileVersion": 99`) is logged as "found 0 packages" with no error and still
  reads as a complete scan. lintro requires osv-scanner 2.6.0 or newer because 2.4.0 to
  2.5.1 under-read the same way, with exit 0 and nothing on standard error: they read
  only the first document of a two-document `pnpm-lock.yaml`. An older binary is refused
  as below the minimum and fails the run. Known limit: 2.7.0 skips npm packages that
  have no `resolved` field in `package-lock.json` (fixed in 2.7.1); it is not yet on
  osv-scanner's known-bad list because lintro still pins 2.7.0 (#3556), so upgrade 2.7.0
  to 2.7.1. See
  [the configuration guide](../configuration.md#osv-scanner-configuration).
- commitlint reads commit messages, not files. A completed run (a clean exit or reported
  violations) counts as inspected. A failed exit with no violation (a broken
  `commitlint.config.js`) is an execution failure with unknown inspection, named with
  commitlint's own message.
- Fix convergence retries stop at the first pass that failed to execute, timed out,
  could not measure its residual, or printed a malformed report, so a later clean pass
  cannot replace that failure. Such a pass, the first one included and with retries
  disabled, reports unknown fixed and remaining counts. Findings from a failed later
  pass are kept beside the first pass's, each finding once. The run-level verify pass
  keeps them too: an unknown verification adds what a partial check reported instead of
  cutting the findings back to the pre-fix ones, and a check that answers for some files
  keeps the incomplete stage's findings on files it did not examine.
- The shared per-file check runner accepts a nonzero exit as a complete lint verdict
  only when it is a declared findings exit status and has parsed findings. Other nonzero
  exits are execution errors even if some findings were parsed. This also applies to the
  fix runner's initial check; unknown execution is never a clean check.
- A format verification pass that cannot confirm inspection leaves `inspected_files`
  unknown. It supplies no affirmative inspection evidence for subsequent consumers.
