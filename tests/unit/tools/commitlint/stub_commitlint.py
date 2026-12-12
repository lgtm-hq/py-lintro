"""A stand-in ``commitlint`` executable for stdin-mode tests (#3620).

It behaves like the pinned commitlint as far as lintro can tell, as verified
against the real binary: ``--version`` prints ``@commitlint/cli@<pin>``; with
no config it prints the "Please add rules" report and exits 9; a config that
fails to load crashes Node with a stack trace and exits 1; otherwise it reads
the message from stdin and exits 0, or prints a violation report and exits 1.
A config containing ``BROKEN`` stands for a syntax error, ``MISSING_PRESET`` for
an ``extends`` entry that cannot be resolved. Every call appends its argv and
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

#: The version the stub reports: the minimum lintro accepts.
STUB_VERSION: str = get_min_version(ToolName.COMMITLINT)

_SCRIPT = r"""#!{python}
import json, sys
from pathlib import Path

LOG = Path({log!r})
args = sys.argv[1:]
if args == ["--version"]:
    print("@commitlint/cli@{version}")
    sys.exit(0)
data = sys.stdin.buffer.read()
with LOG.open("a", encoding="utf-8") as log:
    log.write(json.dumps({{"args": args, "stdin": data.hex()}}) + "\n")
config = Path.cwd() / "commitlint.config.mjs"
if not config.is_file():
    print("⧗   --- input ---")
    print(data.decode().splitlines()[0])
    print("✖   Please add rules to your `commitlint.config.js`")
    print("✖   found 1 problems, 0 warnings")
    sys.exit(9)
source = config.read_text()
if "BROKEN" in source:
    sys.stderr.write(
        "file:///x/commitlint.config.mjs:1\nexport default BROKEN\n"
        "               ^\n\n"
        "SyntaxError: Unexpected token '{{'\n    at compileSourceTextModule\n"
    )
    sys.exit(1)
if "MISSING_PRESET" in source:
    sys.stderr.write(
        "file:///x/node_modules/@commitlint/cli/lib/cli.js:147\n"
        "        throw err;\n        ^\n\n"
        'Error: Cannot find module "@commitlint/does-not-exist" from "/x"\n'
        "    at resolveId (file:///x/index.js:264:17)\n"
    )
    sys.exit(1)
subject = data.decode().splitlines()[0]
if subject.startswith(("feat", "fix")):
    sys.exit(0)
print("⧗   --- input ---")
print(subject)
print("✖   subject may not be empty [subject-empty]")
print("✖   type may not be empty [type-empty]")
print()
print("✖   found 2 problems, 0 warnings")
sys.exit(1)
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
            Each call's ``args`` and the ``stdin`` bytes it read.
        """
        log = self.bin_dir / "calls.jsonl"
        if not log.is_file():
            return []
        calls: list[dict[str, object]] = []
        for line in log.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            calls.append(
                {"args": record["args"], "stdin": bytes.fromhex(record["stdin"])},
            )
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
