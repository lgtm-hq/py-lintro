"""Guards for two of the rules in ``docs/contributing/wrapping-tools.md`` (#4006)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]
_RULES = "see docs/contributing/wrapping-tools.md"
#: Code that wraps a tool.
_FOLDERS = ("lintro/tools", "lintro/parsers")
#: Modules that describe the environment of the running interpreter.
_OWN_ENVIRONMENT = ("importlib.metadata", "importlib.util", "pkg_resources", "pkgutil")
#: Calls that write to stdout, and the argument that sends them elsewhere.
_PRINTS = {"print": "file", "echo": "err", "secho": "err"}
#: Values of those arguments that still mean stdout.
_STDOUT = ("sys.stdout", "None", "False")


def _own_environment_lookups(tree: ast.AST) -> list[int]:
    """Find imports of modules that describe Lintro's own environment.

    Args:
        tree: Parsed source.

    Returns:
        Line numbers.
    """
    lines = []
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
        if any(name.startswith(_OWN_ENVIRONMENT) for name in names):
            lines.append(getattr(node, "lineno", 0))
    return lines


def _prints_to_stdout(tree: ast.AST) -> list[int]:
    """Find calls that write to stdout.

    Args:
        tree: Parsed source.

    Returns:
        Line numbers.
    """
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        redirect = _PRINTS.get(name.removeprefix("click."))
        is_redirected = any(
            keyword.arg == redirect and ast.unparse(keyword.value) not in _STDOUT
            for keyword in node.keywords
        )
        if name == "sys.stdout.write" or (redirect and not is_redirected):
            lines.append(node.lineno)
    return lines


_GUARDS = {
    "rule-1-asks-the-tool-that-runs": _own_environment_lookups,
    "rule-9-keeps-documents-clean": _prints_to_stdout,
}


@pytest.mark.parametrize("rule", _GUARDS)
def test_code_for_tools_follows_the_rule(rule: str) -> None:
    """No code that wraps a tool breaks a rule that a test can see.

    Args:
        rule: Name of the guard.
    """
    found = [
        f"{path.relative_to(_REPO_ROOT)}:{line}"
        for folder in _FOLDERS
        for path in sorted((_REPO_ROOT / folder).rglob("*.py"))
        for line in _GUARDS[rule](ast.parse(path.read_text(encoding="utf-8")))
    ]

    assert_that(found).described_as(f"{rule}, {_RULES}").is_empty()


@pytest.mark.parametrize(
    ("rule", "source", "is_found"),
    [
        ("rule-1-asks-the-tool-that-runs", "import importlib.metadata as m", True),
        ("rule-1-asks-the-tool-that-runs", "from importlib import metadata", True),
        (
            "rule-1-asks-the-tool-that-runs",
            "from importlib.util import find_spec",
            True,
        ),
        ("rule-1-asks-the-tool-that-runs", "import importlib", False),
        ("rule-9-keeps-documents-clean", "print('x')", True),
        ("rule-9-keeps-documents-clean", "click.echo('x')", True),
        ("rule-9-keeps-documents-clean", "sys.stdout.write('x')", True),
        ("rule-9-keeps-documents-clean", "print('x', file=sys.stdout)", True),
        ("rule-9-keeps-documents-clean", "click.echo('x', err=False)", True),
        ("rule-9-keeps-documents-clean", "print('x', file=sys.stderr)", False),
        ("rule-9-keeps-documents-clean", "click.echo('x', err=True)", False),
    ],
)
def test_the_guards_see_what_they_should(
    rule: str,
    source: str,
    is_found: bool,
) -> None:
    """A guard that finds nothing proves nothing by itself.

    Args:
        rule: Name of the guard.
        source: Source code to look at.
        is_found: Whether the guard must object.
    """
    assert_that(bool(_GUARDS[rule](ast.parse(source)))).is_equal_to(is_found)
