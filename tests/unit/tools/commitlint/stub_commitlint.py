"""A stand-in ``commitlint`` executable for stdin-mode tests (#3620).

It behaves like the pinned commitlint as far as lintro can tell, as verified
against the real binary: ``--version`` prints ``@commitlint/cli@<pin>``; with
no config it prints the "Please add rules" report and exits 9; a config that
fails to load crashes Node with a stack trace and exits 1; otherwise it reads
the message from stdin and exits 0, or prints a violation report and exits 1;
warnings alone exit 0. With ``--format`` (stdin mode) the report is the line
lintro's formatter prints: its marker, the token from the environment and the
report as JSON. A config containing ``BROKEN`` stands for a syntax error,
``MISSING_PRESET`` for an ``extends`` entry that cannot be resolved,
``THROWING_RULE`` for a rule that throws, ``REPORT_LIKE_CRASH`` for a crash
whose error text looks like a violation line, ``WRONG_EXIT`` for a clean
report with exit status 1, and ``SLASH_RULES`` for plugin
rules named ``team/subject`` (error) and ``@scope/x.y_z`` (warning) that a
subject containing ``bad`` violates. A body not separated by a blank line
draws a ``body-leading-blank`` warning, as config-conventional does. Every call appends its argv and
the exact stdin bytes it read to ``calls.jsonl`` beside the executable.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from lintro._tool_versions import get_min_version
from lintro.enums.tool_name import ToolName
from lintro.tools.commitlint.stdin_report import REPORT_MARKER, REPORT_TOKEN_ENV

#: How :attr:`StubCommitlint.calls` shows the per-run formatter path.
FORMATTER: str = "<formatter>"
#: The arguments a stdin-mode run passes.
STDIN_ARGS: list[str] = ["--format", FORMATTER]

#: The version the stub reports: the minimum lintro accepts.
STUB_VERSION: str = get_min_version(ToolName.COMMITLINT)

_SCRIPT = r"""#!{python}
import json, os, sys
from pathlib import Path

LOG = Path({log!r})
MARKER = {marker!r}
TOKEN_ENV = {token_env!r}
args = sys.argv[1:]
if args == ["--version"]:
    print("@commitlint/cli@{version}")
    sys.exit(0)
data = sys.stdin.buffer.read()
with LOG.open("a", encoding="utf-8") as log:
    log.write(json.dumps({{"args": args, "stdin": data.hex()}}) + "\n")
text = data.decode()
subject = text.splitlines()[0]


def crash(error):
    sys.stderr.write(
        "file:///x/node_modules/@commitlint/cli/lib/cli.js:147\n"
        "        throw err;\n        ^\n\n" + error + "\n    at resolveId (file:///x/index.js:264:17)\n"
    )
    sys.exit(1)


def report(errors, warnings, status):
    if "--format" in args:
        body = {{
            "valid": not errors,
            "errorCount": len(errors),
            "warningCount": len(warnings),
            "results": [{{
                "valid": not errors,
                "errors": [{{"level": 2, "valid": False, "name": n, "message": m}} for n, m in errors],
                "warnings": [{{"level": 1, "valid": False, "name": n, "message": m}} for n, m in warnings],
                "input": text,
            }}],
        }}
        print(MARKER + os.environ.get(TOKEN_ENV, "") + " " + json.dumps(body))
    elif errors or warnings:
        print("⧗   --- input ---")
        print(subject)
        for n, m in errors:
            print("✖   " + m + " [" + n + "]")
        for n, m in warnings:
            print("⚠   " + m + " [" + n + "]")
    sys.exit(status)


config = Path.cwd() / "commitlint.config.mjs"
if not config.is_file():
    report([("empty-rules", "Please add rules to your `commitlint.config.js`")], [], 9)
source = config.read_text()
if "BROKEN" in source:
    sys.stderr.write(
        "file:///x/commitlint.config.mjs:1\nexport default BROKEN\n"
        "               ^\n\n"
        "SyntaxError: Unexpected token '{{'\n    at compileSourceTextModule\n"
    )
    sys.exit(1)
if "MISSING_PRESET" in source:
    crash('Error: Cannot find module "@commitlint/does-not-exist" from "/x"')
if "THROWING_RULE" in source:
    crash("Error: rule exploded")
if "REPORT_LIKE_CRASH" in source:
    # A crash whose text looks like a report, on both streams.
    print("✖   config invalid [type-empty]")
    crash("Error: bad config\n✖   config invalid [type-empty]")
if "WRONG_EXIT" in source:
    report([], [], 1)
errors = []
warnings = []
if not subject.startswith(("feat", "fix")):
    errors += [
        ("subject-empty", "subject may not be empty"),
        ("type-empty", "type may not be empty"),
    ]
if "SLASH_RULES" in source and "bad" in subject:
    errors.append(("team/subject", "bad subject"))
    warnings.append(("@scope/x.y_z", "scoped warning"))
lines = text.splitlines()
if len(lines) > 1 and lines[1].strip():
    warnings.append(("body-leading-blank", "body must have leading blank line"))
report(errors, warnings, 1 if errors else 0)
"""


@dataclass(frozen=True)
class StubCommitlint:
    """An installed stub and what it recorded.

    Attributes:
        bin_dir: Directory holding the ``commitlint`` executable.
    """

    bin_dir: Path

    @property
    def calls(self) -> list[dict[str, object]]:
        """Return every non-version call, oldest first.

        Returns:
            Each call's ``args`` and the ``stdin`` bytes it read. The
            per-run formatter path after ``--format`` reads ``<formatter>``.
        """
        log = self.bin_dir / "calls.jsonl"
        if not log.is_file():
            return []
        calls: list[dict[str, object]] = []
        for line in log.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            args = list(record["args"])
            for index, arg in enumerate(args[:-1]):
                if arg == "--format" and args[index + 1].endswith(".mjs"):
                    args[index + 1] = FORMATTER
            calls.append({"args": args, "stdin": bytes.fromhex(record["stdin"])})
        return calls


def install_stub_commitlint(bin_dir: Path) -> StubCommitlint:
    """Write the stub ``commitlint`` executable into ``bin_dir``.

    Args:
        bin_dir: Directory to create and write it in.

    Returns:
        The installed stub.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    executable = bin_dir / "commitlint"
    executable.write_text(
        _SCRIPT.format(
            python=sys.executable,
            log=str(bin_dir / "calls.jsonl"),
            version=STUB_VERSION,
            marker=REPORT_MARKER,
            token_env=REPORT_TOKEN_ENV,
        ),
        encoding="utf-8",
    )
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    return StubCommitlint(bin_dir=bin_dir)


def path_with(*directories: Path) -> str:
    """Build a ``PATH`` holding only the given directories.

    Args:
        *directories: Directories to search, in order.

    Returns:
        The ``PATH`` value.
    """
    return os.pathsep.join(str(directory) for directory in directories)
