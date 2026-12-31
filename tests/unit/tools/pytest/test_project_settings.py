"""Lintro never overrides what the project sets for pytest (#4011)."""

from __future__ import annotations

import os
import subprocess  # nosec B404 - runs this interpreter on a sample project
import sys
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.parsers.base_parser import strip_ansi_codes

_REPO_ROOT = Path(__file__).parents[4]
#: Six tests that write down which worker ran them.
_WORKERS = """import os
import time

import pytest


@pytest.mark.parametrize("number", range(6))
def test_worker(number):
    time.sleep(0.05)
    with open(os.environ["WORKERS"], "a") as file:
        print(os.environ.get("PYTEST_XDIST_WORKER", "none"), file=file)
"""
_SLOW = "import time\n\n\ndef test_slow():\n    time.sleep(3)\n"
_TWO = "def test_a():\n    pass\n\n\ndef test_b():\n    assert 1 == 2\n"
#: Runs Lintro as if installed outside a virtual environment, so that it takes
#: the ``pytest`` on PATH.
_OUTSIDE = "import sys; sys.prefix = sys.base_prefix; from lintro.cli import cli; cli()"


def _lintro_test(
    project: Path,
    source: str,
    files: dict[str, str],
    *arguments: str,
    start: tuple[str, ...] = ("-m", "lintro"),
    variables: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Run ``lintro test`` on one test file.

    Args:
        project: Empty directory for the project.
        source: Content of the test file.
        files: Configuration files of the project.
        *arguments: Arguments for ``lintro test``; ``tests`` when there are none.
        start: How Python starts Lintro.
        variables: More environment variables.

    Returns:
        Exit code and everything printed, without colours.
    """
    for name, content in {"tests/test_sample.py": source, **files}.items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV", "PYTEST"))}
    env |= {"PYTHONPATH": str(_REPO_ROOT), "WORKERS": str(project / "workers.txt")}
    run = subprocess.run(  # nosec B603 - fixed argv list; no shell
        [sys.executable, *start, "test", *(arguments or ("tests",))],
        cwd=project,
        env=env | (variables or {}),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return run.returncode, strip_ansi_codes(run.stdout + run.stderr)


def _used_workers(project: Path) -> set[str]:
    """Return the workers that ran tests.

    Args:
        project: Directory of the project.

    Returns:
        Their names, without the main process.
    """
    return set((project / "workers.txt").read_text().split()) - {"none"}


@pytest.mark.parametrize(
    ("files", "variables", "options", "workers", "shown"),
    [
        ({"pytest.ini": "addopts = -n 2"}, {}, "", 2, "2 (set by the project)"),
        ({"pytest.ini": "addopts = -n0"}, {}, "", 0, "0 (set by the project)"),
        ({"pytest.ini": "addopts = -vn0"}, {}, "", 0, "0 (set by the project)"),
        ({}, {"PYTEST_ADDOPTS": "-n 2"}, "", 2, "2 (set by the project)"),
        ({"pytest.ini": "addopts = -n 2"}, {}, "workers=3", 3, "Parallel: 3 "),
        ({"pytest.ini": "addopts = -n 2"}, {}, "workers=0", 0, "Parallel: disabled"),
        ({"pytest.ini": "addopts = -n 2", "pytest.toml": ""}, {}, "workers=0", 0, ""),
    ],
    ids=["number", "off", "joined", "environment", "wins", "wins-off", "empty-toml"],
)
def test_the_project_sets_the_number_of_workers(
    tmp_path: Path,
    files: dict[str, str],
    variables: dict[str, str],
    options: str,
    workers: int,
    shown: str,
) -> None:
    """Lintro's default gives way; a request made to Lintro does not.

    Args:
        tmp_path: Directory for the sample project.
        files: Settings in the ``[pytest]`` section of these files.
        variables: Environment variables.
        options: Lintro's options.
        workers: Expected number of workers; 0 for none.
        shown: Expected part of the line that describes the run.
    """
    config = {
        name: f"[pytest]\n{line}\n" if line else "" for name, line in files.items()
    }
    extra = ("--tool-options", f"pytest:{options}") if options else ()
    code, text = _lintro_test(
        tmp_path,
        _WORKERS,
        config,
        "tests",
        *extra,
        variables=variables,
    )

    assert_that(code).described_as(text).is_equal_to(0)
    assert_that(_used_workers(tmp_path)).is_length(workers)
    assert_that(text).contains(shown)


def test_the_configuration_is_the_one_pytest_finds(tmp_path: Path) -> None:
    """Of two folders, only one has a configuration, and pytest uses it for both.

    Args:
        tmp_path: Directory for the sample project.
    """
    files = {
        "a/pytest.ini": "[pytest]\naddopts = -n0\n",
        "a/test_a.py": _WORKERS,
        "b/test_b.py": "def test_b():\n    pass\n",
    }
    code, text = _lintro_test(tmp_path, "", files, "a", "b")

    assert_that(code).described_as(text).is_equal_to(0)
    assert_that(_used_workers(tmp_path)).is_empty()


@pytest.mark.parametrize(
    "line",
    ["timeout = 1", "addopts = --timeout=1", "addopts = -o timeout=1"],
    ids=["setting", "option", "overridden"],
)
def test_the_project_sets_the_time_limit_of_a_test(tmp_path: Path, line: str) -> None:
    """A test that is too slow for the project fails.

    Args:
        tmp_path: Directory for the sample project.
        line: The project's own setting.
    """
    code, text = _lintro_test(tmp_path, _SLOW, {"pytest.ini": f"[pytest]\n{line}\n"})

    assert_that(code).is_equal_to(1)
    assert_that(text).contains("Timeout")


def test_every_other_setting_reaches_the_tests(tmp_path: Path) -> None:
    """A style that equals pytest's default counts, and Lintro's method is used.

    Args:
        tmp_path: Directory for the sample project.
    """
    source = (
        "def test_a(request):\n"
        "    option = request.config.option\n"
        "    assert (option.tbstyle, option.timeout_method) == ('auto', 'thread')\n"
    )
    config = {"pytest.ini": "[pytest]\naddopts = --tb=auto\ntimeout = 50\n"}
    extra = ("--tool-options", "pytest:timeout_method=thread,pytest:workers=0")
    code, text = _lintro_test(tmp_path, source, config, "tests", *extra)

    assert_that(code).described_as(text).is_equal_to(0)


@pytest.mark.parametrize(
    ("given", "style"),
    [("-k 'not --tb'", "short"), ("'--tb=long'", "long"), ("--tb line", "line")],
    ids=["look-alike", "quoted", "apart"],
)
def test_the_traceback_style_is_read_as_pytest_reads_it(
    tmp_path: Path,
    given: str,
    style: str,
) -> None:
    """Text that only looks like the option is not one.

    Args:
        tmp_path: Directory for the sample project.
        given: Value of ``PYTEST_ADDOPTS``.
        style: Expected style in the test run.
    """
    source = (
        f"def test_a(request):\n    assert request.config.option.tbstyle == {style!r}\n"
    )
    code, text = _lintro_test(tmp_path, source, {}, variables={"PYTEST_ADDOPTS": given})

    assert_that(code).described_as(text).is_equal_to(0)


def test_the_projects_own_report_is_complete(tmp_path: Path) -> None:
    """The report holds the test run, not the empty collection before it.

    Args:
        tmp_path: Directory for the sample project.
    """
    config = {"pytest.ini": "[pytest]\naddopts = --junitxml=$OUT/mine.xml\n"}
    _, text = _lintro_test(tmp_path, _TWO, config, variables={"OUT": "reports"})

    assert_that((tmp_path / "reports/mine.xml").read_text()).contains('tests="2"')
    assert_that((tmp_path / "report.xml").exists()).is_false()
    assert_that(text).contains("test_b", "FAILED")


@pytest.mark.skipif(os.name == "nt", reason="the launcher is a POSIX script")
def test_a_pytest_that_cannot_be_asked_still_runs_the_tests(tmp_path: Path) -> None:
    """A pytest that ignores PYTHONPATH does not find Lintro's plugin.

    Args:
        tmp_path: Directory for the sample project.
    """
    launcher = tmp_path / "bin" / "pytest"
    launcher.parent.mkdir()
    launcher.write_text(
        f"#!{sys.executable} -E\nimport pytest\nraise SystemExit(pytest.main())\n",
    )
    launcher.chmod(0o755)
    path = f"{launcher.parent}{os.pathsep}{os.environ['PATH']}"
    code, text = _lintro_test(
        tmp_path,
        _WORKERS,
        {},
        start=("-c", _OUTSIDE),
        variables={"PATH": path},
    )

    assert_that(code).described_as(text).is_equal_to(0)
    assert_that(_used_workers(tmp_path)).is_empty()
