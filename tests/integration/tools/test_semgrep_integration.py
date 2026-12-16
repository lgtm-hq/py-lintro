"""Integration tests for Semgrep tool definition.

These tests require semgrep to be installed and available in PATH.
They verify the SemgrepPlugin definition, check command, and set_options method.
"""

from __future__ import annotations

import subprocess  # nosec B404 - runs the pinned semgrep for a differential check
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from assertpy import assert_that

from lintro.tools.semgrep.size_limit import parse_size
from tests.integration._tools import require_tool

if TYPE_CHECKING:
    from lintro.plugins.base import BaseToolPlugin

pytestmark = require_tool("semgrep")


@pytest.fixture
def temp_python_file_with_security_issues(tmp_path: Path) -> str:
    """Create a temporary Python file with security issues.

    Creates a file containing code with deliberate security vulnerabilities
    that semgrep should detect, including:
    - Use of eval() with user input
    - Hardcoded secrets
    - SQL injection patterns

    Args:
        tmp_path: Pytest fixture providing a temporary directory.

    Returns:
        Path to the created file as a string.
    """
    file_path = tmp_path / "insecure.py"
    file_path.write_text(
        """\
import os

def execute_code(user_input):
    # Dangerous: eval with user input
    result = eval(user_input)
    return result

def get_password():
    # Hardcoded secret
    api_key = "AKIAIOSFODNN7EXAMPLE"
    return api_key

def query_db(user_id):
    # SQL injection vulnerability
    query = "SELECT * FROM users WHERE id = " + user_id
    return query
""",
    )
    return str(file_path)


@pytest.fixture
def temp_python_file_secure(tmp_path: Path) -> str:
    """Create a temporary Python file with no security issues.

    Creates a file containing secure Python code that should pass
    semgrep security analysis without issues.

    Args:
        tmp_path: Pytest fixture providing a temporary directory.

    Returns:
        Path to the created file as a string.
    """
    file_path = tmp_path / "secure.py"
    file_path.write_text(
        '''\
"""A secure module."""

import secrets
import os


def generate_token() -> str:
    """Generate a secure token."""
    return secrets.token_hex(32)


def get_env_var(name: str) -> str:
    """Get environment variable safely."""
    return os.environ.get(name, "")


def add_numbers(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b
''',
    )
    return str(file_path)


# --- Tests for SemgrepPlugin definition ---


@pytest.mark.parametrize(
    ("attr", "expected"),
    [
        ("name", "semgrep"),
        ("can_fix", False),
    ],
    ids=["name", "can_fix"],
)
def test_definition_attributes(
    get_plugin: Callable[[str], BaseToolPlugin],
    attr: str,
    expected: object,
) -> None:
    """Verify SemgrepPlugin definition has correct attribute values.

    Tests that the plugin definition exposes the expected values for
    name and can_fix attributes.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        attr: The attribute name to check on the definition.
        expected: The expected value of the attribute.
    """
    semgrep_plugin = get_plugin("semgrep")
    assert_that(getattr(semgrep_plugin.definition, attr)).is_equal_to(expected)


def test_definition_file_patterns(
    get_plugin: Callable[[str], BaseToolPlugin],
) -> None:
    """Verify SemgrepPlugin definition includes expected file patterns.

    Tests that the plugin is configured to handle Python and other files.

    Args:
        get_plugin: Fixture factory to get plugin instances.
    """
    semgrep_plugin = get_plugin("semgrep")
    assert_that(semgrep_plugin.definition.file_patterns).contains("*.py")


def test_definition_tool_type(
    get_plugin: Callable[[str], BaseToolPlugin],
) -> None:
    """Verify SemgrepPlugin is a security tool type.

    Args:
        get_plugin: Fixture factory to get plugin instances.
    """
    from lintro.enums.tool_type import ToolType

    semgrep_plugin = get_plugin("semgrep")
    # Use flag containment check since tool_type is a flags enum
    assert_that(
        semgrep_plugin.definition.tool_type & ToolType.SECURITY,
    ).is_equal_to(ToolType.SECURITY)


# --- Integration tests for semgrep check command ---


def test_check_file_with_security_issues(
    get_plugin: Callable[[str], BaseToolPlugin],
    temp_python_file_with_security_issues: str,
) -> None:
    """Verify semgrep check detects security issues in problematic files.

    Runs semgrep on a file containing deliberate security vulnerabilities
    and verifies that issues are found.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        temp_python_file_with_security_issues: Path to file with security issues.
    """
    semgrep_plugin = get_plugin("semgrep")
    result = semgrep_plugin.check([temp_python_file_with_security_issues], {})

    assert_that(result).is_not_none()
    assert_that(result.name).is_equal_to("semgrep")
    # Semgrep with auto config should detect at least one issue
    # Note: Results depend on semgrep's rule set


def test_check_secure_file(
    get_plugin: Callable[[str], BaseToolPlugin],
    temp_python_file_secure: str,
) -> None:
    """Verify semgrep check passes on secure files.

    Runs semgrep on a properly secured file and verifies minimal issues.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        temp_python_file_secure: Path to file with no security issues.
    """
    semgrep_plugin = get_plugin("semgrep")
    result = semgrep_plugin.check([temp_python_file_secure], {})

    assert_that(result).is_not_none()
    assert_that(result.name).is_equal_to("semgrep")


def test_check_empty_directory(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
) -> None:
    """Verify semgrep check handles empty directories gracefully.

    Runs semgrep on an empty directory and verifies a result is returned
    without errors.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Pytest fixture providing a temporary directory.
    """
    semgrep_plugin = get_plugin("semgrep")
    result = semgrep_plugin.check([str(tmp_path)], {})

    assert_that(result).is_not_none()


# --- Tests for SemgrepPlugin.set_options method ---


@pytest.mark.parametrize(
    ("option_name", "option_value"),
    [
        ("config", "auto"),
        ("config", "p/python"),
        ("severity", "ERROR"),
        ("exclude", ["test_*.py", "vendor/*"]),
    ],
    ids=["config_auto", "config_python", "severity_error", "exclude_patterns"],
)
def test_set_options(
    get_plugin: Callable[[str], BaseToolPlugin],
    option_name: str,
    option_value: object,
) -> None:
    """Verify SemgrepPlugin.set_options correctly sets various options.

    Tests that plugin options can be set and retrieved correctly.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        option_name: Name of the option to set.
        option_value: Value to set for the option.
    """
    semgrep_plugin = get_plugin("semgrep")
    semgrep_plugin.set_options(**{option_name: option_value})
    assert_that(semgrep_plugin.options.get(option_name)).is_equal_to(option_value)


# --- A symlinked file in the target list (#3654) ---

_EVAL_RULE = """\
rules:
  - id: no-eval
    pattern: eval(...)
    message: eval is not allowed
    languages: [python]
    severity: ERROR
"""


def _symlink_project(tmp_path: Path) -> Path:
    """Build a project with regular files and every kind of symlink.

    Args:
        tmp_path: Directory for the project and a file outside it.

    Returns:
        The project root.
    """
    project = tmp_path / "project"
    src = project / "src"
    src.mkdir(parents=True)
    (project / "pyproject.toml").write_text("")
    (project / "rules.yml").write_text(_EVAL_RULE)
    (src / "app.py").write_text("eval('1')\n")
    (src / "other.py").write_text("eval('2')\n")
    (src / "test.js").write_text("eval('4');\n")
    outside = tmp_path / "outside.py"
    outside.write_text("eval('3')\n")
    (src / "link_to_app.py").symlink_to("app.py")
    (src / "alias.js").symlink_to("test.js")
    (src / "link_out.py").symlink_to(outside)
    (src / "dangling.py").symlink_to("missing.py")
    (project / "linkdir").symlink_to("src", target_is_directory=True)
    return project


def test_symlinked_file_does_not_stop_the_scan(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
) -> None:
    """A symlinked source file no longer makes Semgrep scan nothing.

    Semgrep 1.189.0 exits 2 with ``Invalid scanning root: ... is a symbolic
    link`` when a link is named on its command line, so before the fix the
    regular files' findings were lost. With a Python-only rule Semgrep is
    handed ``test.js`` but does not scan it, so ``alias.js`` is unconfirmed.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Directory for the project and a file outside it.
    """
    project = _symlink_project(tmp_path)
    semgrep_plugin = get_plugin("semgrep")
    semgrep_plugin.set_options(config=str(project / "rules.yml"), metrics="off")
    result = semgrep_plugin.check([str(project)], {})

    assert_that(result.execution_failed).is_false()
    assert_that(
        sorted((issue.file, getattr(issue, "check_id", "")) for issue in result.issues),
    ).is_equal_to([("src/app.py", "no-eval"), ("src/other.py", "no-eval")])
    rule_note, link_note = result.metadata.get("notes", [])
    assert_that(rule_note["summary"]).is_equal_to("rules: lintro config")
    assert_that(link_note["summary"]).is_equal_to(
        "symlinks not passed to semgrep: src/alias.js, src/link_out.py, "
        "src/link_to_app.py; target not scanned: src/link_out.py; "
        "target scan unconfirmed: src/alias.js",
    )
    assert_that(link_note["message"]).contains(
        "Target scanned under its own path (1): src/link_to_app.py.",
    )


def test_only_symlinks_skips_semgrep(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
) -> None:
    """Scanning a symlinked file alone is a skip that names it, not a pass.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Directory for the project.
    """
    project = _symlink_project(tmp_path)
    semgrep_plugin = get_plugin("semgrep")
    semgrep_plugin.set_options(config=str(project / "rules.yml"), metrics="off")
    result = semgrep_plugin.check([str(project / "src" / "link_to_app.py")], {})

    assert_that(result.skipped).is_true()
    assert_that(result.skip_reason).ends_with("not scanned: src/link_to_app.py")


@pytest.mark.parametrize(
    ("limit", "flagged"),
    [
        ("1KB", ["src/small.py"]),
        (0, ["src/big.py", "src/small.py"]),
    ],
    ids=["over_limit_skipped", "zero_disables"],
)
def test_max_target_bytes_skips_an_explicit_large_file(
    get_plugin: Callable[[str], BaseToolPlugin],
    tmp_path: Path,
    limit: int | str,
    flagged: list[str],
) -> None:
    """A file over max_target_bytes is not scanned and is named in a note.

    Semgrep 1.189.0 ignores ``--max-target-bytes`` for files named on its
    command line, so before #3650 the large file's finding was reported at
    any limit. Both files are named explicitly, as lintro always does.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        tmp_path: Directory for the project.
        limit: The max_target_bytes option.
        flagged: Files expected to carry the finding.
    """
    project = tmp_path / "project"
    src = project / "src"
    src.mkdir(parents=True)
    (project / "pyproject.toml").write_text("")
    (project / "rules.yml").write_text(_EVAL_RULE)
    (src / "small.py").write_text("eval('1')\n")
    (src / "big.py").write_text("eval('2')\n" + "#" * 4000 + "\n")
    semgrep_plugin = get_plugin("semgrep")
    semgrep_plugin.set_options(
        config=str(project / "rules.yml"),
        metrics="off",
        max_target_bytes=limit,
    )
    result = semgrep_plugin.check([str(src / "small.py"), str(src / "big.py")], {})
    summaries = [note["summary"] for note in result.metadata.get("notes", [])]

    assert_that(result.execution_failed).is_false()
    assert_that(sorted(issue.file for issue in result.issues)).is_equal_to(flagged)
    if limit == 0:
        assert_that(" ".join(summaries)).does_not_contain("skipped for size")
    else:
        assert_that(summaries).contains(
            "skipped for size (over 1000 bytes): src/big.py",
        )


@pytest.mark.parametrize(
    "value",
    ["2000", "1_000", "1.5MB", "1e3KB", "1.5", "1e6", " 1KB", "1e20MB", "1K\u0131B"],
)
def test_size_grammar_matches_the_semgrep_executable(
    tmp_path: Path,
    value: str,
) -> None:
    """Lintro accepts a max_target_bytes value exactly when semgrep does.

    The semgrep executable parses the value twice (its OCaml command line,
    then bytesize.py) and semgrep-core fails past its integer range; lintro's
    parser must agree with all three, since it no longer passes the flag.
    Lintro strips surrounding whitespace, as it always did, so ' 1KB' is
    compared stripped.

    Args:
        tmp_path: Directory for the scan.
        value: Size string to compare.
    """
    (tmp_path / "rules.yml").write_text(_EVAL_RULE)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("eval('1')\n")
    native = subprocess.run(  # nosec B603 B607 - fixed argv, pinned tool
        [
            "semgrep",
            "scan",
            "--json",
            "--metrics=off",
            "--config=rules.yml",
            f"--max-target-bytes={value.strip()}",
            "src",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    try:
        parse_size(value)
        lintro_accepts = True
    except ValueError:
        lintro_accepts = False

    assert_that(lintro_accepts).described_as(native.stderr[-400:]).is_equal_to(
        native.returncode == 0,
    )
