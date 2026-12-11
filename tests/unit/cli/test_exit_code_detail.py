"""``--exit-code-detail`` through the real ``lintro chk`` CLI (#3611).

Only the capability probe is replaced, so the outcome model, exit-code
resolution and renderers run as shipped.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that
from click.testing import CliRunner, Result

from lintro.cli import cli
from lintro.config.config_loader import get_config
from lintro.enums.probe_failure import ProbeFailure
from lintro.models.core.tool_snapshot import ToolSnapshot
from lintro.utils import tool_snapshots


def _missing(name: str, **kwargs: object) -> ToolSnapshot:
    """Report a tool whose binary is not on PATH.

    Args:
        name: Tool under inspection.
        **kwargs: Ignored probe options.

    Returns:
        Unavailable evidence.
    """
    return ToolSnapshot(
        name=name,
        available=False,
        probe_error=f"{name} not found in PATH",
        remediation_hint="Install it.",
        probe_failure=ProbeFailure.BINARY_MISSING,
    )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project with one Dockerfile and a missing hadolint.

    Args:
        tmp_path: Isolated project directory.
        monkeypatch: Working-directory and probe control.

    Returns:
        The project root, which is also the working directory.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LINTRO_ALLOW_VERSION_LAG", raising=False)
    monkeypatch.setattr(tool_snapshots, "get_tool_snapshot", _missing)
    (tmp_path / "Dockerfile").write_text("FROM alpine:3.20\nRUN echo hi\n")
    return tmp_path


def _chk(project: Path, *args: str) -> Result:
    """Run ``lintro chk`` on hadolint only.

    Args:
        project: Project to check.
        *args: Extra ``chk`` arguments.

    Returns:
        The Click result.
    """
    return CliRunner().invoke(
        cli,
        ["chk", *args, "--tools", "hadolint", "--no-art", str(project)],
        catch_exceptions=False,
    )


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("--exit-code-detail", "--strict-missing-tools"), 3),
        (("--strict-missing-tools",), 1),
        (("--exit-code-detail",), 0),
    ],
    ids=["detail-strict", "default-strict", "detail-non-strict"],
)
def test_unavailable_tool_exit_code_follows_flag_and_policy(
    project: Path,
    args: tuple[str, ...],
    expected: int,
) -> None:
    """A strict unavailable tool is no verdict (3) only with the flag.

    Args:
        project: Project with a Dockerfile.
        args: Flags for the run.
        expected: Process exit code.
    """
    result = _chk(project, *args)

    assert_that(result.exit_code).is_equal_to(expected)


def test_config_key_enables_detail_and_flag_turns_it_off(project: Path) -> None:
    """``execution.exit_code_detail`` applies; ``--no-exit-code-detail`` wins.

    Args:
        project: Project with a Dockerfile.
    """
    (project / ".lintro-config.yaml").write_text(
        "execution:\n  exit_code_detail: true\n  strict_missing_tools: true\n",
    )

    configured = _chk(project)
    overridden = _chk(project, "--no-exit-code-detail")

    assert_that(configured.exit_code).is_equal_to(3)
    assert_that(overridden.exit_code).is_equal_to(1)
    assert_that(get_config().execution.exit_code_detail).is_true()


def test_usage_error_keeps_exit_two(project: Path) -> None:
    """A bad invocation stays Click's usage error under the detailed contract.

    Args:
        project: Project with a Dockerfile.
    """
    result = _chk(project, "--exit-code-detail", "--output-format", "nope")

    assert_that(result.exit_code).is_equal_to(2)


@pytest.mark.parametrize(
    ("args", "expected"),
    [(("--exit-code-detail",), 3), ((), 1)],
    ids=["detailed", "default"],
)
def test_lintro_config_error_exit_code(
    project: Path,
    args: tuple[str, ...],
    expected: int,
) -> None:
    """An unparsable lintro config is no verdict only when the flag asks.

    Args:
        project: Project with a Dockerfile.
        args: Flags for the run.
        expected: Process exit code.
    """
    (project / ".lintro-config.yaml").write_text(
        "execution:\n  max_fix_retries: 99\n",
    )

    result = _chk(project, *args)

    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(result.output).contains("max_fix_retries")
