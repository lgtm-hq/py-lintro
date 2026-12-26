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
    references = re.findall(r"inputs\.([\w-]+)", str(action))
    assert_that(set(references)).is_equal_to(set(action["inputs"]))
    assert_that(set(action["inputs"])).is_equal_to(
        {"message", "working-directory", "config", "allow-repo-config"},
    )
    assert_that(action["inputs"]["allow-repo-config"]["default"]).is_equal_to("false")
    assert_that(set(action["outputs"])).is_equal_to(
        {"verdict", "exit-code", "lintro-version", "lintro-source"},
    )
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
        {"uv", "bun", "uv_linux_x86_64_sha256", "bun_linux_x86_64_sha256", "lintro"},
    )
    assert_that(script).contains(
        "pin check-locks",
        "--require-hashes",
        "--only-binary :all:",
        "--frozen-lockfile --ignore-scripts",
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


@pytest.mark.parametrize(
    ("setting", "unsafe"),
    [
        (b"system\0credential.helper\nosxkeychain\0", False),
        (b"global\0credential.helper\nmanager-core\0", False),
        (b"global\0credential.helper\n!echo password\0", True),
        (b"local\0core.sshcommand\nssh -i key\0", True),
        (b"local\0remote.origin.url\nhttps://token@github.com/org/repo\0", True),
        (b"local\0remote.origin.pushurl\nhttps://x:pass@example.com/\0", True),
        (b"local\0http.https://github.com/.extraheader\nauth\0", True),
        (b"local\0remote.origin.url\nhttps://github.com/org/repo\0", False),
        (b"local\0url.https://token@github.com/.insteadof\nhttps://x/\0", True),
        (b"global\0url.https://x:y@example.com/.pushinsteadof\ngh:\0", True),
        (b"global\0url.git@github.com:.insteadof\nhttps://github.com/\0", False),
        (b"local\0core.askpass\n/tmp/askpass\0", True),
    ],
)
def test_git_config_scope(setting: bytes, unsafe: bool) -> None:
    """Distinguish plain credential helpers from sensitive Git settings."""
    assert_that(inputs.git_credentials(setting)).is_equal_to(unsafe)


@pytest.mark.parametrize("owned", [True, False])
def test_safe_diagnostics(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    owned: bool,
) -> None:
    """Workflow commands cannot escape the log or enter the job summary."""
    summary = tmp_path / "summary"
    report = tmp_path / "report"
    report.write_text(
        '{"results":[{"issues":[{"code":"type-empty","message":"::error::unsafe"},'
        '{"code":"type-empty","message":"##[error]unsafe"}]}]}',
        encoding="utf-8",
    )
    findings, reason, _ = verdict.diagnostics(report, "fallback")
    code = verdict.publish(
        1,
        tmp_path / "output",
        summary,
        findings=findings,
        reason=reason,
        owned=owned,
    )
    assert_that(code).is_equal_to(1)
    log = capsys.readouterr().out.splitlines()
    token = log[0].removeprefix("::stop-commands::")
    assert_that(token).matches("^[0-9a-f]{64}$")
    assert_that(log[-1]).is_equal_to(f"::{token}::")
    assert_that(log[1:-1]).contains(
        "[type-empty] ::error::unsafe",
        "[type-empty] ##[error]unsafe",
    )
    content = summary.read_text(encoding="utf-8")
    assert_that(content).does_not_contain("unsafe")
    assert_that("type-empty" in content).is_equal_to(owned)


@pytest.mark.parametrize("contents", [None, "{", '{"results":[]}'])
def test_log_without_report(tmp_path: Path, contents: str | None) -> None:
    """Captured output is returned only when the report cannot explain a failure."""
    report = tmp_path / "report"
    log = tmp_path / "log"
    log.write_bytes(b"ImportError: boom\xff\n")
    if contents is not None:
        report.write_text(contents, encoding="utf-8")
    assert_that(verdict.diagnostics(report, "fallback", log)).is_equal_to(
        ([], "fallback", "ImportError: boom\ufffd\n"),
    )
    report.write_text('{"results":[{}]}', encoding="utf-8")
    assert_that(verdict.diagnostics(report, "fallback", log)[2]).is_empty()


def _run_boundary(tmp_path: Path, contents: str | None) -> tuple[int, str]:
    """Run the commit-message CLI boundary on exit 1 with this report."""
    report = tmp_path / "report"
    if contents is not None:
        report.write_text(contents, encoding="utf-8")
    output = tmp_path / "outputs"
    code = verdict.main(
        ["1", str(report), "fallback", str(tmp_path / "log")],
        {
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
            "ALLOW_REPO_CONFIG": "false",
        },
    )
    return code, output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "contents",
    [
        None,
        "{",
        '{"results":[]}',
        '{"results":[{}]}',
        '{"results":[{"issues":[{"code":null,"message":"fixture"}]}]}',
        '{"results":[{"issues":[{"code":"type-empty","message":null}]}]}',
        '{"results":[{"issues":[{"code":1,"message":"fixture"}]}]}',
        '{"results":[{"issues":[{"code":"type-empty","message":["fixture"]}]}]}',
    ],
)
def test_exit_one_without_findings(tmp_path: Path, contents: str | None) -> None:
    """Exit 1 without a well-formed finding is not a commit-message verdict."""
    assert_that(_run_boundary(tmp_path, contents)).is_equal_to(
        (3, "verdict=no-verdict\nexit-code=3\n"),
    )


def test_exit_one_with_findings(tmp_path: Path) -> None:
    """A reported finding keeps the findings verdict at the CLI boundary."""
    contents = '{"results":[{"issues":[{"code":"type-empty","message":"fixture"}]}]}'
    assert_that(_run_boundary(tmp_path, contents)).is_equal_to(
        (1, "verdict=findings\nexit-code=1\n"),
    )


@pytest.mark.parametrize("findings", [None, []])
def test_publish_findings_are_optional(
    tmp_path: Path,
    findings: list[tuple[str, str]] | None,
) -> None:
    """A caller may publish findings that it does not list."""
    output = tmp_path / "outputs"
    code = verdict.publish(1, output, tmp_path / "summary", findings=findings)
    assert_that(code).is_equal_to(1)
    assert_that(output.read_text(encoding="utf-8")).is_equal_to(
        "verdict=findings\nexit-code=1\n",
    )


@pytest.mark.parametrize("name", ["head\n", "head\r", "he\nad"])
def test_newline_path_refused(
    environment: dict[str, str],
    tmp_path: Path,
    name: str,
) -> None:
    """The shell could not carry such a path, or its parent, unchanged."""
    (tmp_path / name).mkdir()
    (tmp_path / name / "own.js").touch()
    (tmp_path / "linked.js").symlink_to(tmp_path / name / "own.js")
    (tmp_path / "linked").symlink_to(tmp_path / name)
    environment["ALLOW_REPO_CONFIG"] = "true"
    for config in (f"{name}/own.js", "linked.js"):
        environment["CHECK_CONFIG"] = config
        with pytest.raises(ValueError, match="newline"):
            inputs.validate(environment)
    environment["CHECK_CONFIG"] = ""
    for directory in (name, "linked"):
        environment["CHECK_DIRECTORY"] = directory
        with pytest.raises(ValueError, match="newline"):
            inputs.validate(environment)
