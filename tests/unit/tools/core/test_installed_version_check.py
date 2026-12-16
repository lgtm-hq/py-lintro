"""The post-install check refuses what ``lintro check`` refuses (#3567).

``install-tools.sh`` runs :mod:`lintro.tools.core.installed_version_check`
after a ``--tools`` run. These tests drive it against an executable on a
temporary ``PATH``. Versions are synthetic: the tool pins 1.2.0 and its
minimum is 1.0.0.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from assertpy import assert_that

from lintro.tools.core import installed_version_check
from lintro.tools.core.installed_version_check import (
    EXIT_REFUSED,
    check_installed,
    manifest_tool_for,
)
from lintro.tools.core.manifest_models import KnownBadVersion, ManifestTool
from lintro.tools.core.tool_registry import ManifestRegistry
from lintro.tools.core.version_parsing import version_refusal

_PIN = "1.2.0"
_MINIMUM = "1.0.0"
_BAD = "1.3.0"
_REASON = "drops findings in nested files"
_ENTRY = KnownBadVersion(
    versions=f"=={_BAD}",
    reason=_REASON,
    reference="https://example.invalid/known-bad",
)

#: A real tool name, so lintro's version parser knows it.
_TOOL = ManifestTool(
    name="osv_scanner",
    version=_PIN,
    min_version=_MINIMUM,
    install_type="binary",
    version_command=("osv-scanner", "--version"),
    known_bad_versions=(_ENTRY,),
)


def _manual_step(tool: ManifestTool) -> str:
    """Stand in for the installer's pinned manual step.

    Args:
        tool: Tool being refused.

    Returns:
        A step naming the pin.
    """
    return f"Install {tool.name} {tool.version} by hand"


def _on_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    output: str,
    *,
    exit_code: int = 0,
) -> Path:
    """Put an ``osv-scanner`` that prints ``output`` first on ``PATH``.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Per-test temporary directory.
        output: What the executable prints for ``--version``.
        exit_code: Its exit status.

    Returns:
        The executable's path.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "osv-scanner"
    exe.write_text(f"#!/bin/sh\necho '{output}'\nexit {exit_code}\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    return exe


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        (_BAD, "known to give wrong results"),
        ("0.9.0", f"below the minimum {_MINIMUM}"),
        (_PIN, None),
        ("1.4.0", None),
        ("not-a-version", None),
    ],
    ids=["known-bad", "below-minimum", "pin", "newer", "unreadable"],
)
def test_version_refusal_matches_the_run(version: str, expected: str | None) -> None:
    """Known-bad and below-minimum are refused; anything else is left alone.

    Args:
        version: Installed version.
        expected: Fragment of the refusal, or None when accepted.
    """
    refusal = version_refusal(
        version,
        minimum=_MINIMUM,
        known_bad=(_ENTRY,),
    )

    if expected is None:
        assert_that(refusal).is_none()
    else:
        assert_that(refusal).contains(expected)


def test_known_bad_reason_wins_below_the_minimum() -> None:
    """A release both listed and below the minimum gets the known-bad reason."""
    entry = KnownBadVersion(
        versions="<1.0.0",
        reason=_REASON,
        reference="https://example.invalid/known-bad",
    )

    refusal = version_refusal("0.9.0", minimum=_MINIMUM, known_bad=(entry,))

    assert_that(refusal).contains(_REASON).does_not_contain("below the minimum")


@pytest.mark.parametrize(
    "name",
    ["osv-scanner", "osv_scanner"],
    ids=["script-name", "manifest-name"],
)
def test_script_names_map_to_manifest_entries(name: str) -> None:
    """The script's hyphenated names and executables find the manifest entry.

    Args:
        name: Name as the script passes it.
    """
    assert_that(manifest_tool_for(name, [_TOOL])).is_same_as(_TOOL)


def test_executable_name_maps_to_its_manifest_entry() -> None:
    """``markdownlint-cli2`` is the markdownlint entry's executable."""
    tool = ManifestTool(
        name="markdownlint",
        version=_PIN,
        min_version=_MINIMUM,
        install_type="npm",
        version_command=("markdownlint-cli2", "--version"),
    )

    assert_that(manifest_tool_for("markdownlint-cli2", [_TOOL, tool])).is_same_as(tool)
    assert_that(manifest_tool_for("unknown-tool", [_TOOL, tool])).is_none()


def test_known_bad_release_on_path_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The refusal names the executable found and the pinned manual step."""
    exe = _on_path(monkeypatch, tmp_path, f"osv-scanner version: {_BAD}")

    problems = check_installed(
        ["osv-scanner"],
        [_TOOL],
        strict=False,
        manual_step=_manual_step,
    )

    assert_that(problems).is_length(1)
    assert_that(problems[0]).contains(
        f"osv-scanner at {exe}",
        _REASON,
        f"Install osv_scanner {_PIN} by hand",
    )


def test_pinned_release_on_path_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The pin passes the check."""
    _on_path(monkeypatch, tmp_path, f"osv-scanner version: {_PIN}")

    problems = check_installed(
        ["osv-scanner"],
        [_TOOL],
        strict=True,
        manual_step=_manual_step,
    )

    assert_that(problems).is_empty()


def test_absent_tool_is_left_to_the_availability_report(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A tool not on PATH is not refused here."""
    monkeypatch.setenv("PATH", str(tmp_path))

    problems = check_installed(
        ["osv-scanner"],
        [_TOOL],
        strict=True,
        manual_step=_manual_step,
    )

    assert_that(problems).is_empty()


@pytest.mark.parametrize(
    ("strict", "refused"),
    [(True, True), (False, False)],
    ids=["replace", "default"],
)
def test_unreadable_version_is_refused_only_when_strict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    strict: bool,
    refused: bool,
) -> None:
    """A replacement cannot confirm a version it cannot read.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Per-test temporary directory.
        strict: Whether the check runs for a replacement.
        refused: Whether the tool is reported.
    """
    _on_path(monkeypatch, tmp_path, "crashed", exit_code=2)

    problems = check_installed(
        ["osv-scanner"],
        [_TOOL],
        strict=strict,
        manual_step=_manual_step,
    )

    assert_that(bool(problems)).is_equal_to(refused)


def test_main_exits_with_the_refusal_status(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The command line exits 3 and prints the refusal to stderr."""
    _on_path(monkeypatch, tmp_path, f"osv-scanner version: {_BAD}")
    registry = MagicMock()
    registry.all_tools.return_value = [_TOOL]
    monkeypatch.setattr(
        ManifestRegistry,
        "load",
        classmethod(lambda _cls: registry),
    )

    status = installed_version_check.main(["osv-scanner"])

    assert_that(status).is_equal_to(EXIT_REFUSED)
    assert_that(capsys.readouterr().err).contains(
        _REASON,
        f"Install osv-scanner {_PIN} from its release page",
    )


@pytest.mark.parametrize(
    ("strict", "refused"),
    [(True, True), (False, False)],
    ids=["replace", "default"],
)
def test_allowed_version_other_than_the_pin_is_refused_only_when_strict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    strict: bool,
    refused: bool,
) -> None:
    """A replacement must leave the pin; a plain run accepts any allowed release.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Per-test temporary directory.
        strict: Whether the check runs for a replacement.
        refused: Whether the tool is reported.
    """
    exe = _on_path(monkeypatch, tmp_path, "osv-scanner version: 1.4.0")

    problems = check_installed(
        ["osv-scanner"],
        [_TOOL],
        strict=strict,
        manual_step=_manual_step,
    )

    assert_that(bool(problems)).is_equal_to(refused)
    if refused:
        assert_that(problems[0]).contains(
            f"osv-scanner at {exe}",
            f"Version 1.4.0 is not the pinned {_PIN}",
        )


def test_cargo_subcommand_is_found_as_its_own_binary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``cargo audit`` is reported at cargo-audit, never at cargo."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cargo = bin_dir / "cargo"
    cargo.write_text("#!/bin/sh\necho 'cargo-audit-audit 0.0.1'\n", encoding="utf-8")
    cargo.chmod(0o755)
    audit = bin_dir / "cargo-audit"
    audit.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    audit.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    tool = ManifestTool(
        name="cargo_audit",
        version=_PIN,
        min_version=_MINIMUM,
        install_type="cargo",
        version_command=("cargo", "audit", "--version"),
    )

    problems = check_installed(
        ["cargo-audit"],
        [tool],
        strict=False,
        manual_step=_manual_step,
    )

    assert_that(problems).is_length(1)
    assert_that(problems[0]).starts_with(f"cargo-audit at {audit}:")
    assert_that(problems[0]).does_not_contain(f"{cargo}:")
