"""``lintro config explain`` leaks no credential, runs no tool, writes no file.

Each test runs the real CLI in a child process with its own project, home and
temporary directories, so stderr, log lines and every file written are seen
exactly as a user would see them. An audit hook in the child records every
process it starts (#3677).
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs this repository's own CLI
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from assertpy import assert_that

# Synthetic credentials, assembled at runtime so no literal looks like one.
_USER = "dummy" + "user"
_PASSWORD = "-".join(["not", "a", "real", "pass"])
_SIGNATURE = "sig" + "=" + "sample" + "key"
_PATH = "/hidden-team-path/rules.yml"
SECRET_URL = f"https://{_USER}:{_PASSWORD}@rules.example.test{_PATH}?{_SIGNATURE}"
IPV6_URL = f"https://[2001:db8::1]{_PATH}?{_SIGNATURE}"
PAREN_URL = f"https://rules.example.test/foo(bar){_PATH}?{_SIGNATURE}"
APOSTROPHE_URL = f"https://rules.example.test/o'neil{_PATH}?{_SIGNATURE}"
SECRET_PARTS = (_USER, _PASSWORD, _SIGNATURE, "hidden-team-path")
_SPAWNED = "SPAWNED "

# Runs the CLI with an audit hook that records every process start.
_CHILD = """
import json, sys
spawned = []
EVENTS = {
    "subprocess.Popen", "os.posix_spawn", "os.system", "os.exec", "os.spawn",
    "os.remove", "os.rename",
}
sys.addaudithook(lambda e, a: spawned.append([e, repr(a[:2])]) if e in EVENTS else None)
from lintro.cli import cli
code = 0
try:
    cli.main(args=sys.argv[1:], prog_name="lintro")
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else 1
print("SPAWNED " + json.dumps(spawned), file=sys.stderr)
sys.exit(code)
"""


@dataclass(frozen=True)
class Child:
    """What the child process printed and started.

    Attributes:
        returncode: Exit status.
        stdout: Standard output.
        stderr: Standard error, without the audit line.
        spawned: Every process start the audit hook saw.
    """

    returncode: int
    stdout: str
    stderr: str
    spawned: list[list[str]]


def _explain(root: Path, *args: str, files: dict[str, str]) -> Child:
    """Run ``lintro config explain`` in an isolated, audited child process.

    Args:
        root: Empty directory holding the project, home and temp directories.
        *args: Explain arguments.
        files: Project files.

    Returns:
        The child's output and process starts.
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
    result = subprocess.run(  # nosec B603 - fixed argv, shell=False
        [sys.executable, "-c", _CHILD, "config", "explain", *args],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    lines = result.stderr.splitlines()
    audit = [line for line in lines if line.startswith(_SPAWNED)]
    return Child(
        returncode=result.returncode,
        stdout=result.stdout,
        stderr="\n".join(line for line in lines if not line.startswith(_SPAWNED)),
        spawned=json.loads(audit[-1][len(_SPAWNED) :]) if audit else [["no audit"]],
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
    ("tool", "files", "note"),
    [
        pytest.param("ruff", {"app.py": "VALUE = 1\n"}, None, id="ruff"),
        pytest.param(
            "ruff",
            {
                ".lintro-config.yaml": "execution:\n  enabled_tools: [ruff, black]\n",
                "app.py": "VALUE = 1\n",
            },
            "The Ruff/Black formatting decision is unconfirmed",
            id="ruff-with-black-cold-cache",
        ),
        pytest.param("semgrep", {"app.py": "VALUE = 1\n"}, None, id="semgrep"),
        pytest.param(
            "prettier",
            {
                ".lintro-config.yaml": "defaults:\n  prettier:\n    printWidth: 70\n",
                "guide.md": "# Guide\n",
            },
            None,
            id="prettier-generated-config",
        ),
    ],
)
def test_explain_runs_no_tool_and_writes_no_file(
    tmp_path: Path,
    tool: str,
    files: dict[str, str],
    note: str | None,
) -> None:
    """No process starts and nothing appears in the project, home or temp dir.

    Args:
        tmp_path: Isolated root.
        tool: Tool to explain.
        files: Project files.
        note: A note the report must carry, if any.
    """
    _explain(tmp_path, "--help", files=files)
    before = _tree(tmp_path)

    child = _explain(tmp_path, tool, "--output", "json", files={})

    document = json.loads(child.stdout)
    assert_that(child.returncode).is_equal_to(0)
    assert_that(child.spawned).is_empty()
    assert_that(document["command"]["status"]).is_equal_to("resolved")
    assert_that(sorted(_tree(tmp_path) - before)).is_empty()
    if note is not None:
        assert_that(" ".join(document["command"]["notes"])).contains(note)


@pytest.mark.parametrize("output", ["text", "json"])
@pytest.mark.parametrize(
    ("args", "files", "exit_code", "host"),
    [
        pytest.param(
            ("--tool-options", f"semgrep:max_target_bytes={SECRET_URL}"),
            {},
            0,
            "rules.example.test",
            id="rejected-option-in-command-detail",
        ),
        pytest.param(
            ("--tool-options", f"semgrep:max_target_bytes={IPV6_URL}"),
            {},
            0,
            "[2001:db8::1]",
            id="ipv6-host",
        ),
        pytest.param(
            (),
            {
                ".lintro-config.yaml": f"tools:\n  semgrep:\n    rule_packs: ['{PAREN_URL}']\n",
            },
            1,
            "rules.example.test",
            id="parentheses-in-path",
        ),
        pytest.param(
            (),
            {"pyproject.toml": f'[tool.lintro.semgrep.extra]\nurl = "{SECRET_URL}"\n'},
            0,
            "rules.example.test",
            id="nested-option-value",
        ),
        pytest.param(
            (),
            {"pyproject.toml": f'[tool.lintro.semgrep.extra]\n"{SECRET_URL}" = true\n'},
            0,
            "rules.example.test",
            id="nested-option-key",
        ),
        pytest.param(
            (),
            {
                ".lintro-config.yaml": f"tools:\n  semgrep:\n    rule_packs: ['{SECRET_URL}']\n",
            },
            1,
            "rules.example.test",
            id="invalid-pack-in-error",
        ),
    ],
)
def test_credentials_never_reach_any_output(
    tmp_path: Path,
    args: tuple[str, ...],
    files: dict[str, str],
    exit_code: int,
    host: str,
    output: str,
) -> None:
    """Userinfo, path and query of a URL appear on neither stdout nor stderr.

    Args:
        tmp_path: Isolated root.
        args: Further explain arguments.
        files: Project files besides ``app.py``.
        exit_code: Expected exit status.
        host: The host the shortened URL keeps.
        output: Output format.
    """
    child = _explain(
        tmp_path,
        "semgrep",
        "--output",
        output,
        *args,
        files={"app.py": "VALUE = 1\n", **files},
    )

    shown = child.stdout + child.stderr
    assert_that(child.returncode).is_equal_to(exit_code)
    assert_that(shown).contains(host)
    # One item per call (#3770): a multi-item does_not_contain does not fail
    # on a long string.
    for part in SECRET_PARTS:
        assert_that(shown).does_not_contain(part)


@pytest.mark.parametrize("output", ["text", "json"])
@pytest.mark.parametrize(
    "url",
    [
        pytest.param(SECRET_URL, id="userinfo"),
        pytest.param(APOSTROPHE_URL, id="apostrophe-in-path"),
    ],
)
def test_generated_config_with_a_url_is_redacted_and_flagged(
    tmp_path: Path,
    url: str,
    output: str,
) -> None:
    """A URL in generated content is shortened, and the report says so.

    Args:
        tmp_path: Isolated root.
        url: The URL in ``defaults.prettier``.
        output: Output format.
    """
    child = _explain(
        tmp_path,
        "prettier",
        "--path",
        "guide.md",
        "--output",
        output,
        files={
            ".lintro-config.yaml": (
                f'defaults:\n  prettier:\n    plugins: ["{url}"]\n'
            ),
            "guide.md": "# Guide\n",
        },
    )

    shown = child.stdout + child.stderr
    for part in SECRET_PARTS:
        assert_that(shown).does_not_contain(part)
    if output == "json":
        generated = json.loads(child.stdout)["native_config"]["generated"]
        assert_that(generated["redacted"]).is_true()
        assert_that(generated["content"]).contains("https://rules.example.test/…")
    else:
        assert_that(child.stdout).contains("cannot be replayed as shown")


def test_planning_keeps_a_corrupt_snapshot_cache(tmp_path: Path) -> None:
    """A malformed cache is a miss for planning; the file is left as it was.

    Args:
        tmp_path: Isolated root.
    """
    corrupt = "{bad"
    files = {
        ".lintro-config.yaml": "execution:\n  enabled_tools: [ruff, black]\n",
        ".lintro-cache/tool-snapshots.json": corrupt,
        "app.py": "VALUE = 1\n",
    }

    child = _explain(
        tmp_path,
        "ruff",
        "--path",
        "app.py",
        "--output",
        "json",
        files=files,
    )

    cache = tmp_path / "project" / ".lintro-cache" / "tool-snapshots.json"
    assert_that(child.returncode).is_equal_to(0)
    assert_that(child.spawned).is_empty()
    assert_that(cache.read_text(encoding="utf-8")).is_equal_to(corrupt)
