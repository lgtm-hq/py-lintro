"""Unit tests for the pip-audit plugin.

The plugin invokes the real ``pip-audit`` binary, which queries live
vulnerability databases. All tests here mock ``_run_subprocess_result`` so the
behavior is deterministic and network-independent.
"""

from __future__ import annotations

import json
from pathlib import Path
from subprocess import (
    TimeoutExpired,
)  # nosec B404 - subprocess is used to drive the tool/CLI under test; invocations use shell=False
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.config.lintro_config import LintroConfig
from lintro.enums.tool_type import ToolType
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.pip_audit.pip_audit_issue import PipAuditIssue
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.pip_audit.definition import (
    PIP_AUDIT_DEFAULT_TIMEOUT,
    PipAuditPlugin,
    _build_targets,
    _target_source,
)

_CLEAN_OUTPUT = json.dumps({"dependencies": [], "fixes": []})
_VULN_OUTPUT = json.dumps(
    {
        "dependencies": [
            {
                "name": "jinja2",
                "version": "2.4.1",
                "vulns": [
                    {
                        "id": "PYSEC-2019-217",
                        "fix_versions": ["2.11.3"],
                        "aliases": ["CVE-2019-10906"],
                        "description": "Sandbox escape.",
                    },
                ],
            },
        ],
        "fixes": [],
    },
)


def _proc(*, success: bool, stdout: str = "") -> SubprocessResult:
    """Build a SubprocessResult for mocking ``_run_subprocess_result``.

    Args:
        success: Whether the subprocess succeeded (return code 0).
        stdout: Captured standard output (the JSON report stream).

    Returns:
        SubprocessResult with the JSON payload on stdout.
    """
    return SubprocessResult(
        returncode=0 if success else 1,
        stdout=stdout,
        stderr="",
        output=stdout,
    )


@pytest.fixture
def pip_audit_plugin() -> PipAuditPlugin:
    """Provide a PipAuditPlugin instance for testing.

    Returns:
        A PipAuditPlugin instance.
    """
    return PipAuditPlugin()


def test_definition_name(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify the tool name.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    assert_that(pip_audit_plugin.definition.name).is_equal_to("pip_audit")


def test_definition_can_fix(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify the tool cannot fix issues.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    assert_that(pip_audit_plugin.definition.can_fix).is_false()


def test_definition_tool_type(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify the tool type is SECURITY.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    assert_that(pip_audit_plugin.definition.tool_type).is_equal_to(ToolType.SECURITY)


def test_definition_file_patterns(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify the file patterns cover requirements and project manifests.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    patterns = pip_audit_plugin.definition.file_patterns
    assert_that(patterns).contains("requirements*.txt", "pyproject.toml", "setup.py")


def test_definition_timeout(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify the default timeout.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    assert_that(pip_audit_plugin.definition.default_timeout).is_equal_to(
        PIP_AUDIT_DEFAULT_TIMEOUT,
    )


def test_doc_url(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify doc_url resolves to an OSV advisory page.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    url = pip_audit_plugin.doc_url("PYSEC-2019-217")
    assert_that(url).is_not_none().contains("osv.dev").contains("PYSEC-2019-217")


def test_doc_url_empty_code(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify doc_url returns None for an empty code.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    assert_that(pip_audit_plugin.doc_url("")).is_none()


def test_set_options_timeout(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify timeout option can be set.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    pip_audit_plugin.set_options(timeout=180)
    assert_that(pip_audit_plugin.options.get("timeout")).is_equal_to(180)


def test_set_options_negative_timeout(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify a negative timeout raises ValueError.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    with pytest.raises(ValueError, match="non-negative"):
        pip_audit_plugin.set_options(timeout=-1)


def test_set_options_non_numeric_timeout(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify a non-numeric timeout raises ValueError.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    with pytest.raises(ValueError, match="must be a number"):
        pip_audit_plugin.set_options(timeout="invalid")


def test_set_options_ignore_vulns_accepts_a_list_or_a_pipe_string(
    pip_audit_plugin: PipAuditPlugin,
) -> None:
    """``[tool.lintro.pip_audit] ignore_vulns`` and ``--tool-options`` both work."""
    pip_audit_plugin.set_options(ignore_vulns=["CVE-2026-59951", "GHSA-84m7-p3x7-pcfv"])
    assert_that(pip_audit_plugin.options["ignore_vulns"]).is_equal_to(
        ["CVE-2026-59951", "GHSA-84m7-p3x7-pcfv"],
    )
    pip_audit_plugin.set_options(
        ignore_vulns="PYSEC-2019-217| CVE-2019-10906 |PYSEC-2019-217",
    )
    assert_that(pip_audit_plugin.options["ignore_vulns"]).is_equal_to(
        ["PYSEC-2019-217", "CVE-2019-10906"],
    )
    pip_audit_plugin.set_options(ignore_vulns=None)
    assert_that(pip_audit_plugin.options["ignore_vulns"]).is_instance_of(
        list,
    ).is_empty()


def test_set_options_ignore_vulns_refuses_a_malformed_id(
    pip_audit_plugin: PipAuditPlugin,
) -> None:
    """Only advisory ids reach the command line."""
    for bad in (["cve-2026-1"], "GHSA-84m7 p3x7", ["CVE-1;rm"], [42]):
        with pytest.raises(ValueError, match="not an advisory id"):
            pip_audit_plugin.set_options(ignore_vulns=bad)


def test_build_command_carries_each_ignored_vuln(
    pip_audit_plugin: PipAuditPlugin,
) -> None:
    """Every ignored id becomes one ``--ignore-vuln`` pair, after the fixed flags."""
    assert_that(pip_audit_plugin._build_command()).does_not_contain("--ignore-vuln")
    pip_audit_plugin.set_options(ignore_vulns=["CVE-2026-59951", "GHSA-84m7-p3x7-pcfv"])
    command = pip_audit_plugin._build_command()
    assert_that(command[:6]).is_equal_to(
        ["pip-audit", "--strict", "--format", "json", "--progress-spinner", "off"],
    )
    assert_that(command[6:]).is_equal_to(
        ["--ignore-vuln", "CVE-2026-59951", "--ignore-vuln", "GHSA-84m7-p3x7-pcfv"],
    )


def test_fix_raises_not_implemented(pip_audit_plugin: PipAuditPlugin) -> None:
    """Verify fix raises NotImplementedError.

    Args:
        pip_audit_plugin: The plugin instance.
    """
    with pytest.raises(NotImplementedError) as exc_info:
        pip_audit_plugin.fix(["requirements.txt"], {})
    assert_that(str(exc_info.value)).contains("cannot automatically fix")


def test_build_targets_groups_requirements_and_projects(tmp_path: Path) -> None:
    """Requirements files map to ``-r`` and project files to their directory."""
    req = tmp_path / "requirements.txt"
    req.write_text("jinja2==2.4.1\n")
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text("[project]\nname='x'\n")
    setup = tmp_path / "setup.py"
    setup.write_text("from setuptools import setup\n")

    targets = _build_targets([str(req), str(pyproject), str(setup)])

    # One requirements target plus a single de-duplicated project directory.
    assert_that(targets).contains(["-r", str(req)])
    project_targets = [t for t in targets if t[:1] != ["-r"]]
    assert_that(project_targets).is_length(1)
    assert_that(_target_source(project_targets[0])).is_equal_to(str(tmp_path))


def test_build_targets_skips_package_internal_setup_py(tmp_path: Path) -> None:
    """A ``setup.py`` module inside a package is not treated as a manifest.

    A source module coincidentally named ``setup.py`` (its directory has an
    ``__init__.py``) must not become a pip-audit project target — pip-audit
    would reject its directory with "couldn't find a supported project file".
    """
    pkg = tmp_path / "commands"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "setup.py").write_text('"""lintro setup command."""\n')

    targets = _build_targets([str(pkg / "setup.py")])

    assert_that(targets).is_empty()


def test_build_targets_keeps_root_setup_py(tmp_path: Path) -> None:
    """A packaging ``setup.py`` at a non-package project root is still audited."""
    setup = tmp_path / "setup.py"
    setup.write_text("from setuptools import setup\n")

    targets = _build_targets([str(setup)])

    assert_that(targets).is_length(1)
    assert_that(_target_source(targets[0])).is_equal_to(str(tmp_path))


def test_check_no_vulnerabilities(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """Check returns success when no vulnerabilities are found.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    req = tmp_path / "requirements.txt"
    req.write_text("packaging==25.0\n")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            return_value=_proc(success=True, stdout=_CLEAN_OUTPUT),
        ):
            result = pip_audit_plugin.check([str(req)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_check_audits_requirements_directory_layout(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """Files in a ``requirements/`` directory are audited via ``-r``.

    lintro's shared discovery matches basenames only, so ``requirements/
    base.txt`` (filename ``base.txt``) is not found by the ``requirements*.txt``
    glob. The plugin collects them separately and passes each to pip-audit.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    reqs = tmp_path / "requirements"
    reqs.mkdir()
    (reqs / "base.txt").write_text("packaging==25.0\n")
    (reqs / "prod.txt").write_text("-r base.txt\n")

    captured: list[list[str]] = []

    def _capture(cmd: list[str], **kwargs: object) -> SubprocessResult:
        captured.append(cmd)
        return _proc(success=True, stdout=_CLEAN_OUTPUT)

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            side_effect=_capture,
        ):
            result = pip_audit_plugin.check([str(tmp_path)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    audited = {cmd[-1] for cmd in captured}
    assert_that(audited).contains(str((reqs / "base.txt").resolve()))
    assert_that(audited).contains(str((reqs / "prod.txt").resolve()))


def test_check_requirements_directory_respects_version_skip(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """A version-check failure still short-circuits the requirements-dir path.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    reqs = tmp_path / "requirements"
    reqs.mkdir()
    (reqs / "base.txt").write_text("packaging==25.0\n")

    skip_result = ToolResult(
        name="pip_audit",
        success=True,
        output="pip-audit not installed",
        issues_count=0,
        skipped=True,
        skip_reason="not installed",
        inspected_files=False,
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=skip_result,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
        ) as mock_run:
            result = pip_audit_plugin.check([str(tmp_path)], {})

    assert_that(result.skipped).is_true()
    assert_that(mock_run.called).is_false()


def test_check_with_vulnerabilities(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """Check returns issues when vulnerabilities are found.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    req = tmp_path / "requirements.txt"
    req.write_text("jinja2==2.4.1\n")

    # pip-audit exits non-zero when it finds vulnerabilities.
    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            return_value=_proc(success=False, stdout=_VULN_OUTPUT),
        ):
            result = pip_audit_plugin.check([str(req)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.issues).is_not_none()
    first = result.issues[0]
    assert isinstance(first, PipAuditIssue)
    assert_that(first.vuln_id).is_equal_to("PYSEC-2019-217")


def test_check_unparseable_output_fails_closed(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """Non-empty, unparseable stdout is treated as a failed (non-clean) scan.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    req = tmp_path / "requirements.txt"
    req.write_text("jinja2==2.4.1\n")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            return_value=_proc(success=False, stdout="fatal: boom"),
        ):
            result = pip_audit_plugin.check([str(req)], {})

    assert_that(result.success).is_false()
    assert_that(result.parse_failures_count).is_equal_to(1)


def test_check_timeout(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """Check handles a subprocess timeout gracefully.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    req = tmp_path / "requirements.txt"
    req.write_text("jinja2==2.4.1\n")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            side_effect=TimeoutExpired(cmd=["pip-audit"], timeout=120),
        ):
            result = pip_audit_plugin.check([str(req)], {})

    assert_that(result.success).is_false()
    assert_that(result.output).is_not_none().contains("timed out")


def test_check_empty_stdout_on_success_fails_closed(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """Exit 0 with no JSON report is a failure, not a clean pass.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    req = tmp_path / "requirements.txt"
    req.write_text("packaging==25.0\n")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            return_value=_proc(success=True, stdout=""),
        ):
            result = pip_audit_plugin.check([str(req)], {})

    assert_that(result.success).is_false()
    assert_that(result.parse_failures_count).is_equal_to(1)


def test_check_runs_from_requirements_directory(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """The audit runs with cwd at the requirements file's directory.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    sub = tmp_path / "svc"
    sub.mkdir()
    req = sub / "requirements.txt"
    req.write_text("packaging==25.0\n")

    seen_cwd: list[str | None] = []

    def _capture(cmd: list[str], **kwargs: object) -> SubprocessResult:
        seen_cwd.append(kwargs.get("cwd"))  # type: ignore[arg-type]
        return _proc(success=True, stdout=_CLEAN_OUTPUT)

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            side_effect=_capture,
        ):
            pip_audit_plugin.check([str(req)], {})

    assert_that(seen_cwd).is_length(1)
    assert_that(str(seen_cwd[0])).is_equal_to(str(sub.resolve()))


def test_check_schema_invalid_payload_fails_closed(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """Exit 0 with JSON lacking a ``dependencies`` list is not a clean pass.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    req = tmp_path / "requirements.txt"
    req.write_text("packaging==25.0\n")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            return_value=_proc(success=True, stdout=json.dumps({"dependencies": {}})),
        ):
            result = pip_audit_plugin.check([str(req)], {})

    assert_that(result.success).is_false()
    assert_that(result.parse_failures_count).is_equal_to(1)


def test_check_timeout_preserves_earlier_findings(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """A later target timing out must not discard earlier vulnerabilities.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    first = tmp_path / "a"
    first.mkdir()
    (first / "requirements.txt").write_text("jinja2==2.4.1\n")
    second = tmp_path / "b"
    second.mkdir()
    (second / "requirements.txt").write_text("packaging==25.0\n")

    calls: list[SubprocessResult | TimeoutExpired] = [
        _proc(success=False, stdout=_VULN_OUTPUT),
        TimeoutExpired(cmd=["pip-audit"], timeout=120),
    ]

    def _side_effect(cmd: list[str], **kwargs: object) -> SubprocessResult:
        result = calls.pop(0)
        if isinstance(result, TimeoutExpired):
            raise result
        return result

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            side_effect=_side_effect,
        ):
            result = pip_audit_plugin.check(
                [
                    str(first / "requirements.txt"),
                    str(second / "requirements.txt"),
                ],
                {},
            )

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.output).is_not_none().contains("timed out")


def test_check_timeout_continues_to_remaining_targets(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """An early target timing out must not skip auditing later targets.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    first = tmp_path / "a"
    first.mkdir()
    (first / "requirements.txt").write_text("packaging==25.0\n")
    second = tmp_path / "b"
    second.mkdir()
    (second / "requirements.txt").write_text("jinja2==2.4.1\n")

    calls: list[SubprocessResult | TimeoutExpired] = [
        TimeoutExpired(cmd=["pip-audit"], timeout=120),
        _proc(success=False, stdout=_VULN_OUTPUT),
    ]

    def _side_effect(cmd: list[str], **kwargs: object) -> SubprocessResult:
        result = calls.pop(0)
        if isinstance(result, TimeoutExpired):
            raise result
        return result

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            pip_audit_plugin,
            "_run_subprocess_result",
            side_effect=_side_effect,
        ):
            result = pip_audit_plugin.check(
                [
                    str(first / "requirements.txt"),
                    str(second / "requirements.txt"),
                ],
                {},
            )

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.output).is_not_none().contains("timed out")
    assert_that(result.output).is_not_none().contains(str(first / "requirements.txt"))


def test_a_declined_setup_py_is_not_reported_as_matched_nothing(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """Discovery matched a file; pip-audit declined it. That is not "no files".

    The only way to reach the empty-targets return is a matched file that
    ``_build_targets`` dropped — the ``setup.py`` inside an importable
    package. An empty discovery set never gets here, because ``prepare``
    returns its own no-files result first. Stamping ``no_files`` on this
    branch would print the "no files matched" note for a run where the user's
    path matched fine and pip-audit made a decision about it.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    pkg = tmp_path / "commands"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "setup.py").write_text('"""lintro setup command."""\n')

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        # Mocked like every other test in this module, even though the
        # declined branch returns before the audit loop: if that branch ever
        # regresses, this must fail on the assertion rather than shell out to
        # the real pip-audit binary and wait on the network.
        with patch.object(pip_audit_plugin, "_run_subprocess_result") as run:
            result = pip_audit_plugin.check([str(pkg / "setup.py")], {})

    run.assert_not_called()
    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.no_files).is_false()
    assert_that(result.output).is_not_none().contains("among the matched paths")


_H = "--hash=sha256:" + "0" * 64
_PINNED = f"# header\npackaging==25.0 \\\n    {_H} \\\n    {_H}\n    # via x\n"


def _run_check(
    plugin: PipAuditPlugin,
    requirements: Path,
    root: Path,
) -> tuple[list[list[str]], list[str], ToolResult]:
    """Run ``check`` on one file with pip-audit mocked.

    Args:
        plugin: The plugin instance.
        requirements: File to audit.
        root: Directory of the loaded config file.

    Returns:
        The commands run, what each ``-r`` file held, and the result.
    """
    commands: list[list[str]] = []
    audited: list[str] = []

    def _capture(cmd: list[str], **kwargs: object) -> SubprocessResult:
        commands.append(cmd)
        audited.append(Path(cmd[cmd.index("-r") + 1]).read_text(encoding="utf-8"))
        return _proc(success=True, stdout=_CLEAN_OUTPUT)

    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch(
            "lintro.tools.pip_audit.definition.get_config",
            return_value=LintroConfig(config_path=str(root / ".lintro-config.yaml")),
        ),
        patch.object(plugin, "_run_subprocess_result", side_effect=_capture),
    ):
        result = plugin.check([str(requirements)], {})
    return commands, audited, result


def test_check_audits_only_the_parsed_pins_of_a_listed_lock(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """pip-audit gets a copy of the pins, never the listed file.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    req = tmp_path / "requirements-lock.txt"
    req.write_text(f"# via /home/jos\u00e9\n{_PINNED}", encoding="utf-8")
    pip_audit_plugin.set_options(no_resolve_files=["requirements-lock.txt"])

    commands, audited, _ = _run_check(pip_audit_plugin, req, tmp_path)

    assert_that(commands[0]).contains("--disable-pip")
    assert_that(commands[0]).does_not_contain(str(req.resolve()))
    assert_that(audited).is_equal_to([f"packaging==25.0 {_H} {_H}\n"])


@pytest.mark.parametrize(
    "text",
    [
        f"{_PINNED}-r hidden.txt\n",
        f"{_PINNED}--index-url https://example.invalid/simple\n",
        f'{_PINNED}other==1.0 {_H} "-r" hidden.txt\n',
        f"{_PINNED}other==1.0 {_H} \\-r hidden.txt\n",
        f"# coding: utf-7\nother==1.0 {_H}+AAoALQ-r hidden.txt\n",
        f"other==1.0 {_H} # note \\\nhidden==1.0 {_H}\n",
        f"other==1.0 {_H} \\\n# note\n",
        f"other==1.0 ; sys_platform == 'win32' {_H}\n",
        f"other>=1.0 {_H}\n",
        "other==1.0\n",
        f"other==1.0 \\\nhidden==1.0 {_H}\n",
        f"other==1.0 {_H} \\\n",
        "# nothing pinned\n",
        f"# a\r# b\n# coding: utf-7\nother==1.0 {_H}\n",
        f"# a\x0c# coding: utf-7\nother==1.0 {_H}\n",
        f"# a\u2028other==1.0 {_H}\nother==1.0 {_H}\n",
        f"# one\n# two\n# coding: utf-7\nother==1.0 {_H}\n",
    ],
    ids=[
        "include",
        "index-option",
        "quoted-option",
        "escaped-option",
        "coding-cookie",
        "inline-comment-backslash",
        "comment-after-continuation",
        "marker",
        "unpinned",
        "unhashed",
        "pin-as-continuation",
        "truncated",
        "empty",
        "bare-carriage-return",
        "form-feed",
        "unicode-line-separator",
        "late-coding-cookie",
    ],
)
def test_check_refuses_a_listed_lock_it_cannot_fully_read(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
    text: str,
) -> None:
    """Anything but comments and hashed pins fails the audit without running.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
        text: Contents that must not be audited without resolution.
    """
    req = tmp_path / "requirements-lock.txt"
    req.write_bytes(text.encode("utf-8"))
    pip_audit_plugin.set_options(no_resolve_files="requirements-lock.txt")

    commands, _, result = _run_check(pip_audit_plugin, req, tmp_path)

    assert_that(commands).is_empty()
    assert_that(result.success).is_false()
    assert_that(result.output).contains("did not audit")


@pytest.mark.parametrize("case", ["unlisted", "nested-same-name", "symlinked-entry"])
def test_check_resolves_every_file_but_the_listed_one(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
    case: str,
) -> None:
    """Only the named file under the config directory skips resolution.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
        case: How the audited file differs from the listed one.
    """
    target = tmp_path / "requirements-other.txt"
    if case == "nested-same-name":
        (tmp_path / "svc").mkdir()
        target = tmp_path / "svc" / "requirements-lock.txt"
    target.write_text(_PINNED)
    if case == "symlinked-entry":
        (tmp_path / "requirements-lock.txt").symlink_to(target)
    pip_audit_plugin.set_options(no_resolve_files=["requirements-lock.txt"])

    commands, _, _ = _run_check(pip_audit_plugin, target, tmp_path)

    assert_that(commands[0]).does_not_contain("--disable-pip")


@pytest.mark.parametrize(
    "value",
    [3, [""], [1], ["/abs/requirements.txt"], ["../requirements.txt"]],
    ids=["int", "blank", "not-str", "absolute", "traversal"],
)
def test_set_options_no_resolve_files_refuses_other_values(
    pip_audit_plugin: PipAuditPlugin,
    value: object,
) -> None:
    """Only relative paths inside the project are accepted.

    Args:
        pip_audit_plugin: The plugin instance.
        value: Rejected option value.
    """
    with pytest.raises(ValueError, match="no_resolve_files"):
        pip_audit_plugin.set_options(no_resolve_files=value)


def test_check_audits_a_listed_lock_with_crlf_line_endings(
    pip_audit_plugin: PipAuditPlugin,
    tmp_path: Path,
) -> None:
    """A Windows checkout of a pinned lock is still audited.

    Args:
        pip_audit_plugin: The plugin instance.
        tmp_path: Temporary directory path.
    """
    req = tmp_path / "requirements-lock.txt"
    req.write_bytes(_PINNED.replace("\n", "\r\n").encode("utf-8"))
    pip_audit_plugin.set_options(no_resolve_files=["requirements-lock.txt"])

    _, audited, _ = _run_check(pip_audit_plugin, req, tmp_path)

    assert_that(audited).is_equal_to([f"packaging==25.0 {_H} {_H}\n"])
