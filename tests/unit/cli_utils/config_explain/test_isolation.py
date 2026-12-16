"""``lintro config explain`` leaks no credential and writes no file (#3677).

Each test runs the real CLI in a child process with its own project, home and
temporary directories, so stderr, log lines and every file written are seen
exactly as a user would see them.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs this repository's own CLI
import sys
from pathlib import Path

import pytest
from assertpy import assert_that

# Synthetic credentials, assembled at runtime so no literal looks like one.
_USER = "dummy" + "user"
_PASSWORD = "-".join(["not", "a", "real", "pass"])
_SIGNATURE = "sig" + "=" + "abc" + "123"
SECRET_URL = f"https://{_USER}:{_PASSWORD}@rules.example.test/hidden-team-path/rules.yml?{_SIGNATURE}"
SECRET_PARTS = (_USER, _PASSWORD, _SIGNATURE, "/hidden-team-path/")


def _explain(
    root: Path,
    *args: str,
    files: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Run ``lintro config explain`` in an isolated child process.

    Args:
        root: Empty directory holding the project, home and temp directories.
        *args: Explain arguments.
        files: Project files.

    Returns:
        The finished process.
    """
    project = root / "project"
    for name, text in files.items():
        target = project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    for name in ("home", "tmp"):
        (root / name).mkdir(exist_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("XDG_", "LINTRO_", "SEMGREP_"))
    }
    env.update(
        {
            "HOME": str(root / "home"),
            "TMPDIR": str(root / "tmp"),
            "LINTRO_GLOBAL_CONFIG": "off",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    return subprocess.run(  # nosec B603 - fixed argv, shell=False
        [sys.executable, "-m", "lintro", "config", "explain", *args],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )


def _tree(root: Path) -> set[str]:
    """List every file and directory under a root.

    Args:
        root: Directory to walk.

    Returns:
        Relative paths.
    """
    return {str(path.relative_to(root)) for path in root.rglob("*")}


@pytest.mark.parametrize(
    ("tool", "args", "files"),
    [
        pytest.param("ruff", (), {"app.py": "VALUE = 1\n"}, id="ruff"),
        pytest.param("semgrep", (), {"app.py": "VALUE = 1\n"}, id="semgrep"),
        pytest.param(
            "prettier",
            (),
            {
                ".lintro-config.yaml": "defaults:\n  prettier:\n    printWidth: 70\n",
                "guide.md": "# Guide\n",
            },
            id="prettier-generated-config",
        ),
    ],
)
def test_explain_writes_no_file(
    tmp_path: Path,
    tool: str,
    args: tuple[str, ...],
    files: dict[str, str],
) -> None:
    """Nothing appears in the project, home or temp directory.

    Args:
        tmp_path: Isolated root.
        tool: Tool to explain.
        args: Further explain arguments.
        files: Project files.
    """
    _explain(tmp_path, "--help", files=files)
    before = _tree(tmp_path)

    result = _explain(tmp_path, tool, "--output", "json", *args, files={})

    document = json.loads(result.stdout)
    assert_that(result.returncode).is_equal_to(0)
    assert_that(document["command"]["status"]).is_equal_to("resolved")
    assert_that(sorted(_tree(tmp_path) - before)).is_empty()


@pytest.mark.parametrize("output", ["text", "json"])
@pytest.mark.parametrize(
    ("tool", "args", "files", "exit_code"),
    [
        pytest.param(
            "semgrep",
            ("--tool-options", f"semgrep:max_target_bytes={SECRET_URL}"),
            {"app.py": "VALUE = 1\n"},
            0,
            id="rejected-option-in-command-detail",
        ),
        pytest.param(
            "semgrep",
            (),
            {
                "app.py": "VALUE = 1\n",
                "pyproject.toml": f'[tool.lintro.semgrep.extra]\nurl = "{SECRET_URL}"\n',
            },
            0,
            id="nested-option-value",
        ),
        pytest.param(
            "semgrep",
            (),
            {
                "app.py": "VALUE = 1\n",
                ".lintro-config.yaml": (
                    f"tools:\n  semgrep:\n    rule_packs: ['{SECRET_URL}']\n"
                ),
            },
            1,
            id="invalid-pack-in-error",
        ),
    ],
)
def test_credentials_never_reach_any_output(
    tmp_path: Path,
    tool: str,
    args: tuple[str, ...],
    files: dict[str, str],
    exit_code: int,
    output: str,
) -> None:
    """Userinfo, path and query of a URL appear on neither stdout nor stderr.

    Args:
        tmp_path: Isolated root.
        tool: Tool to explain.
        args: Further explain arguments.
        files: Project files.
        exit_code: Expected exit status.
        output: Output format.
    """
    result = _explain(tmp_path, tool, "--output", output, *args, files=files)

    shown = result.stdout + result.stderr
    assert_that(result.returncode).is_equal_to(exit_code)
    assert_that(shown).contains("rules.example.test")
    # One item per call: assertpy's multi-item does_not_contain does not fail
    # on a long string that contains them.
    for part in SECRET_PARTS:
        assert_that(shown).does_not_contain(part)
