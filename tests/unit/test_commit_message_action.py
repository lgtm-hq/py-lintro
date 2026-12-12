"""Contracts for the public single-message action."""

import re
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that

from actions._lib import inputs, runtime, verdict

ACTION = runtime.MANIFEST.parent / "commit-message"


def test_action_contract() -> None:
    """Inputs cross the shell boundary only as environment values."""
    action = yaml.safe_load((ACTION / "action.yml").read_text(encoding="utf-8"))
    assert_that(set(action["inputs"])).is_equal_to(
        {"message", "working-directory", "config", "allow-repo-config"},
    )
    assert_that(action["inputs"]["allow-repo-config"]["default"]).is_equal_to("false")
    assert_that(set(action["outputs"])).is_equal_to({"verdict", "exit-code"})
    assert_that(action["runs"]["using"]).is_equal_to("composite")
    for step in action["runs"]["steps"]:
        command = step["run"]
        assert_that(command).does_not_contain("${{ inputs")
        match = re.fullmatch(r'bash "\$GITHUB_ACTION_PATH/([\w-]+\.sh)"', command)
        assert_that(match).is_not_none()
        assert_that((ACTION / command.split("/")[-1].strip('"')).is_file()).is_true()


def test_runtime_sources() -> None:
    """The isolated reader supplies every install pin."""
    script = (ACTION / "check.sh").read_text(encoding="utf-8")
    assert_that(script).contains('python3 -I "$lib/runtime.py" "$1"')
    assert_that(set(re.findall(r"\$\(pin ([^)]*)\)", script))).is_equal_to(
        {"uv", "bun", "lintro", "@commitlint/cli", "@commitlint/config-conventional"},
    )
    for source in ACTION.glob("*.sh"):
        contents = source.read_text(encoding="utf-8")
        assert_that(contents).does_not_contain("latest")
        assert_that(re.search(r"\d+\.\d+\.\d+", contents)).is_none()


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    """Start with an empty workspace, as for a title without checkout."""
    return {
        "GITHUB_WORKSPACE": str(tmp_path),
        "CHECK_DIRECTORY": ".",
        "CHECK_CONFIG": "",
        "ALLOW_REPO_CONFIG": "false",
    }


@pytest.mark.parametrize(
    "name",
    [
        "GH_TOKEN",
        "OPENAI_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "MY_PAT",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    ],
)
def test_visible_credentials(environment: dict[str, str], name: str) -> None:
    """Credentials block repository code even without an explicit file."""
    environment[name] = "present"
    inputs.validate(environment)
    environment["ALLOW_REPO_CONFIG"] = "true"
    with pytest.raises(ValueError, match="credentials"):
        inputs.validate(environment)


def test_config_opt_in(environment: dict[str, str], tmp_path: Path) -> None:
    """Validate custom paths relative to the selected project."""
    project = tmp_path / "sub"
    project.mkdir()
    environment.update(CHECK_DIRECTORY="sub", CHECK_CONFIG="custom.js")
    with pytest.raises(ValueError, match="requires"):
        inputs.validate(environment)
    environment["ALLOW_REPO_CONFIG"] = "true"
    with pytest.raises(FileNotFoundError):
        inputs.validate(environment)
    (project / "custom.js").touch()
    inputs.validate(environment)
    (project / "escape").symlink_to(tmp_path)
    for path in ("../", "escape", str(project)):
        with pytest.raises(ValueError):
            inputs.relative_path(project, path)


@pytest.mark.parametrize(
    ("code", "expected", "status"),
    [
        (0, "pass", 0),
        (1, "findings", 1),
        (2, "usage-error", 2),
        (3, "no-verdict", 3),
        (127, "no-verdict", 3),
    ],
)
def test_publish(tmp_path: Path, code: int, expected: str, status: int) -> None:
    """A missing executable cannot accidentally report success."""
    output = tmp_path / "outputs"
    summary = tmp_path / "summary"
    verdict.publish(code, output, summary)
    assert_that(output.read_text(encoding="utf-8")).is_equal_to(
        f"verdict={expected}\nexit-code={status}\n",
    )
    assert_that(summary.read_text(encoding="utf-8")).contains(expected, str(status))
