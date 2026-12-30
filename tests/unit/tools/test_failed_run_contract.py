"""Registry-wide contract: failed or unusable reports cannot imply a clean run.

Patch the stdlib process boundary so discovery, command building, parsing and
ToolResult construction still run. Strict expected failures are a burn-down
list: remove an entry when its linked defect is fixed.
"""

from __future__ import annotations

import io
import json
import re
import subprocess  # nosec B404 - process results only; no real subprocesses
from pathlib import Path
from typing import NamedTuple
from unittest.mock import MagicMock

import pytest
from _pytest.mark.structures import ParameterSet
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.plugins.registry import ToolRegistry
from lintro.tools.markdownlint.read_only import FINISHED

# Explicit coverage makes a new registration require a harness decision.
CASE1_TOOLS = frozenset(
    {
        "actionlint",
        "astro-check",
        "bandit",
        "black",
        "buf",
        "cargo_audit",
        "cargo_deny",
        "checkov",
        "clippy",
        "commitlint",
        "cppcheck",
        "dotenv_linter",
        "gitleaks",
        "golangci_lint",
        "hadolint",
        "html_validate",
        "import-linter",
        "markdownlint",
        "mypy",
        "osv_scanner",
        "oxfmt",
        "oxlint",
        "pip_audit",
        "prettier",
        "pydoclint",
        "pylint",
        "pytest",
        "ruff",
        "rustfmt",
        "semgrep",
        "shellcheck",
        "shfmt",
        "spectral",
        "sqlfluff",
        "stylelint",
        "svelte-check",
        "taplo",
        "trivy",
        "trufflehog",
        "tsc",
        "typos",
        "vale",
        "vue-tsc",
        "yamllint",
    },
)
CASE1_EXCLUSIONS = {
    "idiom-review": "Disabled by default; its AI review has no subprocess check path.",
}

# Each pair is (null primary container, legitimate empty primary container).
JSON_REPORTS: dict[str, tuple[str, str]] = {
    "bandit": ('{"results": null, "errors": []}', '{"results": [], "errors": []}'),
    "cargo_audit": (
        '{"vulnerabilities": {"found": false, "count": 0, "list": null}}',
        '{"vulnerabilities": {"found": false, "count": 0, "list": []}}',
    ),
    "checkov": (
        '{"results": {"failed_checks": null}}',
        '{"results": {"failed_checks": []}}',
    ),
    "golangci_lint": ('{"Issues": null}', '{"Issues": []}'),
    "html_validate": ("null", "[]"),
    "osv_scanner": ('{"results": null}', '{"results": []}'),
    "oxlint": ('{"diagnostics": null}', '{"diagnostics": []}'),
    "pip_audit": ('{"dependencies": null}', '{"dependencies": []}'),
    "pylint": (
        '{"messages": null, "statistics": {}}',
        '{"messages": [], "statistics": {}}',
    ),
    "ruff": ("null", "[]"),
    "semgrep": ('{"results": null, "errors": []}', '{"results": [], "errors": []}'),
    "shellcheck": ('{"comments": null}', '{"comments": []}'),
    "spectral": ("null", "[]"),
    "sqlfluff": ("null", "[]"),
    "stylelint": ("null", "[]"),
    "trivy": (
        '{"SchemaVersion": 2, "Results": null}',
        '{"SchemaVersion": 2, "Results": []}',
    ),
    "vale": ("null", "{}"),
}

NO_JSON_REPORT: dict[str, str] = {
    "actionlint": "Text output.",
    "astro-check": "Text output.",
    "black": "Text output.",
    "buf": "JSON Lines diagnostics; no primary container.",
    "cargo_deny": "JSON Lines diagnostics; no primary container.",
    "clippy": "Cargo JSON Lines messages; no primary container.",
    "commitlint": "Text output.",
    "cppcheck": "XML output.",
    "dotenv_linter": "Text output.",
    "gitleaks": "JSON report is read from a file, not stdout.",
    "hadolint": "Default check uses tty text output.",
    "idiom-review": "No subprocess report; disabled AI review.",
    "import-linter": "Text output.",
    "markdownlint": "Text output.",
    "mypy": "Text output.",
    "oxfmt": "Text output.",
    "prettier": "Text output.",
    "pydoclint": "Text output.",
    "pytest": "Text output; optional JSON report is a file artifact.",
    "rustfmt": "Text diff output.",
    "shfmt": "Text diff output.",
    "svelte-check": "Machine-readable text output, not JSON.",
    "taplo": "Text output.",
    "trufflehog": "JSON Lines findings; no primary container.",
    "tsc": "Text output.",
    "typos": "JSON Lines findings; no primary container.",
    "vue-tsc": "Text output.",
    "yamllint": "Parsable text output, not JSON.",
}

# Empty stdout is the default clean output for tools without an envelope.
CLEAN_OUTPUTS = {name: reports[1] for name, reports in JSON_REPORTS.items()} | {
    "gitleaks": "[]",
    "semgrep": '{"results": [], "errors": [], "paths": {"scanned": ["test.py"]}}',
    # Stylelint's clean report names each linted file; ``[]`` means its own
    # ignore configuration excluded every file, a no-files run (#3393).
    "stylelint": '[{"source":"a.css","warnings":[]}]',
    # SQLFluff's clean report holds a record for the linted file; ``[]``
    # means ``.sqlfluffignore`` excluded it, a no-files run (#3388).
    "sqlfluff": '[{"filepath":"a.sql","violations":[]}]',
    # Every completed astro check prints its result summary; a zero exit
    # without one checked nothing, a failed run (#3630).
    "astro-check": "Result (1 file): \n- 0 errors\n- 0 warnings\n- 0 hints\n",
    # A check that ran to its end says so (#3974).
    "markdownlint": FINISHED,
}
CLEAN_SUCCESS_EXCLUSIONS: dict[str, str] = {}


class KnownFailOpen(NamedTuple):
    """A measured defect's issue reference and narrowly expected exception."""

    reason: str
    raises: type[Exception] = AssertionError


# Measured from the unmarked first run.
# Keep exit-code variants separate so a fix cannot hide behind another variant.
KNOWN_FAIL_OPEN: dict[tuple[str, str], KnownFailOpen] = {}

_CARGO_PROJECT = {
    "Cargo.toml": '[package]\nname = "contract"\nversion = "0.1.0"\n',
    "src/main.rs": "fn main() {}\n",
    "Cargo.lock": "version = 3\n",
}
PROJECT_LAYOUTS = {
    "actionlint": {".github/workflows/ci.yml": "name: CI\non: push\njobs: {}\n"},
    "cargo_audit": _CARGO_PROJECT,
    "cargo_deny": _CARGO_PROJECT,
    "clippy": _CARGO_PROJECT,
    "golangci_lint": {
        "go.mod": "module example.com/contract\n\ngo 1.22\n",
        "main.go": "package main\nfunc main() {}\n",
    },
    "import-linter": {
        "pyproject.toml": '[tool.importlinter]\nroot_package = "contract"\n',
        "contract/__init__.py": "",
    },
    "osv_scanner": {"requirements.txt": "requests==2.32.0\n"},
    "pip_audit": {"requirements.txt": "requests==2.32.0\n"},
    "trivy": {"requirements.txt": "requests==2.32.0\n"},
    "pytest": {"test_a.py": "def test_example():\n    assert True\n"},
    "rustfmt": _CARGO_PROJECT,
    "spectral": {
        ".spectral.yaml": "extends: spectral:oas\n",
        "api.yaml": "openapi: 3.0.0\ninfo: {title: Contract, version: '1'}\npaths: {}\n",
    },
}


def _failed_run_param(
    tool_name: str,
    case: str,
    returncode: int,
    stdout: str,
) -> ParameterSet:
    """Attach a strict expected failure only to a measured defective pair.

    Args:
        tool_name: Registered plugin name.
        case: Failure shape and exit-code variant.
        returncode: Simulated process exit code.
        stdout: Simulated report or error output.

    Returns:
        A pytest parameter with a stable, readable id.
    """
    defect = KNOWN_FAIL_OPEN.get((tool_name, case))
    marks: list[pytest.MarkDecorator] = []
    if defect:
        marks.append(
            pytest.mark.xfail(
                strict=True,
                reason=defect.reason,
                raises=defect.raises,
            ),
        )
    return pytest.param(
        tool_name,
        case,
        returncode,
        stdout,
        marks=marks,
        id=f"{tool_name}-{case}",
    )


FAILED_RUNS = (
    [
        _failed_run_param(name, "case1", 1, "error: invalid configuration\n")
        for name in sorted(CASE1_TOOLS)
    ]
    + [
        _failed_run_param(name, f"case2-rc{rc}", rc, reports[0])
        for name, reports in JSON_REPORTS.items()
        for rc in (0, 1)
    ]
    + [_failed_run_param("cargo_audit", f"case2-blank-rc{rc}", rc, "") for rc in (0, 1)]
)


def _fallback_layout(tool_name: str, patterns: list[str]) -> dict[str, str]:
    """Derive a concrete filename only from an unambiguous file pattern.

    Args:
        tool_name: Plugin needing a project layout.
        patterns: The plugin's declared discovery patterns.

    Returns:
        A minimal project with one discoverable file.
    """
    if not patterns:
        pytest.fail(f"{tool_name}: add an explicit PROJECT_LAYOUTS entry (no patterns)")
    pattern = patterns[0]
    while pattern.startswith("**/"):
        pattern = pattern.removeprefix("**/")
    if pattern.count("*") > 1 or any(char in pattern for char in "?[]"):
        pytest.fail(
            f"{tool_name}: add an explicit PROJECT_LAYOUTS entry for {pattern!r}",
        )
    return {pattern.replace("*", "contract"): "\n"}


def _run_tool(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tool_name: str,
    returncode: int,
    stdout: str,
) -> tuple[ToolResult, list[list[str]]]:
    """Run the actual plugin against real files and a fake stdlib process.

    Args:
        monkeypatch: Fixture restoring process patches and working directory.
        tmp_path: Isolated project directory.
        tool_name: Registered plugin to instantiate with fresh option state.
        returncode: Exit code for both buffered and streaming process paths.
        stdout: Output for both process paths.

    Returns:
        The plugin's observable check result and every process argv.
    """
    plugin = type(ToolRegistry.get(tool_name))()
    layout = PROJECT_LAYOUTS.get(tool_name)
    if layout is None:
        layout = _fallback_layout(tool_name, plugin.definition.file_patterns)
    for relative_path, content in layout.items():
        target = tmp_path / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    commands: list[list[str]] = []

    def record(args: list[str]) -> None:
        """Record argv and emulate tools that write their report to a file.

        Args:
            args: Command assembled by the real plugin.
        """
        commands.append(list(args))
        if tool_name == "gitleaks" and "--report-path" in args:
            report_path = Path(args[args.index("--report-path") + 1])
            report_path.write_text(stdout, encoding="utf-8")

    def completed(
        args: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str | bytes]:
        """Return the requested process result without launching a tool.

        Args:
            args: Command assembled by the real plugin.
            **kwargs: Subprocess settings, including text mode and check.

        Returns:
            A completed process with the requested exit code and output.

        Raises:
            subprocess.CalledProcessError: If check is true and the exit is nonzero.
        """
        record(args)
        if tool_name == "black" and args[1:6] == [
            "check",
            "--select",
            "E501",
            "--output-format",
            "json",
        ]:
            # Black's text report and its optional Ruff JSON report are
            # independent subprocesses; this harness varies Black's verdict.
            # Supplement failures are covered in black/test_execution.py.
            return subprocess.CompletedProcess[str | bytes](args, 0, "[]", "")
        text_mode = kwargs.get("text", kwargs.get("universal_newlines", False))
        output = stdout if text_mode else stdout.encode("utf-8")
        stderr = "" if text_mode else b""
        if kwargs.get("check") and returncode != 0:
            raise subprocess.CalledProcessError(
                returncode,
                args,
                output=output,
                stderr=stderr,
            )
        return subprocess.CompletedProcess[str | bytes](
            args,
            returncode,
            output,
            stderr,
        )

    def popen(args: list[str], **kwargs: object) -> MagicMock:
        """Give every streaming invocation an independent process and stream.

        Args:
            args: Command assembled by the real plugin.
            **kwargs: Subprocess settings, including text mode.

        Returns:
            A fresh process with unread output and the requested exit code.
        """
        record(args)
        text_mode = kwargs.get("text", kwargs.get("universal_newlines", False))
        process = MagicMock()
        process.stdout = (
            io.StringIO(stdout) if text_mode else io.BytesIO(stdout.encode())
        )
        process.stderr = io.StringIO("") if text_mode else io.BytesIO(b"")
        process.returncode = returncode
        process.wait.return_value = returncode
        process.poll.return_value = returncode
        process.communicate.return_value = (
            (stdout, "") if text_mode else (stdout.encode(), b"")
        )
        process.__enter__.return_value = process
        return process

    monkeypatch.setattr("subprocess.run", completed)
    monkeypatch.setattr("subprocess.Popen", MagicMock(side_effect=popen))
    monkeypatch.setattr("shutil.which", MagicMock(return_value="/mock/bin/tool"))
    for gate in (
        "lintro.plugins.execution_preparation.verify_tool_version",
        "lintro.plugins.base.verify_tool_version",
        "lintro.tools.osv_scanner.definition.verify_tool_version",
        "lintro.tools.trivy.definition.verify_tool_version",
    ):
        monkeypatch.setattr(gate, MagicMock(return_value=None))
    return plugin.check([str(tmp_path)], {}), commands


def _assert_tool_ran(
    tool_name: str,
    result: ToolResult,
    commands: list[list[str]],
) -> None:
    """Require discovered targets and an actual check invocation without a skip.

    Args:
        tool_name: Plugin under test, for actionable diagnostics.
        result: Observable plugin result.
        commands: All argv recorded at the stdlib process boundary.
    """
    if result.no_files:
        pytest.fail(f"{tool_name}: harness did not discover targets: {result.output}")
    # Harness preconditions must fail even for a known fail-open parameter.
    try:
        assert_that(
            any(
                not {"--version", "-V", "version"}.intersection(argv)
                for argv in commands
            ),
        ).described_as(f"{tool_name}: no check command ran: {commands}").is_true()
        assert_that(result.skipped).described_as(f"{tool_name}: {result}").is_false()
    except AssertionError as exc:
        pytest.fail(str(exc))


def test_registry_has_explicit_failed_run_coverage() -> None:
    """Require a subprocess coverage decision and a JSON decision for every tool."""
    registered = set(ToolRegistry.get_all())
    assert_that(registered).is_not_empty()
    assert_that(CASE1_TOOLS & CASE1_EXCLUSIONS.keys()).is_empty()
    assert_that(CASE1_TOOLS | CASE1_EXCLUSIONS.keys()).is_equal_to(registered)
    assert_that(JSON_REPORTS.keys() & NO_JSON_REPORT.keys()).is_empty()
    assert_that(JSON_REPORTS.keys() | NO_JSON_REPORT.keys()).is_equal_to(registered)
    assert_that(set(CLEAN_OUTPUTS) - CASE1_TOOLS).is_empty()
    assert_that(set(CLEAN_SUCCESS_EXCLUSIONS) - CASE1_TOOLS).is_empty()
    for reasons in (CASE1_EXCLUSIONS, NO_JSON_REPORT, CLEAN_SUCCESS_EXCLUSIONS):
        assert_that(all(reason.strip() for reason in reasons.values())).is_true()
    covered_pairs = {(param.values[0], param.values[1]) for param in FAILED_RUNS}
    assert_that(set(KNOWN_FAIL_OPEN) - covered_pairs).is_empty()
    for defect in KNOWN_FAIL_OPEN.values():
        assert_that(re.match(r"^#\d+\b", defect.reason)).is_not_none()


@pytest.mark.parametrize(("tool_name", "case", "returncode", "stdout"), FAILED_RUNS)
def test_failed_run_never_reports_clean_success(
    tool_name: str,
    case: str,
    returncode: int,
    stdout: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A failed or null-report run needs an observable failure or explanation.

    Args:
        tool_name: Registered plugin under test.
        case: Failure shape, including the exit-code variant for JSON reports.
        returncode: Simulated subprocess exit code.
        stdout: Invalid output or the tool's own null-container envelope.
        monkeypatch: Fixture for process boundary and working-directory patches.
        tmp_path: Real project files used by discovery.
    """
    result, commands = _run_tool(
        monkeypatch,
        tmp_path,
        tool_name,
        returncode,
        stdout,
    )
    _assert_tool_ran(tool_name, result, commands)
    explained = result.timed_out or (result.parse_failures_count or 0) > 0
    assert_that(
        result.success is True and result.issues_count == 0 and not explained,
    ).described_as(f"{tool_name} {case}: {result}").is_false()


@pytest.mark.parametrize(
    "tool_name",
    sorted(CASE1_TOOLS - CLEAN_SUCCESS_EXCLUSIONS.keys()),
)
def test_clean_run_is_a_clean_success(
    tool_name: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Prove the same harness accepts every tool's clean output on exit zero.

    Args:
        tool_name: Subprocess plugin under test.
        monkeypatch: Fixture for process boundary and working-directory patches.
        tmp_path: Real project files used by discovery.
    """
    result, commands = _run_tool(
        monkeypatch,
        tmp_path,
        tool_name,
        0,
        CLEAN_OUTPUTS.get(tool_name, ""),
    )
    _assert_tool_ran(tool_name, result, commands)
    assert_that(result.timed_out).is_false()
    assert_that(result.parse_failures_count or 0).is_zero()
    assert_that(result.success).described_as(str(result)).is_true()
    assert_that(result.issues_count).is_zero()
    assert_that(result.inspected_files).is_true()


INVALID_PRIMARY_REPORTS = {
    "checkov": [
        "[]",
        '{"check_type": "terraform", "results": {"passed_checks": [], '
        '"failed_checks": [{"check_id": "CKV_AWS_1",',
        "WARNING skip_checks resolved to []",
        "null",
        "{}",
        '{"results": null}',
        '{"results": []}',
        '{"results": {}}',
        '{"results": {"failed_checks": null}}',
        '{"results": {"failed_checks": {}}}',
    ],
    # An absent golangci-lint report is an execution failure, not a parse
    # failure (#3352): see the golangci-lint plugin tests.
    "golangci_lint": ["null", "{}", '{"Issues": null}', '{"Issues": {}}'],
    "html_validate": ["null", "{}", "false", '[{"filePath":"a.html"}]'],
    "ruff": ["null", "{}", "false", '"wrong"'],
    "sqlfluff": ["null", "{}", "false", '[{"filepath":"a.sql"}]'],
    "stylelint": [
        "null",
        "{}",
        "false",
        '[{"source":"a.css"}]',
        "[]\nnotice\n[null]",
        '[null]\n[{"source":"a.css","warnings":[]}]',
        '[{"source":"a.css","warnings":[]}]\n[null]',
        "null\n[]",
        "[]\nnull",
        'null\n[{"source":"a.css","warnings":[]}]',
        '[{"source":"a.css","warnings":[]}]\nnull',
    ],
    "vale": ["null", "[]", "false", '{"a.md": null}'],
}


@pytest.mark.parametrize(
    ("tool_name", "stdout"),
    [
        pytest.param(name, report, id=f"{name}-{index}")
        for name, reports in INVALID_PRIMARY_REPORTS.items()
        for index, report in enumerate(reports)
    ],
)
def test_invalid_primary_report_surfaces_parse_failure(
    tool_name: str,
    stdout: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An exit-zero invalid report must expose a parser failure to callers."""
    result, commands = _run_tool(monkeypatch, tmp_path, tool_name, 0, stdout)

    _assert_tool_ran(tool_name, result, commands)
    assert_that(result.success).is_false()
    assert_that(result.parse_failures_count).is_not_none().is_positive()
    assert_that(result.issues_count).is_zero()


def test_golangci_concurrency_exit_is_an_execution_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Exit 3 with the supported empty Issues array never means clean lint."""
    result, commands = _run_tool(
        monkeypatch,
        tmp_path,
        "golangci_lint",
        3,
        '{"Issues": [], "Report": {}}\nparallel golangci-lint is running',
    )

    _assert_tool_ran("golangci_lint", result, commands)
    assert_that(result.success).is_false()
    assert_that(result.parse_failures_count or 0).is_zero()
    assert_that(result.output).is_not_none().contains(
        "parallel golangci-lint is running",
    )


def test_checkov_no_work_summary_is_supported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Checkov emits a flat zero summary when no framework has checks."""
    summary: dict[str, object] = dict.fromkeys(
        ["passed", "failed", "skipped", "parsing_errors", "resource_count"],
        0,
    )
    summary["checkov_version"] = "3.3.29"
    result, commands = _run_tool(
        monkeypatch,
        tmp_path,
        "checkov",
        0,
        json.dumps(summary),
    )

    _assert_tool_ran("checkov", result, commands)
    assert_that(result.success).is_true()
    assert_that(result.parse_failures_count or 0).is_zero()
    assert_that(result.issues).is_empty()


@pytest.mark.parametrize(
    ("tool_name", "report"),
    [
        (
            "checkov",
            [
                {
                    "results": {
                        "failed_checks": [
                            {
                                "check_id": "CKV_TEST",
                                "file_path": "a.tf",
                                "check_name": "kept",
                            },
                        ],
                    },
                },
                {"results": {"failed_checks": None}},
            ],
        ),
        ("golangci_lint", {"Issues": [{"Text": "kept"}, None]}),
        (
            "html_validate",
            [
                {"filePath": "a.html", "messages": [{"message": "kept"}]},
                {"filePath": "b.html", "messages": None},
            ],
        ),
        (
            "ruff",
            [
                {
                    "filename": "a.py",
                    "message": "kept",
                    "location": {"row": 1, "column": 1},
                },
                None,
            ],
        ),
        (
            "sqlfluff",
            [
                {"filepath": "a.sql", "violations": [{"description": "kept"}]},
                {"filepath": "b.sql", "violations": None},
            ],
        ),
        (
            "stylelint",
            [
                {"source": "a.css", "warnings": [{"text": "kept"}]},
                {"source": "b.css", "warnings": None},
            ],
        ),
        ("vale", {"a.md": [{"Message": "kept"}], "b.md": None}),
    ],
)
def test_incomplete_reports_preserve_plugin_findings(
    tool_name: str,
    report: object,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Parser failure accounting reaches the result without dropping usable issues."""
    result, commands = _run_tool(
        monkeypatch,
        tmp_path,
        tool_name,
        0,
        json.dumps(report),
    )

    _assert_tool_ran(tool_name, result, commands)
    assert_that(result.success).is_false()
    assert_that(result.parse_failures_count).is_equal_to(1)
    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.issues).extracting("message").is_equal_to(["kept"])
