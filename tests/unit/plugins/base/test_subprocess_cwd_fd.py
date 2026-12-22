"""Starting a tool inside a directory held by descriptor (#423, Trivy).

The child prints its working directory. It must be the held directory even
after that directory and its parent were renamed and a symlink to another
tree put in the parent's place.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.plugins.subprocess_executor import run_subprocess

pytestmark = pytest.mark.skipif(
    not hasattr(os, "fchdir"),
    reason="POSIX only",
)

#: Child that prints the device and inode of its working directory.
_PRINT_CWD = "import os; s = os.stat('.'); print(s.st_dev, s.st_ino)"


def test_child_starts_in_the_held_directory_after_a_swap(tmp_path: Path) -> None:
    """Names above and at the held directory change; the child does not move.

    Args:
        tmp_path: Temporary directory.
    """
    base = tmp_path.resolve()
    held = base / "parent" / "scan"
    held.mkdir(parents=True)
    (base / "other" / "scan").mkdir(parents=True)
    expected = os.stat(held)
    fd = os.open(held, os.O_RDONLY | os.O_DIRECTORY)
    try:
        (base / "parent").rename(base / "parent-old")
        (base / "parent").symlink_to(base / "other", target_is_directory=True)

        result = run_subprocess([sys.executable, "-c", _PRINT_CWD], 30, cwd=fd)
    finally:
        os.close(fd)

    assert_that(result.returncode).is_equal_to(0)
    assert_that(result.stdout.split()).is_equal_to(
        [str(expected.st_dev), str(expected.st_ino)],
    )


def test_child_does_not_inherit_the_held_descriptor(tmp_path: Path) -> None:
    """The descriptor only sets the working directory; it is not passed on.

    Args:
        tmp_path: Temporary directory.
    """
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        result = run_subprocess(
            [sys.executable, "-c", f"import os; os.fstat({fd})"],
            30,
            cwd=fd,
        )
    finally:
        os.close(fd)

    assert_that(result.returncode).is_not_equal_to(0)
    assert_that(result.stderr).contains("Bad file descriptor")


def test_plugin_refuses_both_a_name_and_a_descriptor(tmp_path: Path) -> None:
    """A plugin cannot give both a working directory name and a descriptor.

    Args:
        tmp_path: Temporary directory.
    """
    from lintro.tools.trivy.definition import TrivyPlugin

    with pytest.raises(ValueError, match="cwd and cwd_fd"):
        TrivyPlugin()._run_subprocess_result(["true"], 5, cwd=str(tmp_path), cwd_fd=0)
