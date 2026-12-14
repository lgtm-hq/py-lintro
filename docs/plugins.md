# Creating Lintro Plugins

This guide explains how to create **third-party tool plugins** for Lintro. A plugin is a
normal Python package published to PyPI (or installed from anywhere) that adds one or
more tools to Lintro without any change to the Lintro core repository.

## Overview

Lintro uses a plugin architecture that lets you add support for new linting and
formatting tools. Every built-in tool is one package under `lintro/tools/<tool>/`;
external tools ship in their own distributions and are discovered automatically at
startup via Python entry points in the **`lintro.tools`** group.

A built-in tool package looks like this (#2311):

```text
lintro/tools/<tool>/
├── __init__.py      # re-exports the plugin and the helpers other packages use
├── definition.py    # @register_tool plugin class + its ToolDefinition
└── ...              # command builders, executors, per-tool processing
```

`ruff` and `pytest` are the worked examples. Plugin discovery enters each package
through its `definition` module — importing it runs the package `__init__`, so the
package's own re-export surface comes along — which is what registers the tool. There is
no central list to append to.

One exception: a shared helper package with no `definition.py` registers nothing and is
indexed by its public modules instead. `lintro/tools/ts_checker/` is the only such
package today; it holds the base, command and execution helpers that `tsc` and `vue_tsc`
share, and it still appears in the duplicate-code gate scope.

An external plugin gets the exact same lifecycle as a built-in tool: config injection,
file discovery, subprocess execution, output normalization, and per-invocation execution
isolation.

> **Security note:** Installing a Lintro plugin means running its code. A plugin is
> ordinary Python and executes with your privileges the moment it is discovered. This is
> the same trust model as installing any `pip` package — only install plugins from
> sources you trust.

## Entry Point Registration

Register your plugin in the installing package's `pyproject.toml`. The entry-point
**name** is only a label; the actual tool name comes from the plugin's
`ToolDefinition.name`.

```toml
[project.entry-points."lintro.tools"]
my-tool = "my_package.plugin:MyToolPlugin"
```

The value points to the plugin **class** (`module:ClassName`).

Plugins packaged against the previously documented `lintro.plugins` group are still
discovered for backward compatibility, with a deprecation warning logged at startup.
Update existing packages to the `lintro.tools` group.

## Plugin API Version

The plugin-facing contract is versioned so that core refactors never silently break — or
crash — an installed plugin. The current version is **2**, exposed as
`lintro.plugins.LINTRO_PLUGIN_API_VERSION`.

Declare the version your plugin targets as a class attribute:

```python
from lintro.plugins.base import BaseToolPlugin


class MyToolPlugin(BaseToolPlugin):
    LINTRO_PLUGIN_API_VERSION = 2
    ...
```

At load time Lintro compares this against its own version. A plugin built for an
incompatible major version is **logged and skipped**, never loaded. Declaring the
attribute is required: undeclared versions and non-integer values (including booleans)
are rejected before the plugin is instantiated or executed. Importing the entry-point
module still runs its module-level code, so keep tool execution out of imports.

Pin the integer version your plugin implements. **Do not import the running core's
version to set this attribute**: that automatically opts old code into future contracts
without a migration and bypasses the compatibility check.

### Migrating from plugin API v1 to v2

API v2 is a breaking change to result collections and issue fixability. Upgrade the
plugin package to a v2-compatible release, or make these changes before declaring
`LINTRO_PLUGIN_API_VERSION = 2`:

- `ToolResult.issues` and `initial_issues` require `Sequence[BaseIssue]` and default to
  `()`. `metadata` requires `dict[str, Any]` and defaults to a fresh `{}`. Omit empty
  arguments or pass empty containers; replace `issues=issues if issues else None` with
  `issues=issues`, and remove explicit `None` for these three fields. Passing `None`
  raises `TypeError`. Missing or unparseable results must remain failures
  (`success=False`); an empty collection does not prove a clean run. Fix accounting
  counts still use `None` for unknown, and failed fix measurements must set
  `residual_unknown=True` with a reason rather than inventing zero counts.
- `BaseIssue.fixable` is now a writable boolean dataclass field, defaulting to `False`.
  A subclass's read-only `@property def fixable` prevents the inherited initializer from
  assigning the field and raises `AttributeError`. Replace that property with the
  inherited field, supplying `fixable=` when constructing the issue or computing it in
  `__post_init__`. For example:

  ```python
  from dataclasses import dataclass

  from lintro.parsers.base_issue import BaseIssue


  @dataclass
  class MyIssue(BaseIssue):
      code: str = ""

      def __post_init__(self) -> None:
          self.fixable = self.code == "FORMAT"
  ```

  Recompute the field if the inputs used to derive it change after construction.

- Issues without a per-issue fix signal remain `fixable=False`. If a fix-capable tool
  should include such findings in `fmt --dry-run` estimates, set
  `PREVIEW_FIXABLE: ClassVar[bool] = True` on its issue subclass (import `ClassVar` from
  `typing`). This opt-in affects only the preview; public fixability in totals, issue
  sections and structured findings remains false.

Plugin API v1 and undeclared plugins are skipped with a migration diagnostic. A plugin
that incorrectly advertises v2 or bypasses discovery can still fail at execution:
`TypeError` and legacy `fixable` `AttributeError` failures are contained per tool in
sequential and parallel runs, with error details preserved and a failed result.

## Failure Isolation

Discovery is fully fault-tolerant. A plugin that fails to import, is malformed (missing
the required methods), declares an incompatible API version, collides with a built-in
tool name, or raises on construction is **logged as a warning and skipped**. One broken
plugin never crashes Lintro and never blocks discovery of the other plugins. Built-in
tools always win a name collision, so an external plugin can never silently shadow a
curated core tool.

## Seeing Where a Tool Came From

Run `lintro list-tools` to see every registered tool with an **Origin** column:
`builtin` for core tools, or the distribution/package name for a third-party plugin. The
same field is present in `lintro list-tools --json` as `"origin"`.

## Plugin Implementation

Create a plugin class that inherits from `BaseToolPlugin`:

> **Do not use `@register_tool` in a third-party plugin.** That decorator is for
> built-in tools, which are imported eagerly. External plugins are registered by the
> entry-point loader — decorating would attempt a second (duplicate) registration.

```python
from dataclasses import dataclass

from lintro.enums.capability import Cap
from lintro.enums.tool_type import ToolType
from lintro.models.core.claim import Claim
from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import BaseToolPlugin
from lintro.plugins.protocol import ToolDefinition


@dataclass
class MyToolPlugin(BaseToolPlugin):
    """My custom linting tool plugin."""

    # Declare the plugin API version this plugin was built against.
    LINTRO_PLUGIN_API_VERSION = 2

    @property
    def definition(self) -> ToolDefinition:
        """Return the tool definition."""
        return ToolDefinition(
            name="my-tool",
            description="My custom linting tool",
            can_fix=False,  # Set to True if tool can auto-fix issues
            tool_type=ToolType.LINTER,  # LINTER, FORMATTER, or SECURITY
            file_patterns=["*.py"],  # Glob patterns for files to check
            claims=[  # What the tool touches and what it does to it
                Claim(patterns=["*.py"], capabilities={Cap.CHECK}),
            ],
            reads_tree=True,  # Must run after mutating tools settle
            partitionable=False,  # True if the file set can be sharded
            native_configs=["pyproject.toml", ".mytool.yaml"],  # Config files
            version_command=["my-tool", "--version"],  # Command to get version
            min_version="1.0.0",  # Minimum supported version
            default_options={
                "timeout": 30,
                # Add tool-specific options here
            },
            default_timeout=30,
        )

    def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Check files with the tool.

        Args:
            paths: List of file or directory paths to check.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with check results.
        """
        # Use prepare() for common setup (version check, file discovery). It
        # returns the finished ToolResult when execution must stop early.
        ctx = self.prepare(paths, options)
        if isinstance(ctx, ToolResult):
            return ctx

        # Build and run the tool command
        cmd = ["my-tool", "check"] + ctx.rel_files
        success, output = self._run_subprocess(cmd, timeout=ctx.timeout, cwd=ctx.cwd)

        # Parse output into issues (create a parser in lintro/parsers/)
        issues = parse_my_tool_output(output)

        return ToolResult(
            name=self.definition.name,
            # Parsed file findings prove inspection. For clean runs, use the
            # tool's structured coverage report; an exit code is not proof.
            inspected_files=True if issues else None,
            # success=True means the check passed (tool ran AND no issues found)
            # If you want success to only reflect tool execution, use just `success`
            success=success and len(issues) == 0,
            output=output if not success else None,
            issues_count=len(issues),
            issues=issues,
        )

    def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
        """Fix issues in files (optional - only if can_fix=True).

        Args:
            paths: List of file or directory paths to fix.
            options: Runtime options that override defaults.

        Returns:
            ToolResult with fix results.
        """
        # Similar to check() but runs fix command
        raise NotImplementedError("This tool does not support auto-fixing.")
```

## Key Components

### ToolDefinition

The `ToolDefinition` dataclass defines your tool's metadata:

| Field                   | Type           | Description                                          |
| ----------------------- | -------------- | ---------------------------------------------------- |
| `name`                  | `str`          | Unique tool identifier                               |
| `description`           | `str`          | Brief description                                    |
| `can_fix`               | `bool`         | Whether tool supports auto-fixing                    |
| `supports_stdin`        | `bool \| None` | Keyword-only; stdin support, or unknown (`None`)     |
| `in_process`            | `bool \| None` | Keyword-only; execution mode, unspecified by default |
| `tool_type`             | `ToolType`     | LINTER, FORMATTER, or SECURITY                       |
| `file_patterns`         | `list[str]`    | Glob patterns for target files                       |
| `claims`                | `list[Claim]`  | Patterns plus the capabilities applied to them       |
| `reads_tree`            | `bool`         | Reads the working tree, so runs after mutation       |
| `partitionable`         | `bool`         | File set may be sharded without changing the verdict |
| `incremental_cacheable` | `bool`         | Keyword-only; False: verdict not from the files only |
| `native_configs`        | `list[str]`    | Config file names                                    |
| `version_command`       | `list[str]`    | Command to check version                             |
| `min_version`           | `str`          | Minimum supported version                            |
| `default_options`       | `dict`         | Default tool options                                 |
| `default_timeout`       | `int`          | Default timeout in seconds                           |

### Execution mode and cached availability (API v2)

**Breaking runtime change (#1244):** older versions allowed plugins without version
requirements to execute without proving availability. Cached capability probing now
requires execution evidence. This migration applies to existing API-v2 plugins even
though the API version and positional constructor order remain unchanged.

Declare `in_process=True` when `check()` / `fix()` execute entirely in Python and
require no external executable. Lintro then permits execution without a binary or
version probe. Declare `in_process=False` for an external tool, including one with no
version gate. Lintro resolves its executable even when `version_command` and
`min_version` are omitted; a missing binary produces an unavailable result rather than
executing the tool.

`in_process=None` (the default) means the plugin has not declared its execution mode.
Existing API-v2 plugins with version metadata or a resolvable executable retain their
probe behavior. An older plugin with **no version metadata and no resolvable binary** is
ambiguous: it might run in Python, or depend on a missing external tool. Lintro fails
that invocation with an actionable execution-mode diagnostic, regardless of
`strict_missing_tools`. It cannot safely infer availability from missing metadata.
Migrate an in-process plugin by adding `in_process=True` to its `ToolDefinition`;
migrate an unversioned external plugin by adding `in_process=False` and ensuring its
command can be resolved. The latter remains unavailable until installed. The plugin API
remains **2**: these new fields are keyword-only and preserve the existing positional
constructor. Ambiguous legacy definitions require the explicit migration above and never
silently become successful skipped runs.

For example, update an existing definition without changing its positional arguments:

```python
# Python implementation with no external executable:
ToolDefinition("custom", "Custom tool", in_process=True)

# External implementation: install the executable before running chk/fmt:
ToolDefinition("custom", "Custom tool", in_process=False)
```

`list-tools` reports each ambiguous plugin as `status: unavailable`, with `probe_error`
and `remediation_hint` in JSON and a diagnostic below the table. Healthy tools remain
listed. These diagnostics do not permit execution: `chk`/`fmt` still fail until the
plugin is migrated. Unexpected internal probe errors still fail the command.

External plugins with a version probe that fails (for example, a nonzero exit) are now
unavailable even without a minimum version requirement. Fix the probe or installation;
the absence of a minimum version no longer bypasses that failure.

`supports_stdin=None` means unknown; set it to `True` or `False` only when known.

### Cached availability migration for JSON consumers

**Breaking JSON change (#1244):** a missing tool previously reported `skipped: true` and
placed its explanation in `skip_reason`. Its result now includes:

```json
{
  "status": "unavailable",
  "unavailable": true,
  "unavailable_reason": "Executable not found in PATH",
  "skipped": false,
  "skip_reason": null,
  "success": true
}
```

Update consumers that filter only on `skipped` to handle `status == "unavailable"` or
`unavailable == true` as a separate outcome. Read `unavailable_reason` for that
diagnostic; deliberate skips continue to use `skipped` and `skip_reason`.
`success: true` here means the default non-strict policy permits the run to exit 0. It
does **not** mean the tool inspected files or passed a check, and unavailable tools must
not count toward inspection coverage. In format results, `fixed`, `net_resolved` and
`remaining` are `null`, not measured zeros.

When the version probe knows why it failed, an unavailable result also carries a stable
`probe_failure` code (#2337):

| `probe_failure`  | Meaning                                                          |
| ---------------- | ---------------------------------------------------------------- |
| `binary_missing` | The executable was not found (see below)                         |
| `probe_timeout`  | The executable ran, but `--version` timed out twice (with retry) |

A `probe_timeout` result adds `probe_seconds`, the wall-clock seconds both attempts
took, and its `unavailable_reason` names both budgets:

```json
{
  "status": "unavailable",
  "unavailable": true,
  "unavailable_reason": "version probe timed out twice (30 s, 60 s)",
  "probe_failure": "probe_timeout",
  "probe_seconds": 90.0,
  "skipped": false,
  "skip_reason": null
}
```

`binary_missing` is reported only when launching the version probe fails with "file not
found", or, for a tool that declares no version probe, when its executable is not on
PATH. A command that launches and then fails, such as `python -m tool` exiting non-zero
because the module is absent, is not classified. Other probe failures, such as a
non-zero exit or unparseable output, omit both keys. A slow probe is not a missing tool:
CI can treat `probe_timeout` as infrastructure noise while still failing on
`binary_missing`. Lintro's own dogfood skip gate (`scripts/ci/check-dogfood-skips.py`)
absorbs a `probe_timeout` only when the same tool reported a verdict in another attempt
of the same CI run: `status` `ok` or `failed` with neither `execution_failed` nor
`timed_out` set. Without one the gate still fails. In the nightly dogfood workflow such
a failure reruns the gate and is classified as infrastructure, while the pull-request
gate in `docker-ci.yml` fails on it like any unavailable tool.

Set `execution.strict_missing_tools: true` to require installed, runnable tools:
unavailability then sets `success: false` and makes the run exit 1, while retaining
`status: unavailable` and `skipped: false`. Ambiguous plugin definitions fail with
`status: failed` and exit 1 regardless of this policy.

### Claims and capabilities

`claims` declares _what a tool touches_ and _what it does to it_. It is the **only**
input to execution ordering: the scalar `priority` integer it replaced, and the unused
`conflicts_with` list, were deleted in #1742. A `Claim` pairs glob patterns with a set
of `Cap` values:

| Capability   | Meaning                                                    |
| ------------ | ---------------------------------------------------------- |
| `Cap.FIX`    | Rewrites a file to remove diagnostics (`ruff check --fix`) |
| `Cap.FORMAT` | Rewrites a file to a canonical layout (`black`)            |
| `Cap.CHECK`  | Reports diagnostics only; never mutates                    |

There is deliberately no `LINT` or `ANALYZE`: both would be synonyms for `CHECK`
distinguished only by analysis depth, which is not a scheduling input. Depth is carried
by the two orthogonal scope booleans instead:

- `reads_tree` — must the tool run after mutation settles? False only for a tool that
  reads something other than the working tree (commitlint reads git commit messages),
  which is therefore unordered and may run first.
- `partitionable` — can its file set be sharded or narrowed without changing its
  verdict? False for project-scoped analysis such as mypy, pylint's cross-module checks,
  import-linter contracts and dependency audits.

Ordering per pattern is `FIX` → `FORMAT` → `CHECK`, and at most one tool may hold
`FORMAT` for a given pattern. This derivation **is** execution order (issue #1742):
there is no `tool_order` strategy and no `DEFAULT_TOOL_PRIORITIES` table to fall back
on, and parallel batching reads the same graph. Run `lintro check --explain-order` to
see the order a run would use with the claim behind each constraint, or `lintro doctor`
for the summary. See
[Tool Ordering Configuration](configuration.md#tool-ordering-configuration) in the
configuration guide.

### ToolResult

The `ToolResult` dataclass represents execution results:

| Field                | Type                   | Description                                   |
| -------------------- | ---------------------- | --------------------------------------------- |
| `name`               | `str`                  | Tool name                                     |
| `success`            | `bool`                 | Whether execution succeeded                   |
| `output`             | `str \| None`          | Raw output (errors/warnings)                  |
| `issues_count`       | `int`                  | Number of issues found                        |
| `issues`             | `Sequence[BaseIssue]`  | Parsed issues; defaults to `()`               |
| `initial_issues`     | `Sequence[BaseIssue]`  | Pre-fix issues; defaults to `()`              |
| `metadata`           | `dict[str, Any]`       | Tool metadata; defaults to a new `{}`         |
| `unavailable_reason` | `str \| None`          | Keyword-only reason execution could not start |
| `probe_failure`      | `ProbeFailure \| None` | Keyword-only probe cause, unavailable only    |
| `probe_seconds`      | `float \| None`        | Keyword-only timed-out probe duration         |
| `unavailable`        | `bool` (read-only)     | Derived from the frozen `Unavailable` outcome |

Omit empty collection arguments or pass an empty sequence or dictionary. Passing `None`
for `issues`, `initial_issues` or `metadata` raises a `TypeError` naming the field when
`ToolResult` is constructed. For example, use `issues=issues` rather than
`issues=issues if issues else None`. Fix counts such as `initial_issues_count`,
`fixed_issues_count` and `remaining_issues_count` still accept `None` to mean unknown;
an empty collection does not establish a measured zero.

Unavailable results carry no inspection evidence or findings, and their fix counts
remain unknown. Core probing applies `execution.strict_missing_tools`: non-strict
unavailability permits exit 0, while strict unavailability fails the run. Plugins can
construct `ToolOutcome(Unavailable(reason, strict=...))` with
`ToolResult.from_outcome()`. The legacy `unavailable_reason=` constructor derives
strictness from `success` (default `False` means strict); set policy deliberately.
Serialized results use `status: unavailable`, `unavailable: true` and
`unavailable_reason`, with `skipped: false` and `skip_reason: null`. JSON consumers must
handle that outcome separately from deliberate skips, even when `success` is true.

#### Immutable ToolResult migration (API v2)

`check()` and `fix()` must return a `ToolResult` instance, as specified by
`LintroPlugin`; arbitrary objects with similarly named attributes are unsupported.
`ToolResult` is now frozen. **Plugins that assign or delete result fields after
construction must migrate**: those operations raise `dataclasses.FrozenInstanceError`.
This includes assignments to counts, output, duration and metadata itself.

API-v2 constructor arguments and readable fields remain available, so the plugin API
version stays at **2**. Existing `ToolResult(skipped=True, skip_reason="not installed")`
and `ToolResult(timed_out=True, success=False, output="partial output")` constructors
still work. For skipped, no-files and timed-out results, `inspected_files=None` defaults
to `False`; skipped results retain the historical normalization to `success=True`,
including when the default `False` is supplied explicitly. Construction now rejects
explicit `inspected_files=True` on inactive results, conflicting execution flags and
invalid accounting with `ValueError`, rather than waiting until `.outcome` is read. For
example, a no-files result requires `success=True`, and a skipped result cannot carry
nonzero counts. A timeout requires `success=False` and may retain partial findings and
output.

Construct complete results with `ToolResult.from_outcome()`. Use `with_outcome()` to
replace execution or fix accounting, and `dataclasses.replace()` to update envelope
fields. Retain or return the replacement; callers holding the original result keep its
original state. Constructor normalization and validation also run on every replacement,
so update related counts and flags together:

```python
from dataclasses import replace

from lintro.models.core.tool_outcome import Checked, FixMeasured, ToolOutcome
from lintro.models.core.tool_result import ToolResult

result = ToolResult.from_outcome(
    ToolOutcome(Checked(False, inspected_files=True), issues_count=2),
    name="my-tool",
    issues=issues,
)
# Replace result.success = True and individual count assignments with one update.
result = result.with_outcome(
    ToolOutcome(Checked(True, inspected_files=True), FixMeasured(2, 2, 0)),
)
result = replace(result, issues=(), output="Fixed 2 issues")
```

Freezing is shallow: issue sequences, issue objects and the metadata dictionary are
shared with replacements unless you supply new payloads. Incremental metadata updates
such as `result.metadata["fixed_count"] = 2` remain supported and are visible through
both envelopes. For independent metadata, pass `metadata=dict(result.metadata)` to
`replace()`; nested values still share their original objects.

### BaseToolPlugin Helpers

The `BaseToolPlugin` base class provides useful methods:

- `prepare(paths, options)` - Common setup (version check, file discovery); returns an
  `ExecutionContext`, or a `ToolResult` to return as-is when execution stops early
- `_run_subprocess(cmd, timeout, cwd)` - Run tool command safely
- `_get_executable_command(tool_name)` - Get command with proper path
- `_discover_files(paths, patterns)` - Find files matching patterns

### Per-file check runs

Tools that lint one file at a time should not write their own loop either. Call
`lintro.tools.core.check_runner.run_per_file_check()` from `check()` with the command
builder and the parser; it runs the command per file, turns a timeout or an OS error
into a per-file failure, and aggregates every issue into a single `ToolResult`.

```python
from lintro.tools.core.check_runner import PerFileCheckPolicy, run_per_file_check


def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
    ctx = self.prepare(paths, options)
    if isinstance(ctx, ToolResult):
        return ctx
    return run_per_file_check(
        ctx,
        plugin=self,
        command=lambda f: [*self._build_command(), str(f)],
        parse=lambda output: parse_mytool_output(output=output),
    )
```

`PerFileCheckPolicy` is optional and carries the only two classification choices the
runner cannot infer: `issues_imply_failure` marks a file unsuccessful when the parser
found issues even though the command exited zero, and `failure_message` records an
execution error when the command exits non-zero _without_ producing a parseable issue
(leave it `None` when the tool's exit status is a reliable verdict on its own). `label`
renames the progress bar.

### Batched check runs

A tool that accepts many paths per invocation, names the file on every finding, and
gives each file the same verdict whichever files share its run should use
`lintro.tools.core.check_runner.run_batched_check()` instead. It takes the command
prefix rather than a per-file builder, appends the files in batches that fit the OS argv
limit and a per-invocation file cap (`max_files`, default 256, so one run stays inside
the plugin's timeout), and classifies each batch with the same `PerFileCheckPolicy`. A
batch that crashes, exits with an unexpected status, returns a report the parser
rejects, cannot be launched or times out is re-run one file at a time, so a batch
failure costs time but never hides another file's findings. A batch of one file runs
exactly once: its timeout or crash stands, as it would in the per-file runner. A path
containing a line separator (any character `str.splitlines()` splits on) always runs
alone, so a line-oriented report cannot attribute its findings to another file. Its own
header still splits into fragments, and a fragment can look like another file's path, so
any finding from that run is dropped and the file is reported as an execution error and
not recorded as checked. In the worst case, a batch of `N` files that times out and
whose files then each time out alone costs `(N + 1) * timeout`, one deadline more than
the per-file runner. pydoclint uses it:

```python
return run_batched_check(
    ctx,
    plugin=self,
    command_prefix=self._build_command(),
    parse=lambda output: parse_pydoclint_output(output=output),
    policy=PYDOCLINT_CHECK_POLICY,
    crashed=pydoclint_crashed,
)
```

The batch verdict comes from the exit status and the parsed findings, so a run that
printed some findings and then died with a findings exit status would look complete.
Adopt the runner only for a tool that cannot emit such a partial report, or pass
`crashed`, a predicate over the output that recognises one (pydoclint's looks for a
Python traceback). Also check that the tool reads its configuration the same way for a
batch as for one file. pydoclint, for example, reads `pyproject.toml` from the working
directory, not from the paths it is given.

### Per-file fix runs

Tools that fix one file at a time should not write their own loop. Call
`lintro.tools.core.fix_runner.run_per_file_fix()` from `fix()` with the two command
builders, the parser and a `PerFileFixPolicy`; it runs check -> fix -> optional
verification per file and aggregates the initial/fixed/remaining counts into a single
`ToolResult`.

```python
from lintro.tools.core.fix_runner import (
    PerFileFixPolicy,
    VerifyMode,
    run_per_file_fix,
)


def fix(self, paths: list[str], options: dict[str, object]) -> ToolResult:
    ctx = self.prepare(paths, options, no_files_message="No files to format.")
    if isinstance(ctx, ToolResult):
        return ctx
    return run_per_file_fix(
        ctx,
        plugin=self,
        check_command=self._diff_command,
        fix_command=self._write_command,
        parse=lambda output: parse_mytool_output(output=output),
        policy=PerFileFixPolicy(
            check_failure_message="mytool check failed before fix",
            verify=VerifyMode.AFTER_SUCCESS,
            verify_failure_message="mytool recheck failed",
        ),
    )
```

`VerifyMode` picks how surviving issues are counted. `NEVER` trusts the fix command's
exit status and is what every built-in uses: declare `CHECK` in the tool's claim and the
run-level verify pass measures the residual once, after every mutating tool has run,
discarding the tool's own post-fix opinion (#2607). `AFTER_SUCCESS` re-checks each file
after a clean fix and is for an external plugin that declares no `CHECK` claim, since
nothing else will measure its residual. There is no mode that re-checks after a non-zero
fix exit.

The runner classifies each fix command's exit through the policy. Exit 0 is a clean fix.
`fix_findings_exit_codes` lists the non-zero statuses with which the fix command says it
ran but unfixable findings remain; such a file reports every initial issue as remaining,
a measured result. `sqlfluff fix` exit 1 is the built-in case. The default is empty,
because most fix commands (shfmt, dotenv-linter) exit non-zero only when they fail. Any
other non-zero status and a negative status (the process was killed by a signal) is an
execution error. A declared findings status is an execution error only when the fix
command's stderr carries an error diagnostic at the start of a line: a Python
`Traceback (most recent call last):` header or an exception line such as
`PermissionError: ...`. `sqlfluff fix` needs this because it exits 1 both for unfixable
violations and when it cannot write. Exit 0 is never an execution error, and stdout is
never searched, since tools print the paths they fixed there and a file may be called
`PermissionError.sql`. Before stderr is searched, the runner masks the target file path
wherever stderr echoes it mid-line, because `sqlfluff fix` prints `== [<path>] ==` on
stderr for a parse error and a file named `query\nPermissionError: x.sql` would
otherwise start a line with an exception-shaped fragment (#3414). Only target paths are
masked, never option values or other arguments, and a masked span never starts at the
start of a line, so a line that begins outside an echoed path is never hidden. A path
that is blank or ends in a line break is not masked. Stderr is decoded with universal
newlines, so a CR or CRLF in the path is matched as LF. A traceback prints the path with
its line breaks escaped, so a real write failure on such a file is still an execution
error.

A file whose initial check, fix command or verification records an execution error
measured nothing, so the runner keeps the findings it has but reports the run's fix
counts as unknown (`FixUnmeasured`) and sets `execution_failed`. The convergence retry
stops on such a result, so a clean later pass cannot replace the failure (#3401). An
initial-check error also leaves the pre-fix total unknown. A timeout in any stage leaves
the counts unknown too but stays a timeout: it sets `timed_out`, not `execution_failed`.
Pass `errors=[]` to `run_per_file_fix()` to receive one `FixStageError` (file,
`FixStage`, message) per errored file, for a tool that names its own reason.

Both runners classify a single check-style invocation through the same
`check_runner.check_one_file()` step, so a timeout, an execution error and a parser
failure are reported identically whether the tool is checking or fixing. A non-zero exit
that is not a findings status with parsed findings is always an execution error. The
message is the configured one when there is one, otherwise `Check failed (exit code N)`.
`failure_message` is optional on the check side; `check_failure_message` is mandatory on
the fix side.

### Batch check and fix runs

Tools that hand their whole file list to one invocation use
`lintro.tools.core.batch_runner` instead. `run_batch_check()` runs the command once,
parses it and classifies the outcome; `run_batch_fix()` runs check -> fix -> re-check
and scores the difference.

```python
from lintro.tools.core.batch_runner import (
    BatchCheckPolicy,
    BatchCommands,
    BatchFixPolicy,
    BatchSuccess,
    run_batch_check,
    run_batch_fix,
)


def check(self, paths: list[str], options: dict[str, object]) -> ToolResult:
    ctx = self.prepare(paths, options)
    if isinstance(ctx, ToolResult):
        return ctx
    return run_batch_check(
        ctx,
        plugin=self,
        cmd=[*self._build_command(), *ctx.rel_files],
        parse=lambda output: parse_mytool_output(output=output),
        policy=BatchCheckPolicy(
            success=BatchSuccess.ISSUES_ONLY,
            report_cwd=True,
        ),
        cwd=ctx.cwd,
    )
```

`BatchCheckPolicy` carries the two classification choices. `BatchSuccess` says what the
verdict is derived from: `ISSUES_ONLY` for a tool that exits non-zero purely to report
findings, `EXIT_STATUS` for one whose exit code is the whole verdict, and
`EXIT_AND_ISSUES` (the default) when both must be clean. `BatchOutput` says when the raw
output is surfaced — `NEVER`, `ON_FAILURE` (the default),
`ON_EXIT_FAILURE_WITHOUT_ISSUES` for tools where unparseable output is the only sign of
a compilation or config error, and `ON_ISSUES_OR_EXIT_FAILURE`. Both policies also carry
`tool_name` (the name timeout messages use when it differs from the registered one) and
`report_cwd` (whether the working directory is recorded on the `ToolResult`, which tools
emitting issue paths relative to it need).

`run_batch_fix()` takes both fully built command lines as a
`BatchCommands(check=..., fix=...)` bundle — the check command runs twice, once before
the fix and once to score it — plus a `BatchFixPolicy` holding the wording of the
summary (`fixed_label`, `all_fixed_message`, `verbose_output_label`). The reporting
switch `report_initial_issues` prefixes `ToolResult.issues` with the pre-fix set for
tools that render a two-table view. The constructor still accepts
`always_report_initial_issues` as a deprecated no-op for existing plugins; new plugins
should omit it. `ToolResult.initial_issues` is always a sequence, including when nothing
was detected.

Both entry points take `on_timeout` and `on_error` hooks. Leave `on_timeout` out to get
the standard `batch_timeout_result()` / `batch_fix_timeout_result()` shape, and pass it
only when the tool has its own timeout message. Leave `on_error` out to let a launch
failure propagate. In `run_batch_fix()` `on_timeout` receives the issues the pre-fix
check detected. `on_error` is called with the exception alone, so a one-argument hook
keeps working; a hook that accepts a `detected` keyword also receives the detected
issues, or `None` when the error happened in the pre-fix check. A failed fix stage must
report unknown fix counts and `execution_failed=True`, never a guessed `fixed=0`, as the
runner's own failure result does. A failed pre-fix check leaves the pre-fix count
unknown as well. Those two result builders are exported on their own, so a tool whose
middle section is bespoke — a missing-config skip, a per-module loop, a dependency-error
hint — can still share the timeout and result-construction shapes without adopting the
whole runner.

### Ecosystem preconditions

Two families of tools cannot run from the directory lintro discovered their files in.
`lintro.tools.core` carries the shared preconditions so each definition states the
requirement rather than reimplementing it.

**Cargo workspaces.** `cargo clippy`, `cargo fmt` and `cargo deny` must be launched from
a directory that owns a `Cargo.toml`, but lintro hands the plugin whatever its file
patterns matched — `*.rs` for clippy and rustfmt, `Cargo.toml` and `deny.toml` for
cargo-deny. `find_cargo_root()` walks every path upward to the nearest manifest and
reconciles the results: one package wins outright, several fall back to their common
ancestor and only if that ancestor owns a `Cargo.toml` of its own.

```python
from lintro.tools.core.cargo import find_cargo_root

cargo_root = find_cargo_root(ctx.files, tool_label="rustfmt")
if cargo_root is None:
    return ToolResult(name=self.definition.name, success=True, output="...", issues_count=0)
```

`tool_label` is optional and affects logging only: pass it to explain an unresolvable
multi-package layout to the user, leave it out to fail silently and let the caller emit
its own skip message.

**Node dependencies.** `astro-check` and `svelte-check` ship inside the project they
lint, so neither exists until `node_modules` is populated. `ensure_node_modules()` makes
the three-way decision — skip on a read-only directory, install when the user passed
`--auto-install`, otherwise skip with the instruction to pass it — and returns the skip
`ToolResult` for the caller to return, or `None` when the tool may proceed.

```python
from lintro.tools.core.node_modules import ensure_node_modules

skip_result = ensure_node_modules(
    plugin=self,
    cwd=cwd_path,
    auto_install=bool(merged_options.get("auto_install", False)),
    tool_label="astro-check",
)
if skip_result is not None:
    return skip_result
```

`tool_label` is the human-facing tool name; it names the tool in the log lines and in
the `Skipping <tool>: ...` messages, so it is the spelling users see rather than the
registered snake_case name. The one outcome it does not reach is the plain
missing-`node_modules` skip: that path logs nothing and returns the unprefixed
`node_modules not found. Use --auto-install to install dependencies.`

### Execution Isolation (important for correctness)

Registered plugin instances are process-wide singletons with mutable option state.
Lintro's parallel executor never mutates that singleton directly — it takes a private
per-invocation copy via `copy_for_execution()` so concurrent runs cannot clobber each
other's options. Subclassing `BaseToolPlugin` gives you this for free.

If your plugin adds its **own** mutable option state (for example a config dataclass
that `set_options()` mutates), you must isolate it too by overriding
`_isolate_execution_state()` (deep-copy it onto the execution copy) and
`_reset_execution_state()` (restore defaults). Otherwise concurrent invocations will
race on that shared state. Read-mostly caches may stay shared.

## Creating a Parser

Create a parser module to convert tool output into structured issues:

```python
# lintro/parsers/my_tool/my_tool_parser.py
import re

from lintro.parsers.base_issue import BaseIssue


class MyToolIssue(BaseIssue):
    """Issue class for my-tool output."""

    pass  # Inherits all fields from BaseIssue


def parse_my_tool_output(output: str) -> list[MyToolIssue]:
    """Parse my-tool output into issues.

    Assumes output format: filename:line:column: level: message [CODE]

    Args:
        output: Raw tool output.

    Returns:
        List of parsed issues.
    """
    issues: list[MyToolIssue] = []

    if not output.strip():
        return issues

    # Pattern for: file:line:col: level: message [CODE]
    pattern = re.compile(
        r"^(.+?):(\d+):(\d+):\s*(error|warning|info):\s*(.+?)\s*\[(\w+)\]$"
    )

    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue

        match = pattern.match(line)
        if match:
            file, line_num, col, level, message, code = match.groups()
            issues.append(
                MyToolIssue(
                    file=file,
                    line=int(line_num),
                    column=int(col),
                    message=message,
                    code=code,
                    level=level,
                )
            )

    return issues
```

## Packaging Checklist

A minimal third-party plugin distribution contains:

- `my_package/plugin.py` — a `BaseToolPlugin` subclass (see above).
- `my_package/parser.py` — an output parser (see below).
- `pyproject.toml` — with a `[project.entry-points."lintro.tools"]` entry pointing at
  your plugin class, and `lintro` as a dependency.

## Testing Your Plugin

1. Install your plugin package (`pip install .` / `uv pip install .`).
2. Run `lintro list-tools` and confirm your tool appears with your package name in the
   **Origin** column.
3. Run `lintro check --tools my-tool path/to/files` to test.

## Example Plugins

See the built-in plugins under `lintro/tools/` for complete examples:

- `lintro/tools/ruff/definition.py` - Python linter with fix support
- `lintro/tools/bandit/definition.py` - Security scanner (no fix)
- `lintro/tools/prettier/definition.py` - JavaScript/TypeScript formatter
- `lintro/tools/hadolint/definition.py` - Dockerfile linter
