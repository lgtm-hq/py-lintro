"""Tests for the scripts that run ./actions/check in py-lintro's CI (#3666)."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - fixed script argv in isolated tests
import sys
from pathlib import Path

import pytest
from assertpy import assert_that

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "ci"

# Records its argv, writes the report where lintro would and exits as told.
_DOCKER = """
import json, os, signal, sys
from pathlib import Path

with Path(os.environ['DOCKER_LOG']).open('a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
for arg in sys.argv:
    if arg.startswith('--output='):
        Path(arg.removeprefix('--output=')).write_text(
            json.dumps({'results': [{'issues': [{'file': '/code/a/b.py'}]}]}))
if sys.argv[1] == 'run' and os.environ.get('KILL_SHIM'):
    os.kill(os.getppid(), signal.SIGTERM)
sys.exit(int(os.environ.get('DOCKER_EXIT', '0')))
"""


def _docker(tmp_path: Path) -> dict[str, str]:
    """Install the docker stub.

    Args:
        tmp_path: Pytest-provided temporary directory.

    Returns:
        dict[str, str]: Environment that resolves ``docker`` to the stub.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(f"#!{sys.executable}\n{_DOCKER}")
    docker.chmod(0o755)
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "DOCKER_LOG": str(tmp_path / "docker.log"),
        "DOGFOOD_IMAGE": "offline:3666",
        "DOGFOOD_EXIT_FILE": str(tmp_path / "exit"),
    }


def _run(
    script: str,
    *args: str,
    cwd: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Run one script from scripts/ci.

    Args:
        script: File name.
        *args: Script arguments.
        cwd: Working directory.
        env: Complete environment.

    Returns:
        subprocess.CompletedProcess[str]: The completed run.
    """
    return subprocess.run(  # nosec B603 - fixed local script, shell=False
        [str(_SCRIPTS / script), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "script",
    ["dogfood-lintro-shim.sh", "dogfood-lint-setup.sh", "dogfood-lint-verdict.sh"],
)
def test_dogfood_lint_scripts_have_help(tmp_path: Path, script: str) -> None:
    """Each script explains itself without any environment."""
    result = _run(script, "--help", cwd=tmp_path, env={"PATH": "/usr/bin:/bin"})

    assert_that(result.returncode).is_equal_to(0)
    assert_that(result.stdout).contains("Usage:")


@pytest.mark.parametrize("code", [0, 1, 3])
def test_shim_runs_the_image_and_keeps_its_exit_code(
    tmp_path: Path,
    code: int,
) -> None:
    """The shim passes lintro's arguments through and reports paths on the host."""
    env = {**_docker(tmp_path), "DOCKER_EXIT": str(code)}
    env["DOGFOOD_MYPY_CACHE"] = str(tmp_path / "mypy")
    out = tmp_path / "out"
    out.mkdir()
    report = out / "report.json"
    arguments = ["chk", "--exit-code-detail", f"--output={report}", "--", "."]

    result = _run("dogfood-lintro-shim.sh", *arguments, cwd=tmp_path, env=env)

    assert_that(result.returncode).is_equal_to(code)
    assert_that((tmp_path / "exit").read_text().strip()).is_equal_to(str(code))
    argv = json.loads((tmp_path / "docker.log").read_text())
    assert_that(argv[argv.index("offline:3666") + 1 :]).is_equal_to(arguments)
    assert_that(argv).contains(
        f"{tmp_path}:/code",
        f"{out}:{out}",
        f"{tmp_path / 'mypy'}:/lintro-cache/mypy",
        # lintro writes the AI review's JSON report only when it sees this.
        "GITHUB_ACTIONS=true",
        "LINTRO_AUTO_INSTALL_DEPS=1",
    )
    issue = json.loads(report.read_text())["results"][0]["issues"][0]
    assert_that(issue["file"]).is_equal_to(f"{tmp_path}/a/b.py")


def test_shim_records_a_sigterm_as_143(tmp_path: Path) -> None:
    """Runner loss stays recognisable although the action says no-verdict."""
    env = {**_docker(tmp_path), "KILL_SHIM": "1"}

    result = _run(
        "dogfood-lintro-shim.sh",
        "chk",
        f"--output={tmp_path / 'report.json'}",
        cwd=tmp_path,
        env=env,
    )

    assert_that(result.returncode).is_equal_to(143)
    assert_that((tmp_path / "exit").read_text().strip()).is_equal_to("143")


def test_setup_puts_the_shim_on_path_as_lintro(tmp_path: Path) -> None:
    """The action's ``bare`` runtime finds the shim under the name ``lintro``."""
    env = _docker(tmp_path)
    env.update(
        RUNNER_TEMP=str(tmp_path / "temp"),
        GITHUB_PATH=str(tmp_path / "path"),
        GITHUB_ENV=str(tmp_path / "env"),
        USE_MYPY_CACHE="true",
    )

    result = _run("dogfood-lint-setup.sh", cwd=tmp_path, env=env)

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    lintro = Path((tmp_path / "path").read_text().strip()) / "lintro"
    assert_that(os.access(lintro, os.X_OK)).is_true()
    assert_that(json.loads((tmp_path / "docker.log").read_text())).is_equal_to(
        ["pull", "offline:3666"],
    )
    exported = (tmp_path / "env").read_text().splitlines()
    assert_that(exported).contains(
        f"DOGFOOD_EXIT_FILE={tmp_path}/temp/dogfood-lint.exit",
        f"DOGFOOD_MYPY_CACHE={tmp_path}/temp/lintro-mypy-cache",
    )


def _verdict(tmp_path: Path, raw: str | None, **env: str) -> dict[str, str]:
    """Run the verdict mapping.

    Args:
        tmp_path: Pytest-provided temporary directory.
        raw: Content of the shim's exit file, or None when lintro never ran.
        **env: Step environment.

    Returns:
        dict[str, str]: The step outputs.
    """
    exit_file = tmp_path / "exit"
    if raw is not None:
        exit_file.write_text(f"{raw}\n")
    output = tmp_path / "outputs"
    output.touch()
    result = _run(
        "dogfood-lint-verdict.sh",
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "DOGFOOD_EXIT_FILE": str(exit_file),
            "GITHUB_OUTPUT": str(output),
            **env,
        },
    )
    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


@pytest.mark.parametrize(
    ("verdict", "raw", "status", "exit_code"),
    [
        ("pass", "0", "passed", "0"),
        ("findings", "1", "failed", "1"),
        ("usage-error", "2", "failed", "2"),
        ("no-verdict", "3", "failed", "3"),
        # A crash before the report exits 1, which must not read as findings.
        ("no-verdict", "1", "failed", "3"),
        ("no-verdict", "137", "failed", "137"),
        ("no-verdict", "143", "failed", "143"),
        # The step was killed before the action could publish a verdict.
        ("", "143", "failed", "143"),
    ],
)
def test_verdict_maps_to_the_outputs_the_gate_reads(
    tmp_path: Path,
    verdict: str,
    raw: str,
    status: str,
    exit_code: str,
) -> None:
    """Every verdict but pass is a failure, and runner loss keeps its code."""
    outputs = _verdict(tmp_path, raw, VERDICT=verdict)

    assert_that(outputs).is_equal_to({"status": status, "exit-code": exit_code})


@pytest.mark.parametrize(("verdict", "raw"), [("", None), ("no-verdict", None)])
def test_no_lint_run_publishes_no_verdict(
    tmp_path: Path,
    verdict: str,
    raw: str | None,
) -> None:
    """Without a lintro run there is nothing for the gate to read (#2296)."""
    assert_that(_verdict(tmp_path, raw, VERDICT=verdict)).is_empty()


def test_job_failing_after_a_passing_lint_reports_failed(tmp_path: Path) -> None:
    """A failed hardening recheck cannot leave a passing verdict behind."""
    outputs = _verdict(tmp_path, "0", VERDICT="pass", JOB_STATUS="failure")

    assert_that(outputs).is_equal_to({"status": "failed", "exit-code": "1"})


def test_nothing_to_lint_passes(tmp_path: Path) -> None:
    """A deletion-only change set passes without running lintro."""
    outputs = _verdict(tmp_path, None, LINT_MODE="empty")

    assert_that(outputs).is_equal_to({"status": "passed", "exit-code": "0"})


def test_timed_out_tool_is_classified_from_the_report(tmp_path: Path) -> None:
    """The timeout evidence the gate absorbs on comes from this run's report."""
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            {
                "summary": {"total_issues": 0},
                "results": [
                    {
                        "tool": "mypy",
                        "success": False,
                        "issues_count": 0,
                        "output": "mypy execution timed out (120.0s limit exceeded)",
                    },
                ],
            },
        ),
    )

    outputs = _verdict(tmp_path, "3", VERDICT="no-verdict", REPORT=str(report))

    assert_that(outputs).contains_entry({"timeout-flake": "true"})
    assert_that(outputs).contains_entry({"timed-out-tools": "mypy"})
