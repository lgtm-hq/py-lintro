"""``lintro doctor`` reads trivy's version; ``lintro list-tools`` lists it."""

from __future__ import annotations

from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli_utils.commands.list_tools import list_tools_command
from lintro.tools.core.version_checking import get_install_hints
from lintro.tools.core.version_parsing import extract_version_from_output

#: ``trivy --version`` with a downloaded database. The version is a sample,
#: not the pin, so a version bump never touches this test.
_VERSION_WITH_DB = """Version: 0.65.1
Vulnerability DB:
  Version: 2
  UpdatedAt: 2026-12-15 19:06:38.998832223 +0000 UTC
  NextUpdate: 2026-12-16 19:06:38.998831562 +0000 UTC
  DownloadedAt: 2026-12-15 19:42:33.526186 +0000 UTC
"""


def test_version_is_read_with_database_block() -> None:
    """The tool version wins over the database schema and dates."""
    assert_that(extract_version_from_output(_VERSION_WITH_DB, "trivy")).is_equal_to(
        "0.65.1",
    )


def test_version_is_read_without_database() -> None:
    """The tools image has no database; the version line alone parses."""
    assert_that(extract_version_from_output("Version: 0.65.1\n", "trivy")).is_equal_to(
        "0.65.1",
    )


def test_install_hint_mentions_database() -> None:
    """The install hint says the database is a separate download."""
    hint = get_install_hints()["trivy"]

    assert_that(hint).contains("aquasecurity/trivy", "--download-db-only")


def test_list_tools_includes_trivy() -> None:
    """``lintro list-tools`` lists the registered trivy plugin."""
    result = CliRunner().invoke(list_tools_command, [], terminal_width=240)

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(result.output).contains("trivy")
