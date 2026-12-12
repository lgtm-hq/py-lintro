"""A file named like an option or argument file cannot switch a real tool off (#3584).

Each test plants a file whose name the tool would read as an option next to a
file with a known finding. Before the fix the tool took the planted name as
an option, skipped the finding and the run passed.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.models.core.tool_result import ToolResult
from lintro.plugins import ToolRegistry
from tests.integration._tools import require_tool

# Built at runtime so the repository's own typos pass does not correct it.
_MISSPELLING = "t" + "eh"


def _run(
    tool_name: str,
    files: dict[str, str],
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    paths: list[str] | None = None,
) -> ToolResult:
    """Write ``files`` under ``root`` and check them with a fresh plugin.

    Args:
        tool_name: Registered plugin to run.
        files: Relative path to file content.
        root: Project directory.
        monkeypatch: Fixture restoring the working directory.
        paths: Paths to check, as a user names them; the project root when
            omitted.

    Returns:
        The plugin's check result.
    """
    for relative, content in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(content, encoding="utf-8")
    monkeypatch.chdir(root)
    plugin = type(ToolRegistry.get(tool_name))()
    return plugin.check(paths or ["."], {})


def _reported(result: ToolResult) -> list[tuple[str, str]]:
    """List (file, code) pairs for every reported issue.

    Args:
        result: A check result.

    Returns:
        The reported file paths and rule codes.
    """
    return [(str(issue.file), issue.get_code()) for issue in result.issues or []]


@require_tool("ruff")
def test_ruff_config_override_file_does_not_disable_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--config=lint.ignore=['ALL']#.py`` no longer ignores every rule.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    result = _run(
        "ruff",
        {"a.py": "import os\n", "--config=lint.ignore=['ALL']#.py": ""},
        tmp_path,
        monkeypatch,
    )
    codes = [code for _, code in _reported(result)]
    assert_that(codes).contains("F401")
    assert_that(result.success).is_false()


@require_tool("pylint")
def test_pylint_ignore_patterns_file_does_not_hide_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--ignore-patterns=.*.py`` no longer hides every module from pylint.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    result = _run(
        "pylint",
        {"a.py": '"""Doc."""\nimport os\n', "--ignore-patterns=.*.py": ""},
        tmp_path,
        monkeypatch,
    )
    reported = _reported(result)
    assert_that([code for _, code in reported]).contains("W0611")
    # The planted module is linted under its own name, without ``./``.
    assert_that([file for file, _ in reported]).contains("--ignore-patterns=.*.py")


@require_tool("black")
def test_black_force_exclude_file_does_not_skip_formatting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--force-exclude=.py`` no longer makes black skip every file.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    result = _run(
        "black",
        {"a.py": "x=1\n", "--force-exclude=.py": ""},
        tmp_path,
        monkeypatch,
    )
    files = [Path(file).name for file, _ in _reported(result)]
    assert_that(files).contains("a.py")
    assert_that(result.success).is_false()


@require_tool("typos")
def test_typos_dash_file_is_read_as_a_file_not_stdin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file named ``-`` is checked, not replaced by stdin, and keeps its name.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    result = _run(
        "typos",
        {"a.txt": "ok\n", "-": f"{_MISSPELLING}\n"},
        tmp_path,
        monkeypatch,
    )
    assert_that([file for file, _ in _reported(result)]).is_equal_to(["-"])
    assert_that(result.success).is_false()


# ``b`` holds the text of an option; ``@b`` would make an argument-file-aware
# tool read ``b`` as its arguments and print its version instead of checking.
_ARGUMENT_FILE_TRAP = {"b": "--version\n"}


@require_tool("tsc")
def test_tsc_at_file_is_checked_not_read_as_arguments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``@b.ts`` is a source file, not a tsc response file naming ``b.ts``.

    Args:
        tmp_path: Project directory without a tsconfig.json.
        monkeypatch: Fixture restoring the working directory.
    """
    result = _run(
        "tsc",
        {
            "a.ts": "const x: number = 's';\nexport {};\n",
            "b.ts": _ARGUMENT_FILE_TRAP["b"],
            "@b.ts": "export {};\n",
        },
        tmp_path,
        monkeypatch,
    )
    files = [Path(file).name for file, _ in _reported(result)]
    assert_that(files).contains("a.ts")
    assert_that(result.success).is_false()


@require_tool("mypy")
def test_mypy_named_at_file_is_checked_not_read_as_arguments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Named explicitly, as the pre-commit hook does, ``@b.py`` stays a file.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    result = _run(
        "mypy",
        {
            "a.py": 'x: int = "s"\n',
            "b.py": _ARGUMENT_FILE_TRAP["b"],
            "@b.py": "x = 1\n",
        },
        tmp_path,
        monkeypatch,
        paths=["a.py", "b.py", "@b.py"],
    )
    files = [Path(file).name for file, _ in _reported(result)]
    assert_that(files).contains("a.py")
    assert_that(result.success).is_false()


@require_tool("markdownlint-cli2", pin="markdownlint")
def test_markdownlint_literal_paths_keep_all_findings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A colon, glob or negation must not hide a violation among other files.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    names = ["ok.md", "#x.md", ":c.md", "{a,b}.md", "{x,y}/doc.md"]
    result = _run(
        "markdownlint",
        dict.fromkeys(names, "# Title\n\n# Title\n"),
        tmp_path,
        monkeypatch,
    )
    for code in ("MD024", "MD025"):
        assert_that({f for f, rule in _reported(result) if rule == code}).is_equal_to(
            set(names),
        )
    assert_that(result.success).is_false()


@require_tool("markdownlint-cli2", pin="markdownlint")
@pytest.mark.parametrize("filename", ["first\nsecond.md", "x:1 MD041 fake.md"])
def test_markdownlint_finding_count_survives_ambiguous_names(
    filename: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The line-oriented report must retain both duplicate heading findings.

    Args:
        filename: A name that breaks a line or looks like a diagnostic.
        tmp_path: Project directory.
        monkeypatch: Restores the working directory.
    """
    result = _run("markdownlint", {filename: "# A\n\n# A\n"}, tmp_path, monkeypatch)
    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(2)
    assert_that(result.issues).is_length(2)


@require_tool("ruff")
@pytest.mark.parametrize(
    ("override", "hostile", "exit_code"),
    [
        (None, True, 1),
        (["--tools", "ruff"], False, 1),
        (["--tools", "ruff"], True, 2),
    ],
    ids=["default", "custom", "custom-collision"],
)
def test_pre_commit_hook_arguments(
    override: list[str] | None,
    hostile: bool,
    exit_code: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run the manifest entry, effective hook arguments and staged files in order.

    Args:
        override: Replacement args, or None for the hook default.
        hostile: Whether the staged names include a Lintro option.
        exit_code: Expected finding or usage exit code.
        tmp_path: Project directory.
        monkeypatch: Restores the working directory and pipeline.
    """
    manifest = Path(__file__).resolve().parents[2] / ".pre-commit-hooks.yaml"
    hooks = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    hook = next(item for item in hooks if item["id"] == "lintro-check")
    args = hook["args"] if override is None else override
    monkeypatch.chdir(tmp_path)
    default_tool = "ruff" if override is None else "black"
    Path(".lintro-config.yaml").write_text(
        f"execution:\n  enabled_tools: [{default_tool}]\n",
    )
    Path("ok.py").write_text("import os\n")
    names = ["ok.py"]
    if hostile:
        names.append("--tools=hadolint")
        Path(names[-1]).touch()
    if exit_code == 2:
        monkeypatch.setattr(
            "lintro.cli_utils.commands.check.run_lint_with_ai",
            pytest.fail,
        )
    argv = [*shlex.split(hook["entry"]), *args, *names]
    result = CliRunner().invoke(cli, argv[1:])
    assert_that(result.exit_code).described_as(result.output).is_equal_to(exit_code)
    if exit_code == 2:
        assert_that(result.output).contains(
            "--tools=hadolint",
            "option or a path",
            "pre-commit",
        )
    else:
        assert_that(result.output).contains("F401", "ok.py")


@require_tool("ruff")
def test_hook_separator_preserves_tool_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lintro must parse every trailing hook argument as a path.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    monkeypatch.chdir(tmp_path)
    Path(".lintro-config.yaml").write_text("execution:\n  enabled_tools: [ruff]\n")
    names = ["ok.py", "-x.py", "--tools=hadolint", ","]
    for name in names:
        Path(name).write_text("import os\n" if name.endswith(".py") else "")
    result = CliRunner().invoke(cli, ["check", "--", *names])
    assert_that(result.exit_code).is_equal_to(1)
    assert_that(result.output).contains("F401", "ok.py", "-x.py")


@require_tool("ruff")
def test_option_like_directory_is_inspected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directory prefix cannot turn the whole relative path into a flag.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    result = _run("ruff", {"a.py": "", "-d/x.py": "import os\n"}, tmp_path, monkeypatch)
    assert_that([(Path(f).name, code) for f, code in _reported(result)]).contains(
        ("x.py", "F401"),
    )


@require_tool("taplo")
def test_taplo_lints_a_literal_character_class(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bracketed TOML file must reach the syntax checker.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    result = _run(
        "taplo",
        {"[c].toml": "broken = [\n", "c.toml": ""},
        tmp_path,
        monkeypatch,
    )
    assert_that(result.success).is_false()
    assert_that(result.output).contains("[c].toml", "syntax")


@require_tool("taplo")
def test_fmt_writes_only_the_literal_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check and format the chosen path without rewriting its glob match.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    monkeypatch.chdir(tmp_path)
    target = Path("[c].toml")
    other = Path("c.toml")
    for path in (target, other):
        path.write_text("x=1\n")
    checked = _run("taplo", {}, tmp_path, monkeypatch, paths=[str(target)])
    assert_that([(Path(f).name, code) for f, code in _reported(checked)]).is_equal_to(
        [("[c].toml", "format")],
    )
    result = CliRunner().invoke(cli, ["fmt", "--tools", "taplo", "--", str(target)])
    assert_that(result.exit_code).described_as(result.output).is_zero()
    assert_that(target.read_text()).is_equal_to("x = 1\n")
    assert_that(other.read_text()).is_equal_to("x=1\n")


@require_tool("bandit")
def test_bandit_reads_option_like_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use a dash-prefixed config that selects a single known Bandit rule.

    Args:
        tmp_path: Project directory.
        monkeypatch: Fixture restoring the working directory.
    """
    monkeypatch.chdir(tmp_path)
    Path("-rules.yaml").write_text("tests: [B101]\n")
    Path("sample.py").write_text("assert value\neval(value)\n")
    plugin = type(ToolRegistry.get("bandit"))()
    plugin.set_options(configfile="-rules.yaml")
    result = plugin.check(["sample.py"], {})
    assert_that([code for _, code in _reported(result)]).is_equal_to(["B101"])
