# Rules for Wrapping a Tool

Lintro is a wrapper. It gives linters, formatters, scanners and test runners one way to
run and one way to report. It does not take over how a tool works, and it does not
change what a tool said.

These ten rules hold for every tool and every test runner, existing and new. When a rule
cannot be followed, say so in the tool's page under `docs/tool-analysis/`, with the
reason and the version of the tool it was checked with.

## Running the tool

### 1. Ask the tool that runs

Whether a plugin or an option exists is answered by the program Lintro starts, never by
Lintro's own environment. The two can differ.

When something optional is missing, carry on without it. When the user asked for it,
fail or warn, and name it. Never drop it silently.

> Lintro always asked pytest for parallel runs. Without the plugin for that, pytest
> rejected the option and no test ran (#3995).

### 2. Pass the project's settings on

The project's configuration belongs to the tool. Lintro passes it on and adds defaults
only where the project set nothing. When Lintro has to override a setting, it says so.

### 3. A check never changes files

Use the tool's public options for that. Where it has none, use its public interface to
turn the setting off, and test that the results are the same as those of a plain run.
Never rebuild the tool's own logic. If it cannot be done safely, explain why and stop.
Temporary files and the tool's normal caches are fine.

> markdownlint-cli2 obeys a project's `"fix": true` and has no option against it. Lintro
> calls the tool's own entry point with fixing off, and leaves out the project's output
> formatters and extra file patterns (#3974). This is an exception to rule 2 and the
> most fragile way to wrap a tool.

### 4. Stop the whole run

After a timeout, Ctrl-C or SIGTERM, nothing the tool started keeps running. The shared
runner does this. A tool that starts a process by itself has to do it too (#3980).

## Reporting the result

### 5. Keep the tool's words

An error is not a failure, and a skip is not an error. Every outcome keeps its meaning
and its own count. An outcome Lintro does not know is shown under the tool's own name
for it.

Lintro has states of its own: could not run, did not finish, not checked. They have
their own names and never borrow one of the tool's. A tool that timed out was not
"skipped".

> pytest reported two failures and one error. Lintro showed three failures (#3997).

### 6. The tool decides

The tool's exit status is the verdict, read the way the tool documents it. Many linters
use one status for findings and another for a crash, and some scanners return 0 with
findings. A rule of Lintro's own, such as failing on a certain severity, is separate and
visible.

### 7. Not checked is never PASS

When nothing was checked, never report PASS. When a tool reports incomplete coverage,
name what it missed. Show `PARTIAL` instead of PASS, preserving failures and exit status
(#3989). Skipped tests are results and do not by themselves make a run incomplete.

### 8. Read the tool's report

Prefer a structured report. If there is only text, read the part the tool itself wrote,
such as its closing line. Text that a test or a checked file printed is not a result.

### 9. Keep documents clean

With JSON, CSV, Markdown or SARIF on stdout, that document is all there is. Everything
else goes to stderr. A tool never prints by itself (#3994).

## Proving it

### 10. Test with the real tool

Compare Lintro's result with a plain run of the tool on the same files. Include:

- one case for each outcome the tool knows;
- a file the tool excludes, and a run in which every file is excluded;
- an environment where the optional parts are missing;
- a timeout;
- output that looks like a result but is not.

A tool that needs a network or an account uses a recorded answer instead.

## What the tests guard

`tests/unit/test_wrapping_rules.py` fails when code for a tool looks for packages in
Lintro's own environment (rule 1) or prints to stdout (rule 9). The other rules need a
person who looks.
