"""A tool's pre-release version keeps its identity through every check (#3566).

``2.7.0-rc.1`` used to read as the final ``2.7.0``: it passed a ``>=2.7.0``
minimum, missed a known-bad entry written for ``2.7.0rc1`` and matched one
written for ``2.7.0``. Extraction now keeps the pre-release suffix a tool
prints, :func:`parse_version` maps it to PEP 440, and every consumer (the
minimum gate, the known-bad list, doctor, the installer and the upgrade
advisory) orders it below its release. Build metadata never orders a version.
Given a hyphenated tag it does not know, :func:`parse_version` raises rather
than read the release; extraction from raw output leaves such a tag out, as
before, but returns no version at all when a pre-release tag it could not keep
whole follows the release.

The versions here are synthetic (``9.9.9``) so no pin from the manifest is
repeated; the output shapes are the ones the wrapped tools print.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.tool_status import ToolStatus
from lintro.tools.core import version_parsing
from lintro.tools.core.manifest_models import KnownBadVersion
from lintro.tools.core.tool_installer import ToolInstaller
from lintro.tools.core.version_checking import build_outdated_version_advisory
from lintro.tools.core.version_parsing import (
    check_tool_version,
    compare_versions,
    extract_version_from_output,
    find_known_bad_version,
    parse_version,
)
from lintro.utils.doctor_report import tool_status_for_versions

_RELEASE = "9.9.9"

_ENTRY = KnownBadVersion(
    versions="==9.9.9rc1",
    reason="test-only bad pre-release",
    reference="https://example.invalid/known-bad",
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("9.9.9-rc.1", "9.9.9rc1"),
        ("9.9.9-rc1", "9.9.9rc1"),
        ("9.9.9rc1", "9.9.9rc1"),
        ("9.9.9-RC.1", "9.9.9rc1"),
        ("v9.9.9-rc.1", "9.9.9rc1"),
        ("9.9.9-beta.2", "9.9.9b2"),
        ("9.9.9-beta", "9.9.9b0"),
        ("9.9.9b2", "9.9.9b2"),
        ("9.9.9-alpha", "9.9.9a0"),
        ("9.9.9-alpha.1", "9.9.9a1"),
        ("9.9.9a1", "9.9.9a1"),
        ("9.9.9-preview.3", "9.9.9rc3"),
        ("9.9.9-pre", "9.9.9rc0"),
        ("9.9.9-dev", "9.9.9.dev0"),
        ("9.9.9.dev0", "9.9.9.dev0"),
        ("9.9.9-dev.20260101", "9.9.9.dev20260101"),
        ("9.9.9-rc.1+build.5", "9.9.9rc1"),
        ("9.9.9rc1.dev2", "9.9.9rc1.dev2"),
        ("9.9.9-rc.1.dev2", "9.9.9rc1.dev2"),
        ("9.9.9-alpha.1.dev3", "9.9.9a1.dev3"),
    ],
)
def test_parse_version_keeps_the_prerelease(text: str, expected: str) -> None:
    """Semver and PEP 440 pre-release forms read as the same PEP 440 version.

    Args:
        text: Version text as a tool prints it.
        expected: The PEP 440 version it must read as.
    """
    parsed = parse_version(text)

    assert_that(str(parsed)).is_equal_to(expected)
    assert_that(parsed.is_prerelease).is_true()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("9.9.9", "9.9.9"),
        ("v9.9.9", "9.9.9"),
        ("9.9", "9.9"),
        ("9.9.9+build.5", "9.9.9"),
        ("9.9.9.post1", "9.9.9.post1"),
    ],
)
def test_parse_version_reads_final_releases_as_before(
    text: str,
    expected: str,
) -> None:
    """A final release, with or without build metadata, is not a pre-release.

    Args:
        text: Version text as a tool prints it.
        expected: The PEP 440 version it must read as.
    """
    parsed = parse_version(text)

    assert_that(str(parsed)).is_equal_to(expected)
    assert_that(parsed.is_prerelease).is_false()


@pytest.mark.parametrize(
    "prerelease",
    ["9.9.9-rc.1", "9.9.9-rc1", "9.9.9-beta.2", "9.9.9-alpha", "9.9.9a1", "9.9.9-dev"],
)
def test_prerelease_sorts_below_its_release(prerelease: str) -> None:
    """A pre-release of 9.9.9 is below 9.9.9 and above 9.9.8.

    Args:
        prerelease: A pre-release of 9.9.9.
    """
    assert_that(compare_versions(prerelease, _RELEASE)).is_equal_to(-1)
    assert_that(compare_versions(_RELEASE, prerelease)).is_equal_to(1)
    assert_that(compare_versions(prerelease, "9.9.8")).is_equal_to(1)


def test_prereleases_order_dev_alpha_beta_rc_release() -> None:
    """The pre-release kinds order as PEP 440 orders them."""
    printed = ["9.9.9", "9.9.9-rc.2", "9.9.9-rc.1", "9.9.9-beta.1", "9.9.9-alpha"]
    printed.append("9.9.9-dev")

    ordered = sorted(printed, key=parse_version)

    assert_that(ordered).is_equal_to(
        [
            "9.9.9-dev",
            "9.9.9-alpha",
            "9.9.9-beta.1",
            "9.9.9-rc.1",
            "9.9.9-rc.2",
            "9.9.9",
        ],
    )


@pytest.mark.parametrize(
    "printed",
    ["9.9.9rc1.dev2", "9.9.9-rc.1.dev2", "9.9.9-rc1.dev2"],
)
def test_dev_build_of_a_prerelease_sorts_below_it(printed: str) -> None:
    """``rc1.dev2`` is below ``rc1`` and is not named by an entry for ``rc1``.

    Args:
        printed: A dev build of 9.9.9rc1 as a tool prints it.
    """
    extracted = extract_version_from_output(f"tool {printed}", "gitleaks")

    assert_that(extracted).is_equal_to(printed)
    assert_that(compare_versions(printed, "9.9.9rc1")).is_equal_to(-1)
    assert_that(compare_versions(printed, "9.9.9b9")).is_equal_to(1)
    assert_that(find_known_bad_version(printed, [_ENTRY])).is_none()
    assert_that(ToolInstaller._version_meets_minimum(printed, "9.9.9rc1")).is_false()
    assert_that(
        tool_status_for_versions(
            installed=printed,
            recommended=_RELEASE,
            minimum="9.9.9rc1",
        ),
    ).is_equal_to(ToolStatus.INCOMPATIBLE)


@pytest.mark.parametrize(
    ("tool", "output"),
    [
        ("gitleaks", "9.9.9.dev1rc1"),
        ("gitleaks", "9.9.9rc1.dev2x"),
        ("ruff", "ruff 9.9.9.dev1rc1"),
        ("black", "black, 9.9.9.dev1rc1 (compiled: no)"),
        ("clippy", "rustc 9.9.9.dev1rc1 (abc1234 2026-01-01)"),
        ("markdownlint", "markdownlint-cli2 v9.9.9.dev1rc1"),
    ],
)
def test_suffix_not_kept_whole_is_no_version_not_the_release(
    tool: str,
    output: str,
) -> None:
    """A pre-release tag left after the kept text makes the output unreadable.

    Args:
        tool: Tool whose parser reads the output.
        output: Version output with a suffix in an order PEP 440 does not allow.
    """
    assert_that(extract_version_from_output(output, tool)).is_none()


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("9.9.9+build.5", "9.9.9"),
        ("9.9.9+build.5", "9.9.9+build.6"),
        ("9.9.9-rc.1+build.5", "9.9.9rc1"),
    ],
)
def test_build_metadata_never_orders_a_version(left: str, right: str) -> None:
    """Versions that differ only in build metadata compare equal.

    Args:
        left: A version with build metadata.
        right: The same version with other or no build metadata.
    """
    assert_that(compare_versions(left, right)).is_equal_to(0)


@pytest.mark.parametrize(
    "text",
    [
        "9.9.9-nightly",
        "9.9.9-stable",
        "9.9.9-SNAPSHOT",
        "9.9.9-device",
        "9.9.9-5-gabc123",
        "9.9.9-rc.1-5-gabc123",
        "dev",
        "v",
        "",
    ],
)
def test_unknown_version_text_is_refused_not_read_as_a_release(text: str) -> None:
    """Text lintro cannot order raises, and no check treats it as clean.

    Args:
        text: Version text with a tag lintro does not know.
    """
    with pytest.raises(ValueError, match="Unable to parse version string"):
        parse_version(text)
    assert_that(find_known_bad_version(text, [_ENTRY])).is_none()
    assert_that(
        tool_status_for_versions(
            installed=text,
            recommended=_RELEASE,
            minimum="0.0.1",
        ),
    ).is_equal_to(ToolStatus.UNKNOWN)
    assert_that(ToolInstaller._version_meets_minimum(text, "0.0.1")).is_false()


@pytest.mark.parametrize(
    ("tool", "output", "expected"),
    [
        ("gitleaks", "9.9.9-rc.1", "9.9.9-rc.1"),
        ("osv_scanner", "osv-scanner version: 9.9.9-rc1\ncommit: n/a", "9.9.9-rc1"),
        ("prettier", "9.9.9-alpha.1", "9.9.9-alpha.1"),
        (
            "shellcheck",
            "ShellCheck\nversion: 9.9.9-beta.2\nlicense: GPL",
            "9.9.9-beta.2",
        ),
        ("gitleaks", "9.9.9-rc.1+build.5", "9.9.9-rc.1"),
        ("black", "black, 9.9.9b2 (compiled: yes)", "9.9.9b2"),
        ("ruff", "ruff 9.9.9rc1", "9.9.9rc1"),
        ("mypy", "mypy 9.9.9.dev0 (compiled: no)", "9.9.9.dev0"),
        ("ruff", "ruff 9.9.9-RC.1", "9.9.9-RC.1"),
        (
            "markdownlint",
            "markdownlint-cli2 v9.9.9-beta.2 (markdownlint v0.0.1)",
            "9.9.9-beta.2",
        ),
        ("clippy", "rustc 9.9.9-beta.3 (abc1234 2026-01-01)", "9.9.9-beta.3"),
        ("gitleaks", "9.9.9rc1.dev2", "9.9.9rc1.dev2"),
        ("gitleaks", "9.9.9-rc.1.dev2", "9.9.9-rc.1.dev2"),
        ("ruff", "ruff 9.9.9rc1.dev2", "9.9.9rc1.dev2"),
        ("black", "black, 9.9.9rc1.dev2 (compiled: no)", "9.9.9rc1.dev2"),
    ],
)
def test_extraction_keeps_the_prerelease_suffix(
    tool: str,
    output: str,
    expected: str,
) -> None:
    """Every extraction path returns the pre-release text the tool printed.

    Args:
        tool: Tool whose parser reads the output.
        output: What the tool's version command printed.
        expected: The version text lintro must read and display.
    """
    extracted = extract_version_from_output(output, tool)

    assert_that(extracted).is_equal_to(expected)
    assert_that(compare_versions(expected, _RELEASE)).is_equal_to(-1)


@pytest.mark.parametrize(
    ("tool", "output"),
    [
        ("hadolint", "Haskell Dockerfile Linter 9.9.9-no-git"),
        ("rustfmt", "rustfmt 9.9.9-stable (abc1234 2026-01-01)"),
        ("rustfmt", "rustfmt 9.9.9-beta (abc1234 2026-01-01)"),
        ("rustfmt", "rustfmt 9.9.9-nightly (abc1234 2026-01-01)"),
        ("clippy", "rustc 9.9.9-nightly (abc1234 2026-01-01)"),
        ("gitleaks", "v9.9.9-5-gabc1234"),
        ("gitleaks", "9.9.9-device"),
        ("ruff", "ruff 9.9.9+build.5"),
    ],
)
def test_extraction_leaves_out_tags_that_are_not_prereleases(
    tool: str,
    output: str,
) -> None:
    """Channel, git-describe and build tags stay outside the version text.

    rustfmt's ``-beta`` names the toolchain channel, not a rustfmt
    pre-release, so it is left out like ``-stable``.

    Args:
        tool: Tool whose parser reads the output.
        output: What the tool's version command printed.
    """
    assert_that(extract_version_from_output(output, tool)).is_equal_to(_RELEASE)


@pytest.mark.parametrize(
    ("tool", "output", "expected"),
    [
        ("actionlint", "9.9.9\nbuilt with go1.24.0 compiler for darwin/arm64", "9.9.9"),
        ("bandit", "__main__.py 9.9.9\n  python version = 3.13.0", "9.9.9"),
        ("black", "black, 9.9.9 (compiled: yes)\nPython (CPython) 3.13.0", "9.9.9"),
        ("cargo_deny", "cargo-deny 9.9.9", "9.9.9"),
        ("checkov", "9.9.9", "9.9.9"),
        ("clippy", "clippy 0.1.99 (abc1234 2026-01-01)", "1.99.0"),
        ("clippy", "rustc 9.9.9 (abc1234 2026-01-01)", "9.9.9"),
        (
            "golangci_lint",
            "golangci-lint has version 9.9.9 built with go1.24.3 from 1a2b3c4",
            "9.9.9",
        ),
        ("hadolint", "Haskell Dockerfile Linter 9.9.9", "9.9.9"),
        (
            "markdownlint",
            "markdownlint-cli2 v9.9.9 (markdownlint v0.0.1)",
            "9.9.9",
        ),
        ("mypy", "mypy 9.9.9 (compiled: yes)", "9.9.9"),
        ("osv_scanner", "osv-scanner version: 9.9.9\ncommit: abc1234", "9.9.9"),
        ("pylint", "pylint 9.9.9\nastroid 0.0.1\nPython 3.13.0", "9.9.9"),
        ("pytest", "pytest 9.9.9", "9.9.9"),
        ("rustc", "rustc 9.9.9 (abc1234 2026-01-01)", "9.9.9"),
        ("rustfmt", "rustfmt 9.9.9-stable (abc1234 2026-01-01)", "9.9.9"),
        (
            "shellcheck",
            "ShellCheck\nversion: 9.9.9\nlicense: GNU General Public License, version 3",
            "9.9.9",
        ),
        ("shfmt", "v9.9.9", "9.9.9"),
        ("sqlfluff", "sqlfluff, version 9.9.9", "9.9.9"),
        ("taplo", "taplo 9.9.9", "9.9.9"),
        ("trufflehog", "trufflehog 9.9.9", "9.9.9"),
        ("typos", "typos-cli 9.9.9", "9.9.9"),
        ("vale", "vale version v9.9.9", "9.9.9"),
        ("yamllint", "yamllint 9.9", "9.9"),
    ],
)
def test_final_release_extraction_is_unchanged(
    tool: str,
    output: str,
    expected: str,
) -> None:
    """Final releases read exactly as they did before pre-releases were kept.

    Args:
        tool: Tool whose parser reads the output.
        output: What the tool's version command printed.
        expected: The version text lintro read before #3566.
    """
    extracted = extract_version_from_output(output, tool)

    assert_that(extracted).is_equal_to(expected)
    assert_that(parse_version(expected).is_prerelease).is_false()


@pytest.mark.parametrize(
    "output",
    ["\x1b[31mdev\x1b[0m", "\x1b]0;osv-scanner\x07dev", "\x1b[1;32mversion: dev"],
    ids=["sgr-colour", "osc-title", "bold-colour"],
)
def test_terminal_escape_codes_are_not_read_as_a_version(output: str) -> None:
    """A colour or title escape around ``dev`` is no version at all.

    Args:
        output: Version output wrapped in terminal escape sequences.
    """
    assert_that(extract_version_from_output(output, "osv_scanner")).is_none()


def test_coloured_version_is_read_without_its_escape_codes() -> None:
    """A version printed in colour reads as the version, not the colour code."""
    output = "osv-scanner version: \x1b[32m9.9.9-rc.1\x1b[0m"

    assert_that(extract_version_from_output(output, "osv_scanner")).is_equal_to(
        "9.9.9-rc.1",
    )


@pytest.mark.parametrize(
    ("specifier", "listed"),
    [
        ("==9.9.9rc1", True),
        ("==9.9.9", False),
        (">=9.9.9rc1,<=9.9.9rc3", True),
        ("==9.9.*", True),
        # PEP 440: "<9.9.9" leaves out 9.9.9's own pre-releases.
        (">=9.9.8,<9.9.9", False),
    ],
)
@pytest.mark.parametrize("printed", ["9.9.9-rc.1", "9.9.9-rc1", "9.9.9rc1"])
def test_known_bad_entry_names_the_prerelease_not_its_release(
    printed: str,
    specifier: str,
    listed: bool,
) -> None:
    """An entry for the rc matches it; an entry for the final release does not.

    Args:
        printed: The rc as a tool prints it.
        specifier: The known-bad entry's PEP 440 specifier.
        listed: Whether the entry must match.
    """
    entry = KnownBadVersion(
        versions=specifier,
        reason=_ENTRY.reason,
        reference=_ENTRY.reference,
    )

    found = find_known_bad_version(printed, [entry])

    assert_that(found).is_equal_to(entry if listed else None)


@pytest.mark.parametrize(
    ("installed", "minimum", "recommended", "known_bad", "status"),
    [
        ("9.9.9-rc.1", "9.9.9", "9.9.9", (), ToolStatus.INCOMPATIBLE),
        ("9.9.9-rc.1", "9.9.8", "9.9.9", (), ToolStatus.OUTDATED),
        ("9.9.9-rc.1", "9.9.8", "9.9.8", (_ENTRY,), ToolStatus.INCOMPATIBLE),
        ("9.9.9-rc.1", "9.9.8", "9.9.9rc1", (), ToolStatus.OK),
        ("9.9.9", "9.9.9-rc.1", "9.9.9", (), ToolStatus.OK),
    ],
)
def test_doctor_orders_the_prerelease(
    installed: str,
    minimum: str,
    recommended: str,
    known_bad: tuple[KnownBadVersion, ...],
    status: ToolStatus,
) -> None:
    """Doctor classifies an rc against the minimum, pin and known-bad list.

    Args:
        installed: Installed version as the tool prints it.
        minimum: The tool's minimum version.
        recommended: The tool's pinned version.
        known_bad: The tool's known-bad entries.
        status: The status doctor must report.
    """
    result = tool_status_for_versions(
        installed=installed,
        recommended=recommended,
        minimum=minimum,
        known_bad=known_bad,
    )

    assert_that(result).is_equal_to(status)


@pytest.mark.parametrize(
    ("installed", "minimum", "meets"),
    [
        ("9.9.9-rc.1", "9.9.9", False),
        ("9.9.9-rc.1", "9.9.8", True),
        ("9.9.9", "9.9.9-rc.1", True),
        ("9.9.9+build.5", "9.9.9", True),
    ],
)
def test_installer_orders_the_prerelease(
    installed: str,
    minimum: str,
    meets: bool,
) -> None:
    """The installer does not treat an rc as the release it precedes.

    Args:
        installed: Installed version as the tool prints it.
        minimum: Version the installer requires.
        meets: Whether the installed version satisfies it.
    """
    assert_that(ToolInstaller._version_meets_minimum(installed, minimum)).is_equal_to(
        meets,
    )


def test_upgrade_advisory_shows_the_prerelease_it_upgrades_from() -> None:
    """An rc of the pin gets an upgrade advisory naming the rc as installed."""
    advisory = build_outdated_version_advisory(
        tool="osv_scanner",
        installed="9.9.9-rc.1",
        latest_known=_RELEASE,
        install_type="binary",
    )

    fields = advisory.to_dict() if advisory is not None else {}

    assert_that(fields).contains_entry({"installed": "9.9.9-rc.1"})
    assert_that(fields).contains_entry({"latest_known": _RELEASE})


def test_unparseable_extracted_version_is_reported_unreadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A version the gate cannot order fails as unreadable, never as clean.

    Extraction only returns text :func:`parse_version` accepts, so this
    stands in a parser that returns more, to pin the gate's own guard.

    Args:
        tmp_path: Directory for the fake binary.
        monkeypatch: Replaces the extractor for this test.
    """
    binary = tmp_path / "osv-scanner"
    binary.write_text("#!/bin/sh\necho 'osv-scanner version: 9.9.9-nightly'\n")
    binary.chmod(0o755)
    monkeypatch.setattr(
        version_parsing,
        "extract_version_from_output",
        lambda _output, _tool: "9.9.9-nightly",
    )

    info = check_tool_version("osv_scanner", [str(binary)])

    assert_that(info.parse_failed).is_true()
    assert_that(info.version_check_passed).is_false()
    assert_that(info.current_version).is_none()
    assert_that(info.error_message).contains("9.9.9-nightly")
