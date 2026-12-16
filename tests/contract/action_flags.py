"""Check action arguments against the published wheel, independent of the checkout."""

import json

from assertpy import assert_that

from actions._lib.runtime import MANIFEST, validate
from lintro.plugins.subprocess_executor import run_subprocess


def assert_action_flags(*, command: list[str], flags: list[str]) -> None:
    """Check exact option names in the pinned CLI's help.

    Args:
        command: Lintro subcommand path, such as ["check"].
        flags: Option spellings used by the action.
    """
    version = validate(json.loads(MANIFEST.read_text(encoding="utf-8")))["lintro"]
    result = run_subprocess(
        cmd=[
            "uv",
            "tool",
            "run",
            "--from",
            f"lintro=={version}",
            "lintro",
            *command,
            "--help",
        ],
        timeout=90,
    )
    assert_that(result.returncode).described_as(result.stderr).is_zero()
    options = {
        token.rstrip(",")
        for line in result.stdout.splitlines()
        if line.lstrip().startswith("-")
        for token in line.strip().split("  ", 1)[0].split()
        if token.startswith("-")
    }
    assert_that(options).described_as(f"lintro {version} {command}").contains(*flags)
