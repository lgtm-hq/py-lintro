"""Check installed Lintro entry points in the full Python profile."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - exercise the installed console script
from pathlib import Path
from typing import Any

from assertpy import assert_that


def tool_result(output: str, *, tool: str, status: str) -> dict[str, Any]:
    """Require a single named result with the expected execution status.

    Args:
        output: JSON from the installed CLI.
        tool: Tool expected to inspect the file.
        status: Expected status for this fixture.

    Returns:
        The validated tool result.
    """
    results = json.loads(output)["results"]
    assert_that(results).described_as(f"Expected one {tool} result").is_length(1)
    result: dict[str, Any] = results[0]
    assert_that(result["tool"]).is_equal_to(tool)
    assert_that(result["status"]).is_equal_to(status)
    return result


def assert_installed_python_tools(*, executable: Path, workdir: Path) -> None:
    """Check Ruff formatting and run both linters on clean and broken files.

    Args:
        executable: Installed Lintro entry point beside the promised tools.
        workdir: New scratch directory outside the source tree.
    """
    workdir.mkdir()
    home = workdir / "home"
    home.mkdir()
    # Stop Lintro and its tools from finding configuration above the scratch directory.
    (workdir / ".lintro-config.yaml").write_text("{}\n", encoding="utf-8")
    (workdir / "pyproject.toml").write_text(
        '[tool.ruff.lint]\nselect = ["F821"]\n'
        '[tool.pydoclint]\nstyle = "google"\narg-type-hints-in-docstring = false\n',
        encoding="utf-8",
    )
    sample = workdir / "sample.py"
    env = {
        "PATH": str(executable.parent),
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "CI": "true",
    }
    if os.name == "nt":
        env.update(
            SYSTEMROOT=os.environ["SYSTEMROOT"],
            USERPROFILE=str(home),
            TEMP=str(home),
            TMP=str(home),
        )

    def run(tool: str, action: str, source: str, *, exit_code: int) -> dict[str, Any]:
        """Run the installed command with only its own tools on PATH.

        Args:
            tool: The installed tool to exercise.
            action: Check or format command.
            source: Contents of the disposable file.
            exit_code: Expected process exit code.

        Returns:
            The tool's report for the sample.

        Raises:
            AssertionError: If the command fails or its report is invalid.
        """
        sample.write_text(source, encoding="utf-8")
        process = subprocess.run(  # nosec B603 - fixed arguments and test installation
            [
                str(executable),
                action,
                "--tools",
                tool,
                "--yes",
                "--output-format",
                "json",
                sample.name,
            ],
            cwd=workdir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        details = f"{tool} {action} stdout: {process.stdout}\nstderr: {process.stderr}"
        assert_that(process.returncode).described_as(details).is_equal_to(exit_code)
        try:
            return tool_result(
                process.stdout,
                tool=tool,
                status="failed" if exit_code else "ok",
            )
        except json.JSONDecodeError as exc:
            raise AssertionError(f"Invalid JSON from {executable} {details}") from exc

    def check(tool: str, clean: str, broken: str, code: str) -> None:
        """Prove the installed tool examines line one of the sample.

        Args:
            tool: Tool to run on both examples.
            clean: Example without violations.
            broken: Example with a known violation.
            code: Expected diagnostic on the broken example.
        """
        control = run(tool, "chk", clean, exit_code=0)
        assert_that(control["issues_count"]).is_zero()
        report = run(tool, "chk", broken, exit_code=1)
        assert_that(report).described_as(f"Failed {tool} report").contains_key("issues")
        findings = [
            ((workdir / issue["file"]).resolve(), issue["line"], issue["code"])
            for issue in report["issues"]
        ]
        assert_that(findings).contains((sample.resolve(), 1, code))
        assert_that(sample.read_text(encoding="utf-8")).is_equal_to(broken)

    clean = "ANSWER = 42\n"
    check("ruff", clean, "ANSWER = unknown_name\n", "F821")
    run("ruff", "fmt", "ANSWER=42\n", exit_code=0)
    assert_that(sample.read_text(encoding="utf-8")).is_equal_to(clean)

    documented = '''def square(number: int) -> int:
    """Return a square.

    Args:
        number: The value.

    Returns:
        int: The square.
    """
    return number * number
'''
    check(
        "pydoclint",
        documented,
        documented.replace("number: The value.", "other: The value."),
        "DOC103",
    )
