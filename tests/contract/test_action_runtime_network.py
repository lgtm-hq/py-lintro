"""Live contract for the wheel selected by the public action runtime."""

import json
import os
from pathlib import Path

import pytest
from assertpy import assert_that

from actions._lib.runtime import MANIFEST, validate
from actions.check.check import Request, arguments
from actions.review.review import REQUIRED_FLAGS
from lintro.plugins.subprocess_executor import run_subprocess
from tests.contract.action_flags import assert_action_flags


@pytest.mark.network
@pytest.mark.skipif(
    os.environ.get("LINTRO_CONTRACT_NETWORK") != "1",
    reason="set LINTRO_CONTRACT_NETWORK=1 to query PyPI and run the pinned wheel",
)
def test_published_action_wheel() -> None:
    """Check that PyPI serves the pinned wheel and it exposes the action's flags.

    Covers ``check --tools`` and every flag the review action requires of
    ``lintro review`` (``REQUIRED_FLAGS``: ``--result-file`` and
    ``--expect-head-sha``), so a pin to a wheel without them fails here. The check
    action's flags are taken from the command it builds for ``chk`` and ``fmt``.
    """
    pins = validate(json.loads(MANIFEST.read_text(encoding="utf-8")))
    result = run_subprocess(
        cmd=[
            "bash",
            "scripts/ci/mirror/wait-for-pypi-wheel.sh",
            "lintro",
            pins["lintro"],
            "1",
        ],
        timeout=40,
    )
    assert_that(result.returncode).described_as(result.stdout).is_zero()
    assert_action_flags(command=["check"], flags=["--tools"])
    assert_that(REQUIRED_FLAGS).contains("--result-file", "--expect-head-sha")
    assert_action_flags(command=["review"], flags=list(REQUIRED_FLAGS))
    for mode in ("check", "format"):
        command, *rest = arguments(
            Request(
                mode=mode,
                directory=Path(),
                paths=(".",),
                tools="ruff",
                tool_options="ruff:timeout=60",
                config="",
                runtime="bare",
            ),
            "report.json",
        )
        flags = [arg.partition("=")[0] for arg in rest[: rest.index("--")]]
        assert_that(flags).contains("--exit-code-detail", "--strict-missing-tools")
        assert_action_flags(command=[command], flags=flags)
