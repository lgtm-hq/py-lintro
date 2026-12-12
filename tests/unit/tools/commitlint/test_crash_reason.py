"""The cause a crashed stdin-mode commitlint run reports (#3620).

The ``crash_output`` files are stderr captured from the real
``@commitlint/cli`` pin under Node.js 26 and under Bun 1.4 (the runtime in
lintro's image), for a config with a syntax error, an ``extends`` entry that
cannot be resolved, a rule that throws, and a config whose error text looks
like a violation line. In every case commitlint printed nothing on stdout and
exited 1.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.models.core.subprocess_result import SubprocessResult
from lintro.tools.commitlint.definition import CommitlintPlugin
from lintro.utils.execution.exit_codes import has_no_verdict
from lintro.utils.result_reason import incomplete_reason

_CAPTURES = Path(__file__).parent / "crash_output"
_PREFIX = (
    "commitlint config failed to load, or commitlint crashed before linting "
    "the message: "
)


@pytest.mark.parametrize(
    ("capture", "cause"),
    [
        ("node-broken", "SyntaxError: Unexpected token '{'"),
        ("bun-broken", "AggregateError: 3 errors building"),
        ("bun-unparsable", 'BuildMessage: Expected "}" but found "{"'),
        (
            "node-preset",
            'Error: Cannot find module "@commitlint/config-nope" from',
        ),
        (
            "bun-preset",
            'error: Cannot find module "@commitlint/config-nope" from',
        ),
        ("node-throw", "Error: rule exploded"),
        ("bun-throw", "error: rule exploded"),
        ("node-fake", "Error: bad config"),
        ("bun-fake", "error: bad config"),
    ],
)
def test_crash_reason_quotes_the_error_line(capture: str, cause: str) -> None:
    """The reason quotes the runtime's error line, not its source excerpt.

    Args:
        capture: Name of the captured stderr file.
        cause: How the quoted error line starts.
    """
    stderr = (_CAPTURES / f"{capture}.stderr.txt").read_text(encoding="utf-8")
    plugin = CommitlintPlugin()

    result = plugin._stdin_verdict(
        result=SubprocessResult(
            returncode=1,
            stdout="",
            stderr=stderr,
            output=stderr,
        ),
        report=None,
        cwd="/project",
    )

    assert_that(has_no_verdict(result)).is_true()
    assert_that(result.issues or []).is_empty()
    assert_that(incomplete_reason(result)).starts_with(_PREFIX + cause)
