"""A failed ``lintro test`` quotes why pytest did not succeed (#3994)."""

from __future__ import annotations

import os
import subprocess  # nosec B404 - runs this interpreter on a sample project
import sys
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.parsers.base_parser import strip_ansi_codes

_REPO_ROOT = Path(__file__).parents[4]
#: Fills stderr after pytest is done, as warnings at interpreter exit do.
_NOISY = """import sys


def pytest_unconfigure():
    for number in range(40):
        print("shutdown warning", number, file=sys.__stderr__)
"""


def _lintro_test(
    project: Path,
    source: str,
) -> subprocess.CompletedProcess[str]:
    """Run ``lintro test`` on one test file with a noisy ``conftest.py``.

    Args:
        project: Directory for the sample project.
        source: Content of the test file.

    Returns:
        The finished process.
    """
    tests = project / "tests"
    tests.mkdir()
    (tests / "conftest.py").write_text(_NOISY)
    (tests / "test_sample.py").write_text(source)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV", "PYTEST"))}
    env["PYTHONPATH"] = str(_REPO_ROOT)
    env["PYTEST_ADDOPTS"] = "-s"  # So that a test can write to the real stderr.
    command = [sys.executable, "-m", "lintro", "test", "tests"]
    return subprocess.run(  # nosec B603 - fixed argv list; no shell
        [*command, "--tool-options", "pytest:workers=0"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("def test_a():\n    assert 1 == 2\n", "1 failed in "),
        (
            "import os\nimport sys\n\n\n"
            "def test_a():\n"
            "    print('fatal: broke off', file=sys.__stderr__, flush=True)\n"
            "    os._exit(1)\n",
            "fatal: broke off",
        ),
    ],
    ids=["finished", "broke-off"],
)
def test_the_quoted_end_holds_the_reason(
    tmp_path: Path,
    source: str,
    reason: str,
) -> None:
    """Long stderr does not hide pytest's closing line, nor the other way round.

    Args:
        tmp_path: Directory for the sample project.
        source: Content of the test file.
        reason: Text that must be quoted.
    """
    run = _lintro_test(tmp_path, source)
    lines = strip_ansi_codes(run.stdout).splitlines()
    quoted = [line for line in lines if line.startswith("> ")]

    assert_that(run.returncode).is_equal_to(1)
    assert_that("\n".join(quoted)).contains(reason)
