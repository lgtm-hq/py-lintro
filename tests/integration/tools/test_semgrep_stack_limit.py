"""Integration test: semgrep completes a real scan under an unlimited stack.

CPython 3.15 crashed semgrep 1.188.0 when the hard stack limit was unlimited
(semgrep/semgrep#11979); semgrep 1.189.0 fixed it. ``semgrep --version`` never
reaches that path, so this scans a known violation with a local rule instead.
``scripts/ci/smoke-test-semgrep-scan.sh`` runs the same scan against each
published image, as the non-root user, with the limit set by ``docker run``.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs the tool under test; every call is shell=False
from pathlib import Path

import pytest
from assertpy import assert_that

from tests.integration._tools import TOOLS_IMAGE_ENV, require_tool

pytestmark = require_tool("semgrep")

_RULE_ID = "lintro-stack-limit-eval"
_SOFT_STACK_KIB = 8192

#: Exit status the launcher uses when the host refuses the stack limits, so
#: that refusal is reported as a skip rather than read as a semgrep failure.
_LIMIT_REFUSED = 125

#: Applies the limits ``docker run --ulimit stack=8388608:-1`` would, then
#: execs semgrep with the arguments that follow. The hard limit goes first:
#: a soft limit may not exceed it.
_LAUNCHER = (
    f"ulimit -H -s unlimited && ulimit -S -s {_SOFT_STACK_KIB} || exit "
    f'{_LIMIT_REFUSED}; exec semgrep "$@"'
)


def _scan_under_unlimited_hard_stack(
    *,
    tmp_path: Path,
) -> subprocess.CompletedProcess[str]:
    """Scan one known violation with an 8 MiB soft, unlimited hard stack.

    Args:
        tmp_path: Scratch directory that receives the rule and source file.

    Returns:
        The finished scan; ``stdout`` holds semgrep's JSON report.
    """
    rules = tmp_path / "rules.yml"
    rules.write_text(
        f"""\
rules:
  - id: {_RULE_ID}
    languages: [python]
    severity: ERROR
    message: eval() call found
    pattern: eval(...)
""",
        encoding="utf-8",
    )
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    (source_dir / "violation.py").write_text(
        "def run(expression):\n    return eval(expression)\n",
        encoding="utf-8",
    )
    return subprocess.run(  # nosec B603 B607 - fixed argv, shell=False
        [
            "sh",
            "-c",
            _LAUNCHER,
            "sh",
            "scan",
            "--config",
            str(rules),
            "--metrics",
            "off",
            "--disable-version-check",
            "--json",
            "--quiet",
            str(source_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp_path),
        },
    )


def test_semgrep_scan_completes_under_unlimited_hard_stack_limit(
    tmp_path: Path,
) -> None:
    """A real scan reports the expected rule and file, not just exit 0.

    Args:
        tmp_path: Scratch directory for the rule and the violating source.
    """
    result = _scan_under_unlimited_hard_stack(tmp_path=tmp_path)

    if result.returncode == _LIMIT_REFUSED:
        # Inside the tools image the suite runs as root, which may set any
        # limit, so a refusal there is an environment regression, not a host
        # quirk to skip past.
        if os.environ.get(TOOLS_IMAGE_ENV) == "1":
            pytest.fail("the tools image refused an unlimited hard stack limit")
        pytest.skip("host refuses an unlimited hard stack limit")

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    report = json.loads(result.stdout)
    assert_that(report["errors"]).described_as("semgrep errors").is_empty()
    assert_that(report["results"]).is_length(1)
    finding = report["results"][0]
    # check_id carries a prefix derived from the rule file's directory.
    assert_that(finding["check_id"]).ends_with(_RULE_ID)
    assert_that(finding["path"]).ends_with("violation.py")
