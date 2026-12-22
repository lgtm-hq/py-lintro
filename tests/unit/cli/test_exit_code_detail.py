"""``--exit-code-detail`` through the real check and format commands.

The outcome model, exit-code resolution and renderers run as shipped.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, NoReturn
from unittest.mock import Mock

import pytest
import yaml
from assertpy import assert_that
from click.testing import CliRunner, Result

from lintro.ai.hook import AIPostExecutionHook
from lintro.cli import cli
from lintro.config import config_loader
from lintro.config.config_loader import get_config
from lintro.enums.probe_failure import ProbeFailure
from lintro.models.core.tool_result import ToolResult
from lintro.models.core.tool_snapshot import ToolSnapshot
from lintro.tools.ruff.definition import RuffPlugin
from lintro.utils import module_size, tool_snapshots


def _missing(name: str, **kwargs: object) -> ToolSnapshot:
    """Report a tool whose binary is not on PATH.

    Args:
        name: Tool under inspection.
        **kwargs: Ignored probe options.

    Returns:
        Unavailable evidence.
    """
    return ToolSnapshot(
        name=name,
        available=False,
        probe_error=f"{name} not found in PATH",
        remediation_hint="Install it.",
        probe_failure=ProbeFailure.BINARY_MISSING,
    )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a project with one Dockerfile and a missing hadolint.

    Args:
        tmp_path: Isolated project directory.
        monkeypatch: Working-directory and probe control.

    Returns:
        The project root, which is also the working directory.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LINTRO_ALLOW_VERSION_LAG", raising=False)
    monkeypatch.setattr(tool_snapshots, "get_tool_snapshot", _missing)
    (tmp_path / "Dockerfile").write_text("FROM alpine:3.20\nRUN echo hi\n")
    return tmp_path


def _chk(project: Path, *args: str) -> Result:
    """Run ``lintro chk`` on hadolint only.

    Args:
        project: Project to check.
        *args: Extra ``chk`` arguments.

    Returns:
        The Click result.
    """
    return CliRunner().invoke(
        cli,
        ["chk", *args, "--tools", "hadolint", "--no-art", str(project)],
        catch_exceptions=False,
    )


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("--exit-code-detail", "--strict-missing-tools"), 3),
        (("--strict-missing-tools",), 1),
        (("--exit-code-detail",), 0),
    ],
    ids=["detail-strict", "default-strict", "detail-non-strict"],
)
def test_unavailable_tool_exit_code_follows_flag_and_policy(
    project: Path,
    args: tuple[str, ...],
    expected: int,
) -> None:
    """A strict unavailable tool is no verdict (3) only with the flag.

    Args:
        project: Project with a Dockerfile.
        args: Flags for the run.
        expected: Process exit code.
    """
    result = _chk(project, *args)

    assert_that(result.exit_code).is_equal_to(expected)


def test_config_key_enables_detail_and_flag_turns_it_off(project: Path) -> None:
    """``execution.exit_code_detail`` applies; ``--no-exit-code-detail`` wins.

    Args:
        project: Project with a Dockerfile.
    """
    (project / ".lintro-config.yaml").write_text(
        "execution:\n  exit_code_detail: true\n  strict_missing_tools: true\n",
    )

    configured = _chk(project)
    overridden = _chk(project, "--no-exit-code-detail")

    assert_that(configured.exit_code).is_equal_to(3)
    assert_that(overridden.exit_code).is_equal_to(1)
    assert_that(get_config().execution.exit_code_detail).is_true()


def test_usage_error_keeps_exit_two(project: Path) -> None:
    """A bad invocation stays Click's usage error under the detailed contract.

    Args:
        project: Project with a Dockerfile.
    """
    result = _chk(project, "--exit-code-detail", "--output-format", "nope")

    assert_that(result.exit_code).is_equal_to(2)


@pytest.mark.parametrize(
    ("args", "expected"),
    [(("--exit-code-detail",), 2), ((), 1)],
    ids=["detailed", "default"],
)
def test_lintro_config_error_exit_code(
    project: Path,
    args: tuple[str, ...],
    expected: int,
) -> None:
    """An unparsable lintro config is a bad invocation (2) under the flag.

    Args:
        project: Project with a Dockerfile.
        args: Flags for the run.
        expected: Process exit code.
    """
    (project / ".lintro-config.yaml").write_text(
        "execution:\n  max_fix_retries: 99\n",
    )

    result = _chk(project, *args)

    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(result.output).contains("max_fix_retries")


@pytest.mark.parametrize(
    ("args", "expected"),
    [(("--exit-code-detail",), 2), ((), 1)],
    ids=["detailed", "default"],
)
@pytest.mark.parametrize("tool", ["no-such-tool", "pytest"])
def test_invalid_tools_selection_is_a_usage_error(
    project: Path,
    tool: str,
    args: tuple[str, ...],
    expected: int,
) -> None:
    """A ``--tools`` value lintro rejects is the user's argument, not no verdict.

    Args:
        project: Project with a Dockerfile.
        tool: A tool name ``chk`` refuses.
        args: Flags for the run.
        expected: Process exit code.
    """
    result = CliRunner().invoke(
        cli,
        ["chk", *args, "--tools", tool, "--no-art", str(project)],
        catch_exceptions=False,
    )

    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(result.output).contains("Error:")


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ("execution:\n  exit_code_detail: true\n", 2),
        ("execution:\n  exit_code_detail: false\n", 1),
    ],
    ids=["config-detailed", "default"],
)
def test_unloadable_baseline_follows_configured_contract(
    project: Path,
    config: str,
    expected: int,
) -> None:
    """A named baseline that cannot load is a usage error under the config key.

    The config loaded before the baseline failed, so the configured contract
    applies without the flag.

    Args:
        project: Project with a Dockerfile.
        config: The ``.lintro-config.yaml`` body.
        expected: Process exit code.
    """
    (project / ".lintro-config.yaml").write_text(config)
    (project / "baseline.json").write_text("{not json")

    result = _chk(project, "--baseline", str(project / "baseline.json"))

    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(result.output).contains("Cannot load fingerprint baseline")


def _raise_provider_error(*_args: object, **_kwargs: object) -> None:
    """Stand in for an AI provider call that fails.

    Args:
        *_args: Ignored.
        **_kwargs: Ignored.

    Raises:
        RuntimeError: Always.
    """
    raise RuntimeError("provider exploded")


@pytest.mark.parametrize("chained", [False, True], ids=["standalone", "chained"])
@pytest.mark.parametrize(
    ("args", "expected"),
    [(("--exit-code-detail",), 3), ((), 1)],
    ids=["detailed", "default"],
)
def test_ai_error_does_not_lower_no_verdict(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    chained: bool,
    args: tuple[str, ...],
    expected: int,
) -> None:
    """``ai.fail_on_ai_error`` aborting a no-verdict run keeps 3 when detailed.

    Args:
        project: Project with a Dockerfile.
        monkeypatch: Replaces the AI hook's provider call.
        chained: Whether ``chk`` runs inside a command chain.
        args: Flags for the run.
        expected: Process exit code.
    """
    (project / ".lintro-config.yaml").write_text(
        "execution:\n  strict_missing_tools: true\n"
        "ai:\n  enabled: true\n  fail_on_ai_error: true\n",
    )
    monkeypatch.setattr(AIPostExecutionHook, "execute", _raise_provider_error)
    chk = ["chk", *args, "--tools", "hadolint", "--no-art", str(project)]

    result = CliRunner().invoke(cli, [*chk, ",", *chk] if chained else chk)

    assert_that(result.exit_code).is_equal_to(expected)
    assert_that(str(result.exception) + result.output).contains("provider exploded")


def test_malformed_yaml_config_is_a_usage_error_under_the_flag(project: Path) -> None:
    """A lintro config that is not YAML exits 2 with a message, not a traceback.

    Args:
        project: Project with a Dockerfile.
    """
    (project / ".lintro-config.yaml").write_text("execution: [\n")

    result = _chk(project, "--exit-code-detail")

    assert_that(result.exit_code).is_equal_to(2)
    assert_that(result.output).contains("not valid YAML")


def test_malformed_yaml_config_still_escapes_without_the_flag(project: Path) -> None:
    """Without the flag the YAML error escapes as it did before.

    Args:
        project: Project with a Dockerfile.
    """
    (project / ".lintro-config.yaml").write_text("execution: [\n")

    with pytest.raises(yaml.YAMLError):
        _chk(project)


@pytest.mark.parametrize(
    ("args", "expected"),
    [(("--exit-code-detail",), 2), ((), 1)],
    ids=["detailed", "default"],
)
def test_explain_order_reports_a_bad_tools_value_as_a_usage_error(
    project: Path,
    args: tuple[str, ...],
    expected: int,
) -> None:
    """``--explain-order`` follows the same contract for a rejected tool name.

    Args:
        project: Project with a Dockerfile.
        args: Flags for the run.
        expected: Process exit code.
    """
    result = CliRunner().invoke(
        cli,
        ["chk", *args, "--explain-order", "--tools", "pytest", str(project)],
        catch_exceptions=False,
    )

    assert_that(result.exit_code).is_equal_to(expected)


@pytest.mark.parametrize(
    ("args", "expected"),
    [(("--exit-code-detail",), 2), ((), 1)],
    ids=["detailed", "default"],
)
def test_explain_order_reports_an_invalid_config_as_a_usage_error(
    project: Path,
    args: tuple[str, ...],
    expected: int,
) -> None:
    """``--explain-order`` follows the same contract for an invalid config.

    Args:
        project: Project with a Dockerfile.
        args: Flags for the run.
        expected: Process exit code.
    """
    (project / ".lintro-config.yaml").write_text(
        "execution:\n  max_fix_retries: 99\n",
    )

    result = CliRunner().invoke(
        cli,
        ["chk", *args, "--explain-order", "--tools", "hadolint", str(project)],
        catch_exceptions=False,
    )

    assert_that(result.exit_code).is_equal_to(expected)


def _tree(root: Path) -> dict[Path, bytes]:
    """Capture every file in the format target.

    Args:
        root: Source directory.

    Returns:
        File names and exact contents.
    """
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("detail", [False, True], ids=["default", "detailed"])
@pytest.mark.parametrize("preview", [False, True], ids=["write", "dry-run"])
@pytest.mark.parametrize(
    ("case", "write_code", "preview_code"),
    [
        ("clean", 0, 0),
        ("fixable", 0, 1),
        ("remaining", 1, 1),
        ("config", 2, 2),
        ("yaml", 2, 2),
        ("selection", 2, 2),
        ("order", 2, 2),
        ("baseline", 2, 2),
        ("crash", 3, 3),
        ("timeout", 3, 3),
        ("missing", 3, 3),
    ],
)
def test_format_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    write_code: int,
    preview_code: int,
    preview: bool,
    detail: bool,
) -> None:
    """Check both format contracts and every preview's source bytes.

    Args:
        tmp_path: Isolated workspace.
        monkeypatch: Control probes and formatter failures.
        case: Formatter or invocation scenario.
        write_code: Detailed code after applying fixes.
        preview_code: Detailed code for the read-only preview.
        preview: Whether to preview the fixes.
        detail: Whether to opt into detailed exits.
    """
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n")
    monkeypatch.setenv("RUFF_CACHE_DIR", str(tmp_path / "ruff-cache"))
    root = tmp_path / "src"
    root.mkdir()
    source = root / "example.py"
    source.write_text(
        {"clean": "x = 1\n", "remaining": "import os\nx = undefined\n"}.get(
            case,
            "import os\nx = 1\n",
        ),
    )
    config = tmp_path / ".lintro-config.yaml"
    args = ["format" if preview else "fmt", "--no-art", "--yes"]
    if preview:
        args.append("--dry-run")
    if detail:
        args.append("--exit-code-detail")
    args.extend(
        ["--tools", "unknown-tool" if case in {"selection", "order"} else "ruff"],
    )
    if case == "order":
        args.append("--explain-order")
    if case == "config":
        config.write_text("execution:\n  max_fix_retries: 99\n")
    if case == "yaml":
        config.write_text("execution: [\n")
    if case == "baseline":
        args.extend(["--baseline", "absent.json"])
    if case == "missing":
        config.write_text("execution:\n  exit_code_detail: true\n")
        monkeypatch.setattr(tool_snapshots, "get_tool_snapshot", _missing)
        args.append("--strict-missing-tools")
    if case in {"crash", "timeout"}:
        failure = ToolResult(
            name="ruff",
            success=False,
            timed_out=case == "timeout",
            execution_failed=case == "crash",
            inspected_files=False,
        )
        monkeypatch.setattr(RuffPlugin, "check", Mock(return_value=failure))
        monkeypatch.setattr(RuffPlugin, "fix", Mock(return_value=failure))

    before = _tree(root)
    result = CliRunner().invoke(cli, [*args, str(root)])
    expected = preview_code if preview else write_code
    assert_that(result.exit_code).described_as(
        f"{result.exception} {result.output}",
    ).is_equal_to(expected if detail else min(expected, 1))
    if preview:
        assert_that(_tree(root)).is_equal_to(before)
    elif case == "fixable":
        assert_that(source.read_text()).is_equal_to("x = 1\n")
    if case == "yaml" and not detail:
        assert_that(result.exception).is_instance_of(yaml.YAMLError)


_COMMANDS: dict[str, tuple[str, ...]] = {
    "chk": ("chk",),
    "fmt": ("fmt", "--yes"),
    "dry-run": ("fmt", "--yes", "--dry-run"),
}


def _deny_module_reads(file: str, *args: Any, **kwargs: Any) -> Any:
    """Fail module-size reads of ``unreadable.py`` the way a mode-000 file does.

    Args:
        file: Path the module-size gate opens.
        *args: Positional ``open`` arguments.
        **kwargs: Keyword ``open`` arguments.

    Returns:
        The real file handle for every other module.

    Raises:
        PermissionError: For ``unreadable.py``.
    """
    if Path(file).name == "unreadable.py":
        raise PermissionError(13, "Permission denied", file)
    return open(file, *args, **kwargs)


def _deny_config_reads(path: Path) -> NoReturn:
    """Fail every lintro YAML read the way an unreadable file does.

    Args:
        path: Config file being loaded.

    Raises:
        PermissionError: Always.
    """
    raise PermissionError(13, "Permission denied", str(path))


@pytest.mark.parametrize("detail", [False, True], ids=["default", "detailed"])
@pytest.mark.parametrize("command", list(_COMMANDS))
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("missing-global-config", 2),
        ("unreadable-config", 2),
        ("cli-tool-option", 2),
        ("pyproject-tool-option", 2),
        ("unreadable-module", 3),
        ("oversized-module", 0),
    ],
)
def test_config_option_and_module_read_errors_follow_the_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    expected: int,
    command: str,
    detail: bool,
) -> None:
    """Bad lintro input is a usage error; an unmeasured module has no verdict.

    A missing or unreadable lintro config and an invalid lintro tool option
    exit 2 under the detailed contract, an unreadable module exits 3, and an
    oversized but readable module only warns. Without the flag each failure
    keeps the legacy 1, and no case escapes as a traceback.

    Args:
        tmp_path: Isolated workspace.
        monkeypatch: Environment and file-read control.
        case: Invalid input or module-size scenario.
        expected: Exit code under the detailed contract.
        command: ``chk``, ``fmt`` or ``fmt --dry-run``.
        detail: Whether to opt into detailed exits.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RUFF_CACHE_DIR", str(tmp_path / "ruff-cache"))
    pyproject = "[tool.ruff]\n"
    root = tmp_path / "src"
    root.mkdir()
    (root / "clean.py").write_text("x = 1\n")
    args = [*_COMMANDS[command], "--no-art", "--tools", "ruff"]
    if detail:
        args.append("--exit-code-detail")
    if case == "missing-global-config":
        monkeypatch.setenv("LINTRO_GLOBAL_CONFIG", str(tmp_path / "missing.yaml"))
    if case == "unreadable-config":
        (tmp_path / ".lintro-config.yaml").write_text("execution: {}\n")
        monkeypatch.setattr(config_loader, "_load_yaml_file", _deny_config_reads)
    if case == "cli-tool-option":
        args.extend(["--tool-options", "ruff:line_length=bad"])
    if case == "pyproject-tool-option":
        pyproject += '[tool.lintro.ruff]\nline_length = "bad"\n'
    if case == "unreadable-module":
        (root / "unreadable.py").write_text("y = 2\n")
        monkeypatch.setattr(module_size, "open", _deny_module_reads, raising=False)
    if case == "oversized-module":
        pyproject += "[tool.lintro.module_size]\nthreshold = 1\n"
        (root / "clean.py").write_text("x = 1\ny = 2\n")
    (tmp_path / "pyproject.toml").write_text(pyproject)

    result = CliRunner().invoke(cli, [*args, str(root)])

    # A clean exit carries no exception; every other exit is a SystemExit,
    # never an escaped traceback.
    assert_that(type(result.exception)).described_as(result.output).is_in(
        SystemExit,
        type(None),
    )
    assert_that(result.exit_code).described_as(result.output).is_equal_to(
        expected if detail else min(expected, 1),
    )


@pytest.mark.parametrize("detail", [False, True], ids=["default", "detailed"])
@pytest.mark.parametrize("command", list(_COMMANDS))
@pytest.mark.parametrize("source", ["tool-options", "yaml"])
@pytest.mark.parametrize(
    "error",
    [OSError, KeyError, RuntimeError, AttributeError],
    ids=lambda error: error.__name__,
)
def test_plugin_error_while_applying_options_is_a_tool_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    detail: bool,
    source: str,
    error: type[Exception],
) -> None:
    """A plugin error applying a valid option is a handled tool failure.

    Option preflight only turns validation errors into usage errors. Any
    other error from a plugin's ``set_options``, whether the option came from
    ``--tool-options`` or ``.lintro-config.yaml``, reaches the run, which
    reports that tool as failed: exit 3 under the detailed contract and the
    legacy 1 without it. It is never swallowed as success, and never an
    escaped traceback from config diagnostics or the formatting probe.

    Args:
        tmp_path: Isolated workspace.
        monkeypatch: Plugin option-application control.
        command: ``chk``, ``fmt`` or ``fmt --dry-run``.
        detail: Whether to opt into detailed exits.
        source: Where the failing option is configured.
        error: Exception the plugin raises.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RUFF_CACHE_DIR", str(tmp_path / "ruff-cache"))
    real_set_options = RuffPlugin.set_options

    def failing_set_options(self: RuffPlugin, **kwargs: Any) -> None:
        if "timeout" in kwargs:
            raise error("plugin storage unavailable")
        real_set_options(self, **kwargs)

    monkeypatch.setattr(RuffPlugin, "set_options", failing_set_options)
    root = tmp_path / "src"
    root.mkdir()
    (root / "clean.py").write_text("x = 1\n")
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n")
    args = [
        *_COMMANDS[command],
        "--no-art",
        "--tools",
        "ruff",
    ]
    if source == "yaml":
        (tmp_path / ".lintro-config.yaml").write_text(
            "tools:\n  ruff:\n    timeout: 30\n",
        )
    else:
        args.extend(["--tool-options", "ruff:timeout=30"])
    if detail:
        args.append("--exit-code-detail")

    result = CliRunner().invoke(cli, [*args, str(root)])

    assert_that(result.exception).described_as(result.output).is_instance_of(
        SystemExit,
    )
    assert_that(result.output).contains("plugin storage unavailable")
    assert_that(result.exit_code).described_as(result.output).is_equal_to(
        3 if detail else 1,
    )


@pytest.mark.parametrize("detail", [False, True], ids=["default", "detailed"])
@pytest.mark.parametrize("parallel", [False, True], ids=["sequential", "parallel"])
@pytest.mark.parametrize("source", ["tool-options", "yaml"])
@pytest.mark.parametrize(
    "error",
    [OSError, KeyError, RuntimeError, AttributeError],
    ids=lambda error: error.__name__,
)
def test_plugin_option_error_survives_the_verify_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    detail: bool,
    parallel: bool,
    source: str,
    error: type[Exception],
) -> None:
    """A tool whose options fail stays a handled failure after a rewrite.

    Black rewrites the file, so the verify pass configures Ruff again and
    its ``set_options`` raises a second time. That must become an unknown
    residual on Ruff's row, not an escaped exception: the final report is
    printed and the run exits 3 under the detailed contract, 1 without it.

    Args:
        tmp_path: Isolated workspace.
        monkeypatch: Plugin option-application control.
        detail: Whether to opt into detailed exits.
        parallel: Whether the tools run in parallel.
        source: Where the failing option is configured.
        error: Exception the plugin raises.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RUFF_CACHE_DIR", str(tmp_path / "ruff-cache"))
    real_set_options = RuffPlugin.set_options

    def failing_set_options(self: RuffPlugin, **kwargs: Any) -> None:
        if "timeout" in kwargs:
            raise error("plugin storage unavailable")
        real_set_options(self, **kwargs)

    monkeypatch.setattr(RuffPlugin, "set_options", failing_set_options)
    root = tmp_path / "src"
    root.mkdir()
    target = root / "a.py"
    target.write_text("x=1\n")
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n")
    config: dict[str, Any] = {"execution": {"parallel": parallel}}
    args = ["fmt", "--yes", "--no-art", "--tools", "ruff,black"]
    if source == "yaml":
        config["tools"] = {"ruff": {"timeout": 30}}
    else:
        args.extend(["--tool-options", "ruff:timeout=30"])
    (tmp_path / ".lintro-config.yaml").write_text(yaml.safe_dump(config))
    if detail:
        args.append("--exit-code-detail")

    result = CliRunner().invoke(cli, [*args, str(root)])

    # Black really rewrote the file, so the verify pass had to re-check Ruff.
    assert_that(target.read_text()).is_equal_to("x = 1\n")
    assert_that(result.exception).described_as(result.output).is_instance_of(
        SystemExit,
    )
    assert_that(result.output).contains("plugin storage unavailable")
    assert_that(result.output).contains("Verify pass for ruff")
    assert_that(result.exit_code).described_as(result.output).is_equal_to(
        3 if detail else 1,
    )


# Synthetic credentials, assembled at runtime so no literal looks like one.
_USER = "dummy" + "user"
_PASSWORD = "-".join(["not", "a", "real", "pass"])
_SIGNATURE = "sig" + "=" + "sample" + "key"
_SECRET_URL = (
    f"https://{_USER}:{_PASSWORD}@rules.example.test/hidden-team-path/r.yml"
    f"?{_SIGNATURE}"
)


_SECRET_PARTS = (_USER, _PASSWORD, _SIGNATURE, "hidden-team-path")


def _assert_logs_redacted(result: Result, log_dir: Path) -> None:
    """Assert no secret URL part reached the output or a run's debug log.

    Args:
        result: CLI result whose output includes stderr.
        log_dir: Base directory holding ``run-*/debug.log``.
    """
    logs = sorted(log_dir.glob("run-*/debug.log"))
    assert_that(logs).is_not_empty()
    for secret in _SECRET_PARTS:
        assert_that(result.output).does_not_contain(secret)
        for log in logs:
            assert_that(log.read_text()).does_not_contain(secret)


@pytest.mark.parametrize("debug", [False, True], ids=["default", "debug"])
def test_verify_configure_error_redacts_a_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    debug: bool,
) -> None:
    """A verify-pass configure error that echoes a signed URL stays redacted.

    The redaction covers the report, ``--debug`` stderr, and the run's
    ``debug.log``, which records debug lines even without ``--debug``.

    Args:
        tmp_path: Isolated workspace.
        monkeypatch: Verify-pass configuration control.
        debug: Whether to pass ``--debug``.
    """
    from lintro.enums.action import Action
    from lintro.utils.execution.tool_configuration import (
        configure_tool_for_execution as real_configure,
    )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RUFF_CACHE_DIR", str(tmp_path / "ruff-cache"))
    log_dir = tmp_path / ".lintro"
    monkeypatch.setenv("LINTRO_LOG_DIR", str(log_dir))

    def failing_configure(**kwargs: Any) -> Any:
        if kwargs["action"] == Action.CHECK and kwargs["tool_name"] == "ruff":
            raise AttributeError(f"cannot load rules from {_SECRET_URL}")
        return real_configure(**kwargs)

    monkeypatch.setattr(
        "lintro.utils.tool_executor.configure_tool_for_execution",
        failing_configure,
    )
    target = tmp_path / "a.py"
    target.write_text("x=1\n")
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n")

    args = [
        "fmt",
        "--yes",
        "--no-art",
        "--tools",
        "ruff,black",
        "--exit-code-detail",
        "--output-format",
        "json",
    ]
    if debug:
        args.append("--debug")

    result = CliRunner().invoke(cli, [*args, str(target)])

    assert_that(target.read_text()).is_equal_to("x = 1\n")
    assert_that(result.exit_code).described_as(result.output).is_equal_to(3)
    assert_that(result.output).contains("rules.example.test")
    _assert_logs_redacted(result, log_dir)


@pytest.mark.parametrize("debug", [False, True], ids=["default", "debug"])
def test_deferred_option_error_keeps_a_url_out_of_the_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    debug: bool,
) -> None:
    """A plugin option error deferred to the run logs only redacted text.

    Option diagnostics leave this error to Ruff's own run and log that at
    debug, so ``debug.log`` and ``--debug`` stderr must not carry the URL.

    Args:
        tmp_path: Isolated workspace.
        monkeypatch: Plugin option-application control.
        debug: Whether to pass ``--debug``.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RUFF_CACHE_DIR", str(tmp_path / "ruff-cache"))
    log_dir = tmp_path / ".lintro"
    monkeypatch.setenv("LINTRO_LOG_DIR", str(log_dir))
    real_set_options = RuffPlugin.set_options
    probed: list[bool] = []

    def failing_set_options(self: RuffPlugin, **kwargs: Any) -> None:
        # Only the option probes fail, so the run itself stays clean and
        # the assertion isolates the deferral log lines.
        if "timeout" in kwargs and not probed:
            probed.append(True)
            raise AttributeError(f"cannot load rules from {_SECRET_URL}")
        real_set_options(self, **kwargs)

    monkeypatch.setattr(RuffPlugin, "set_options", failing_set_options)
    root = tmp_path / "src"
    root.mkdir()
    (root / "clean.py").write_text("x = 1\n")
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n")
    (tmp_path / ".lintro-config.yaml").write_text(
        "tools:\n  ruff:\n    timeout: 30\n",
    )
    args = ["chk", "--no-art", "--tools", "ruff"]
    if debug:
        args.append("--debug")

    result = CliRunner().invoke(cli, [*args, str(root)])

    assert_that(probed).is_not_empty()
    _assert_logs_redacted(result, log_dir)
