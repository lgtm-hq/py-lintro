"""Real ``lintro test`` runs with a pytest that lacks plugins (#3995, #3998)."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs this interpreter on a sample project
import sys
import sysconfig
import venv
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.parsers.base_parser import strip_ansi_codes

_REPO_ROOT = Path(__file__).parents[4]
#: Runs Lintro as if installed outside a virtual environment, so that it takes
#: the ``pytest`` on PATH.
_OUTSIDE = "import sys; sys.prefix = sys.base_prefix; from lintro.cli import cli; cli()"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="links and a POSIX script")


def _environment(root: Path, *left_out: str) -> Path:
    """Build a virtual environment with almost everything installed here.

    Args:
        root: Empty directory for the environment.
        *left_out: Prefixes of the files and folders to leave out.

    Returns:
        Directory that holds the environment's ``python`` and ``pytest``.
    """
    venv.create(root, symlinks=True)
    packages = Path(sysconfig.get_path("purelib", vars={"base": str(root)}))
    for entry in Path(sysconfig.get_path("purelib")).iterdir():
        if not entry.name.startswith(left_out):
            (packages / entry.name).symlink_to(entry)
    scripts = root / "bin"
    launcher = scripts / "pytest"
    launcher.write_text(
        f"#!{scripts / 'python'}\nimport pytest\nraise SystemExit(pytest.main())\n",
    )
    launcher.chmod(0o755)
    return scripts


@pytest.fixture(scope="module")
def without_xdist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build an environment without pytest-xdist.

    Args:
        tmp_path_factory: Pytest fixture for temporary directories.

    Returns:
        Directory that holds the environment's ``python`` and ``pytest``.
    """
    root = tmp_path_factory.mktemp("without-xdist")
    return _environment(root, "xdist", "pytest_xdist")


@pytest.fixture(scope="module")
def without_both(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build an environment without pytest-xdist and pytest-timeout.

    Args:
        tmp_path_factory: Pytest fixture for temporary directories.

    Returns:
        Directory that holds the environment's ``python`` and ``pytest``.
    """
    root = tmp_path_factory.mktemp("without-both")
    return _environment(root, "xdist", "pytest_xdist", "pytest_timeout")


def _lintro_test(
    project: Path,
    options: str,
    start: list[str],
    search_path: Path | None = None,
    extra: tuple[str, ...] = (),
) -> tuple[int, str, dict[str, object]]:
    """Run ``lintro test`` on a suite whose test records its worker.

    Args:
        project: Directory to create the suite in.
        options: Value for ``--tool-options``; empty for none.
        start: Command that starts Lintro.
        search_path: Directory to put first on PATH.
        extra: More arguments.

    Returns:
        Exit code, printed text without colours, and the pytest result.
    """
    tests = project / "tests"
    tests.mkdir()
    (tests / "test_sample.py").write_text(
        "import os\nfrom pathlib import Path\n\n\n"
        "def test_worker():\n"
        "    worker = os.environ.get('PYTEST_XDIST_WORKER', 'none')\n"
        "    Path('worker.txt').write_text(worker)\n",
    )
    environment = os.environ | {"PYTHONPATH": str(_REPO_ROOT)}
    for name in ("PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER"):
        environment.pop(name, None)
    if search_path is not None:
        environment["PATH"] = f"{search_path}{os.pathsep}{environment['PATH']}"
    report = project / "report.json"
    command = [*start, "test", "tests", *extra, "--output-format", "json"]
    command += ["--output", str(report)]
    if options:
        command += ["--tool-options", options]
    run = subprocess.run(  # nosec B603 - fixed argv
        command,
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    text = strip_ansi_codes(run.stdout + run.stderr)
    result = json.loads(report.read_text())["results"][0]
    return run.returncode, text, result


@pytest.mark.parametrize("options", ["", "pytest:workers=0"], ids=["unset", "off"])
def test_tests_run_one_after_another_without_the_plugin(
    without_xdist: Path,
    tmp_path: Path,
    options: str,
) -> None:
    """Nobody asked for parallel tests, so a missing plugin is no obstacle.

    Args:
        without_xdist: Scripts directory of an environment without the plugin.
        tmp_path: Temporary directory for the sample suite.
        options: Tool options of the run.
    """
    start = [str(without_xdist / "python"), "-m", "lintro"]
    code, text, result = _lintro_test(tmp_path, options, start)

    assert_that(code).described_as(text).is_equal_to(0)
    assert_that(result["success"]).is_true()
    assert_that((tmp_path / "worker.txt").read_text()).is_equal_to("none")


def test_the_pytest_that_runs_the_tests_decides(
    without_xdist: Path,
    tmp_path: Path,
) -> None:
    """Lintro's own environment has the plugin, the pytest on PATH does not.

    Args:
        without_xdist: Scripts directory of an environment without the plugin.
        tmp_path: Temporary directory for the sample suite.
    """
    start = [sys.executable, "-c", _OUTSIDE]
    code, text, _ = _lintro_test(tmp_path, "", start, without_xdist)

    assert_that(code).described_as(text).is_equal_to(0)
    assert_that((tmp_path / "worker.txt").read_text()).is_equal_to("none")


@pytest.mark.parametrize(
    "options",
    ["pytest:workers=2", "pytest:workers=auto", "pytest:parallel_preset=small"],
    ids=["number", "auto", "preset"],
)
def test_asking_for_parallel_tests_names_the_missing_plugin(
    without_xdist: Path,
    tmp_path: Path,
    options: str,
) -> None:
    """An explicit request is never dropped in silence.

    Args:
        without_xdist: Scripts directory of an environment without the plugin.
        tmp_path: Temporary directory for the sample suite.
        options: Tool options of the run.
    """
    start = [str(without_xdist / "python"), "-m", "lintro"]
    code, text, result = _lintro_test(tmp_path, options, start)

    assert_that(code).described_as(text).is_equal_to(1)
    assert_that(result["success"]).is_false()
    assert_that(text).contains("parallel tests need the pytest-xdist plugin")
    assert_that((tmp_path / "worker.txt").exists()).is_false()


def test_tests_still_run_in_parallel_with_the_plugin(tmp_path: Path) -> None:
    """Without a setting, pytest-xdist is used where it is installed.

    Args:
        tmp_path: Temporary directory for the sample suite.
    """
    code, text, _ = _lintro_test(tmp_path, "", [sys.executable, "-m", "lintro"])

    assert_that(code).described_as(text).is_equal_to(0)
    assert_that((tmp_path / "worker.txt").read_text()).starts_with("gw")


@pytest.mark.parametrize("options", ["", "pytest:workers=0"], ids=["unset", "off"])
def test_a_missing_timeout_plugin_is_no_obstacle_either(
    without_both: Path,
    tmp_path: Path,
    options: str,
) -> None:
    """Lintro's own environment has pytest-timeout, the pytest on PATH does not.

    Args:
        without_both: Scripts directory of an environment without both plugins.
        tmp_path: Temporary directory for the sample suite.
        options: Tool options of the run.
    """
    start = [sys.executable, "-c", _OUTSIDE]
    code, text, result = _lintro_test(tmp_path, options, start, without_both)

    assert_that(code).described_as(text).is_equal_to(0)
    assert_that(result["success"]).is_true()
    assert_that(text).contains("does not load the pytest-timeout plugin")


def test_a_projects_own_timeout_option_is_not_the_plugin(
    without_both: Path,
    tmp_path: Path,
) -> None:
    """A project may define ``--timeout`` for something else.

    Args:
        without_both: Scripts directory of an environment without both plugins.
        tmp_path: Temporary directory for the sample suite.
    """
    (tmp_path / "conftest.py").write_text(
        "def pytest_addoption(parser):\n"
        "    parser.addoption('--timeout', type=int)\n",
    )
    start = [str(without_both / "python"), "-m", "lintro"]
    code, text, _ = _lintro_test(tmp_path, "", start)

    assert_that(code).described_as(text).is_equal_to(0)


def test_installed_plugins_are_found_whatever_the_project_loads(tmp_path: Path) -> None:
    """The question is what is installed, not what the settings load.

    Args:
        tmp_path: Temporary directory for the sample suite.
    """
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\naddopts = -p no:timeout --wrong\nrequired_plugins = not-there>=1\n",
    )
    start = [sys.executable, "-m", "lintro"]
    options = "pytest:required_plugins=pytest-timeout"
    code, text, result = _lintro_test(
        tmp_path,
        options,
        start,
        None,
        ("--check-plugins",),
    )

    assert_that(code).described_as(text).is_equal_to(0)
    assert_that(result["output"]).contains("Installed plugins (1)", "pytest-timeout")


def test_the_plugin_modes_describe_the_pytest_that_runs_the_tests(
    without_both: Path,
    tmp_path: Path,
) -> None:
    """Plugins that only Lintro's own environment has are not listed.

    Args:
        without_both: Scripts directory of an environment without both plugins.
        tmp_path: Temporary directory for the sample suite.
    """
    start = [sys.executable, "-c", _OUTSIDE]
    extra = ("--check-plugins",)
    options = "pytest:required_plugins=pytest-timeout"
    code, text, result = _lintro_test(tmp_path, options, start, without_both, extra)

    assert_that(code).described_as(text).is_equal_to(1)
    assert_that(result["output"]).contains("Missing plugins (1)", "pytest-timeout")


@pytest.mark.parametrize(
    ("options", "code", "said"),
    [
        ("pytest:workers=2", 1, "parallel tests need the pytest-xdist plugin"),
        ("pytest:test_timeout=10", 0, "does not load the pytest-timeout plugin"),
    ],
    ids=["workers", "timeout"],
)
def test_a_pytest_that_cannot_load_the_probe_still_names_missing_plugins(
    without_both: Path,
    tmp_path: Path,
    options: str,
    code: int,
    said: str,
) -> None:
    """A launcher with ``-E`` ignores PYTHONPATH, so Lintro's plugin is not found.

    Args:
        without_both: Scripts directory of an environment without both plugins.
        tmp_path: Temporary directory for the sample suite.
        options: Tool options of the run.
        code: Expected exit code.
        said: Expected text.
    """
    launcher = tmp_path / "bin" / "pytest"
    launcher.parent.mkdir()
    launcher.write_text(
        f"#!{without_both / 'python'} -E\nimport pytest\n"
        "raise SystemExit(pytest.main())\n",
    )
    launcher.chmod(0o755)
    start = [sys.executable, "-c", _OUTSIDE]
    actual, text, _ = _lintro_test(tmp_path, options, start, launcher.parent)

    assert_that(actual).described_as(text).is_equal_to(code)
    assert_that(text).contains(said)
