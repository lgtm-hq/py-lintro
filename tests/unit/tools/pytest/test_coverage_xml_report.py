"""Tests for where the coverage XML report is written.

pytest-cov uses the path after ``xml:`` literally, so lintro must hand over the
requested path unchanged. These tests lock in both the emitted flags and the
file a real pytest-cov run creates (#3930).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from click.testing import CliRunner
from defusedxml import ElementTree

from lintro.cli import cli
from lintro.tools.pytest.pytest_command_builder import add_coverage_options
from lintro.utils.config import clear_pyproject_cache

CUSTOM_PATHS = [
    pytest.param("custom.xml", id="path=custom_name"),
    pytest.param("reports.xml.d/nested/unit.xml", id="path=nested_dir_with_xml"),
    pytest.param("my reports/unit coverage.xml", id="path=spaces"),
    pytest.param("custom", id="path=bare_name"),
]

PASSING_TEST = "def test_value():\n    assert value() == 1\n"
FAILING_TEST = "def test_value():\n    assert value() == 2\n"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a small package and make it the working directory.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest monkeypatch fixture used to isolate the run.

    Returns:
        The project directory.
    """
    monkeypatch.delenv("COVERAGE_RCFILE", raising=False)
    monkeypatch.chdir(tmp_path)
    clear_pyproject_cache()
    (tmp_path / "sample.py").write_text(
        "def value():\n    return 1\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    return tmp_path


def _write_test(project: Path, body: str) -> None:
    """Write the project's only test module.

    Args:
        project: The project directory.
        body: Source of the test function.
    """
    (project / "tests" / "test_sample.py").write_text(
        f"from sample import value\n\n\n{body}",
        encoding="utf-8",
    )


def _files(project: Path) -> set[str]:
    """List the project's files, leaving out bytecode caches.

    Args:
        project: The project directory.

    Returns:
        POSIX paths relative to the project directory.
    """
    return {
        path.relative_to(project).as_posix()
        for path in project.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


@pytest.mark.parametrize("path", CUSTOM_PATHS)
def test_custom_xml_path_is_passed_unchanged(project: Path, path: str) -> None:
    """A custom path reaches pytest-cov exactly as it was requested.

    Args:
        project: Isolated working directory.
        path: Requested report path.
    """
    command: list[str] = []

    add_coverage_options(command, {"coverage_xml": path})

    assert_that(command).is_equal_to(["--cov=.", "--cov-report", f"xml:{path}"])


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        pytest.param(
            {"coverage_xml": "coverage.xml"},
            ["--cov=.", "--cov-report=xml"],
            id="options=default_xml",
        ),
        pytest.param(
            {"coverage_report": True},
            ["--cov=.", "--cov-report=html", "--cov-report=xml"],
            id="options=combined_report",
        ),
        pytest.param(
            {
                "coverage_html": "site/index.html",
                "coverage_xml": "custom.xml",
                "coverage_term_missing": True,
            },
            [
                "--cov=.",
                "--cov-report",
                "html:site",
                "--cov-report",
                "xml:custom.xml",
                "--cov-report=term-missing",
            ],
            id="options=custom_xml_with_other_reports",
        ),
    ],
)
def test_default_and_other_reports_keep_their_flags(
    project: Path,
    options: dict[str, Any],
    expected: list[str],
) -> None:
    """The default XML report and the other report types are unaffected.

    Args:
        project: Isolated working directory.
        options: Coverage options for the run.
        expected: Flags the builder must emit.
    """
    command: list[str] = []

    add_coverage_options(command, options)

    assert_that(command).is_equal_to(expected)


@pytest.mark.parametrize(
    "path",
    [pytest.param("coverage.xml", id="path=default"), *CUSTOM_PATHS],
)
def test_run_writes_xml_only_to_the_requested_path(
    project: Path,
    cli_runner: CliRunner,
    path: str,
) -> None:
    """A real pytest-cov run creates the requested file and no sibling.

    Args:
        project: Isolated project with one passing test.
        cli_runner: CLI runner.
        path: Requested report path.
    """
    _write_test(project, PASSING_TEST)
    options = f"pytest:workers=0,pytest:auto_junitxml=False,pytest:coverage_xml={path}"
    before = _files(project)

    result = cli_runner.invoke(cli, ["test", "tests", "--tool-options", options])

    assert_that(result.exit_code).described_as(result.output).is_equal_to(0)
    created = {
        name
        for name in _files(project) - before
        if not name.startswith((".coverage", ".lintro", ".pytest_cache"))
    }
    assert_that(created).is_equal_to({path})
    root = ElementTree.fromstring((project / path).read_bytes())
    assert_that(root.tag).is_equal_to("coverage")
    filenames = [node.get("filename") for node in root.iter("class")]
    assert_that(filenames).contains("sample.py")


def test_failing_suite_still_fails_and_writes_the_report(
    project: Path,
    cli_runner: CliRunner,
) -> None:
    """A failing test keeps its exit status when a custom report is requested.

    Args:
        project: Isolated project with one failing test.
        cli_runner: CLI runner.
    """
    _write_test(project, FAILING_TEST)
    options = "pytest:workers=0,pytest:coverage_xml=custom.xml"

    result = cli_runner.invoke(cli, ["test", "tests", "--tool-options", options])

    assert_that(result.exit_code).is_equal_to(1)
    root = ElementTree.fromstring((project / "custom.xml").read_bytes())
    assert_that(root.tag).is_equal_to("coverage")
