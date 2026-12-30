"""Integration tests for markdownlint tool."""

import json
import os
import shutil
import subprocess  # nosec B404 - subprocess is used to drive the tool/CLI under test; invocations use shell=False
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.parsers.markdownlint.markdownlint_issue import MarkdownlintIssue
from lintro.plugins import ToolRegistry
from lintro.tools.core.snapshots import probe_tool
from lintro.tools.markdownlint.definition import MarkdownlintPlugin
from tests.integration._tools import require_command

SAMPLE_FILE = "test_samples/tools/config/markdown/markdownlint_violations.md"


def find_markdownlint_cmd() -> list[str] | None:
    """Find markdownlint-cli2 command.

    Returns:
        Command list if found, None otherwise
    """
    if shutil.which("markdownlint-cli2"):
        return ["markdownlint-cli2"]
    return None


# ``pin``: lintro registers the tool as ``markdownlint`` (the executable is the
# npm package ``markdownlint-cli2``). Without the pin, the floor lookup would
# succeed but lintro's version parser rejects "markdownlint-cli2" as a tool
# name, so parsing yields None and the floor is never applied — an old CLI
# would run the module against a plugin that skipped the tool (#465).
pytestmark = require_command(
    "markdownlint-cli2",
    find_markdownlint_cmd(),
    pin="markdownlint",
)


def run_markdownlint_directly(file_path: Path) -> tuple[bool, str, int]:
    """Run markdownlint-cli2 directly on a file and return result tuple.

    Args:
        file_path: Path to the file to check with markdownlint-cli2.

    Returns:
        tuple[bool, str, int]: Success status, output text, and issue count.
    """
    cmd_base = find_markdownlint_cmd()
    # The module-level require_command gate already proved this resolves;
    # the assert only narrows the Optional for the type checker.
    assert cmd_base is not None
    # Use relative path from repo root to match lintro's behavior
    repo_root = Path(__file__).parent.parent.parent
    # Resolve to absolute path first if it's relative
    abs_file_path = file_path.resolve() if not file_path.is_absolute() else file_path
    try:
        relative_path = abs_file_path.relative_to(repo_root)
    except ValueError:
        # Fallback: use relative path calculation if not under repo root
        import os

        relative_path = Path(os.path.relpath(abs_file_path, repo_root))
    cmd = [*cmd_base, str(relative_path)]

    result = subprocess.run(  # nosec B603 - fixed argv run against a real binary in a controlled test; shell=False, no user shell input
        cmd,
        capture_output=True,
        text=True,
        check=False,
        cwd=repo_root,
    )

    # Count issues from output (non-empty lines are typically issues)
    issues = [
        line
        for line in result.stdout.splitlines()
        if line.strip() and ":" in line and "MD" in line
    ]
    issues_count = len(issues)
    success = issues_count == 0 and result.returncode == 0
    return (success, result.stdout, issues_count)


@pytest.mark.markdownlint
def test_markdownlint_direct_vs_lintro_parity() -> None:
    """Compare direct markdownlint-cli2 output with lintro wrapper.

    Runs markdownlint-cli2 directly on the sample file and compares the
    issue count with lintro's wrapper to ensure parity.
    """
    sample_path = Path(SAMPLE_FILE)

    # Run markdownlint-cli2 directly
    direct_success, direct_output, direct_count = run_markdownlint_directly(
        sample_path,
    )

    # Run via lintro
    tool = ToolRegistry.get("markdownlint")
    assert_that(tool).is_not_none()
    # Clear exclude patterns to allow scanning test_samples
    tool.exclude_patterns = []
    lintro_result = tool.check([str(sample_path)], {})

    # Compare issue counts (allow some variance due to parsing differences)
    # Direct count may include lines we don't parse, so lintro count <= direct
    assert_that(lintro_result.issues_count).is_greater_than_or_equal_to(0)
    # If direct found issues, lintro should find <= direct count (parsing may miss some)
    if direct_count > 0:
        assert_that(lintro_result.issues_count).is_less_than_or_equal_to(direct_count)
        assert_that(lintro_result.issues_count).is_greater_than(0)

    # Both should agree on success/failure
    # Success is True when no issues found, False when issues are found
    assert_that(lintro_result.success).is_equal_to(direct_success)


@pytest.mark.markdownlint
def test_markdownlint_integration_basic() -> None:
    """Basic integration test for markdownlint tool.

    Verifies that the tool can discover files, run checks, and parse output.
    """
    sample_path = Path(SAMPLE_FILE)

    tool = ToolRegistry.get("markdownlint")
    assert_that(tool).is_not_none()
    result = tool.check([str(sample_path)], {})

    assert_that(result).is_not_none()
    assert_that(result.name).is_equal_to("markdownlint")
    assert_that(result.issues_count).is_greater_than_or_equal_to(0)

    # If there are issues, verify they're properly structured
    if result.issues:
        issue = result.issues[0]
        # Use isinstance check for type narrowing
        if not isinstance(issue, MarkdownlintIssue):
            pytest.fail("issue should be MarkdownlintIssue")
        assert_that(issue.file).is_not_empty()
        assert_that(issue.line).is_greater_than(0)
        assert_that(issue.code).matches(r"^MD\d+$")
        assert_that(issue.message).is_not_empty()


#: One fixable finding, MD009 on line 1.
_DIRTY = "# Sample   \n"
_CONFIG = ".markdownlint-cli2.jsonc"


def _write(root: Path, files: dict[str, str]) -> None:
    """Write files below *root*, creating their directories."""
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _check(root: Path, names: list[str]) -> tuple[ToolResult, list[str]]:
    """Check files; return the result and the file of every finding, sorted."""
    result = MarkdownlintPlugin().check([str(root / name) for name in names], {})
    return result, sorted(issue.file for issue in result.issues or [])


@pytest.mark.markdownlint
@pytest.mark.parametrize("fix", [True, False], ids=["fix=enabled", "fix=disabled"])
def test_check_never_rewrites_a_file(tmp_path: Path, fix: bool) -> None:
    """No project or nested option rewrites or adds a file (#3974).

    One selected name is a pattern that would match an unselected file.
    """
    files = {
        "package.json": "{}",
        _CONFIG: json.dumps(
            {
                "fix": fix,
                "globs": ["unselected.md"],
                "outputFormatters": [["./reporter.cjs"]],
            },
        ),
        "docs/" + _CONFIG: json.dumps({"fix": fix, "config": {"MD009": False}}),
        "reporter.cjs": (
            "module.exports = ({ directory, fsPromises }) =>"
            " fsPromises.writeFile(`${directory}/report.json`, 'x', 'utf8');"
        ),
        "docs/guide.md": "# Guide   \n\n#NoSpace\n",
        **dict.fromkeys(["a b.md", "{x,y}.md", "x.md", "unselected.md"], _DIRTY),
    }
    _write(tmp_path, files)

    result, found = _check(tmp_path, ["a b.md", "{x,y}.md", "docs/guide.md"])

    after = {name: (tmp_path / name).read_text(encoding="utf-8") for name in files}
    assert_that(after).is_equal_to(files)
    assert_that((tmp_path / "report.json").exists()).is_false()
    assert_that(found).is_equal_to(["a b.md", "docs/guide.md", "{x,y}.md"])
    assert_that(result.success).is_false()


_EXCLUSIONS: dict[str, dict[str, str]] = {
    "none": {_CONFIG: '{"globs": ["docs.md"]}'},
    "directory": {_CONFIG: '{"ignores": ["docs"]}'},
    "rooted-file": {_CONFIG: '{"ignores": ["/top.md"]}'},
    "negated-directory": {_CONFIG: '{"globs": ["!docs/"]}'},
    "negated-rooted": {_CONFIG: '{"globs": ["!/docs/**"]}'},
    "escaped-space": {_CONFIG: r'{"globs": ["!docs/two\\ words.md"]}'},
    "escaped-letter": {_CONFIG: r'{"globs": ["!docs\\guide.md", "!top.md"]}'},
    "yaml": {".markdownlint-cli2.yaml": 'globs: ["!docs/**"]'},
    "cjs": {".markdownlint-cli2.cjs": 'module.exports = {globs: ["!docs/**"]};'},
    "nested": {"docs/" + _CONFIG: '{"ignores": ["guide.md"]}'},
    "ignore-file": {_CONFIG: '{"gitignore": ".skip"}', ".skip": "docs/\n"},
    "repository-gitignore": {
        _CONFIG: '{"gitignore": true}',
        "../.gitignore": "project/docs/guide.md\n",
    },
}


@pytest.mark.markdownlint
@pytest.mark.parametrize("case", _EXCLUSIONS)
def test_exclusions_select_what_plain_cli2_selects(tmp_path: Path, case: str) -> None:
    """Lintro lints exactly the requested files the binary lints (#3974)."""
    (tmp_path / ".git").mkdir()
    root = tmp_path / "project"
    names = ["top.md", "docs.md", "docs/guide.md", "docs/two words.md"]
    names.append("docs/sub/deep.md")
    _write(root, {"package.json": "{}", **dict.fromkeys(names, _DIRTY)})
    # CLI2 would rebase a root exclusion to a nested configuration's folder.
    _write(root, {"docs/sub/.markdownlint.json": "{}", **_EXCLUSIONS[case]})

    direct = subprocess.run(  # nosec B603 - fixed argv run against a real binary in a controlled test; shell=False, no user shell input
        [*(find_markdownlint_cmd() or []), *names],
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
    )
    _, found = _check(root, names)

    expected = sorted(line.split(":")[0] for line in direct.stderr.splitlines())
    assert_that(found).is_equal_to(expected)
    assert_that(len(names) - len(found)).is_between(case != "none", 3)


@pytest.mark.markdownlint
@pytest.mark.parametrize(
    "code",
    [
        "process.exit(0);",
        "process.exit(1);",
        "process.on('exit', () => { process.exitCode = 0; }); process.exit(0);",
        "setTimeout(() => Promise.reject(new Error('late')), 20);",
    ],
    ids=["exit=0", "exit=1", "exit=reset", "rejects=later"],
)
def test_a_check_that_stops_early_is_not_clean(tmp_path: Path, code: str) -> None:
    """Project code that ends the process gives a short failure (#3974)."""
    config = {".markdownlint-cli2.cjs": code}
    _write(tmp_path, {"package.json": "{}", "a.md": "# T\n", **config})

    result, _ = _check(tmp_path, ["a.md"])

    assert_that(result.success).is_false()
    assert_that((result.output or "").strip()).is_equal_to(
        "markdownlint-cli2 stopped before it finished",
    )


@pytest.mark.markdownlint
def test_project_code_cannot_drop_a_requested_file(tmp_path: Path) -> None:
    """The files are fixed before a configuration runs (#3974)."""
    config = {".markdownlint-cli2.cjs": "process.argv.pop();"}
    _write(tmp_path, {"package.json": "{}", **config})
    _write(tmp_path, {"a.md": "# T\n", "b.md": _DIRTY})

    _, found = _check(tmp_path, ["a.md", "b.md"])

    assert_that(found).is_equal_to(["b.md"])


@pytest.mark.markdownlint
def test_the_version_probe_reads_no_configuration(tmp_path: Path) -> None:
    """``--version`` would lint, and here fix, every file of the project (#3974)."""
    config = '{"fix": true, "globs": ["*.md"]}'
    _write(tmp_path, {"package.json": "{}", _CONFIG: config, "a.md": _DIRTY})

    snapshot = probe_tool("markdownlint", search_root=tmp_path)

    assert_that(snapshot.version).is_not_none()
    assert_that((tmp_path / "a.md").read_text(encoding="utf-8")).is_equal_to(_DIRTY)


@pytest.mark.markdownlint
def test_user_node_options_apply_and_ours_go_no_further(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The project's own processes start as without lintro (#3974)."""
    options = f'--require="{tmp_path}/a b.cjs" --no-warnings'
    monkeypatch.setenv("NODE_OPTIONS", options)
    save = "require('fs').writeFileSync(__dirname + '/{}', process.env.NODE_OPTIONS);"
    files = {
        "package.json": "{}",
        "a.md": _DIRTY,
        "a b.cjs": save.format("user.txt"),
        ".markdownlint-cli2.cjs": save.format("project.txt") + "module.exports = {};",
    }
    _write(tmp_path, files)

    _, found = _check(tmp_path, ["a.md"])

    assert_that(found).is_equal_to(["a.md"])
    assert_that((tmp_path / "user.txt").read_text()).starts_with(f"{options} --import")
    assert_that((tmp_path / "project.txt").read_text()).is_equal_to(options)


@pytest.mark.markdownlint
@pytest.mark.skipif(shutil.which("bun") is None, reason="needs Bun")
@pytest.mark.parametrize("rejects", [False, True])
def test_a_machine_with_only_bun_is_checked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rejects: bool,
) -> None:
    """``bun run lintro`` provides Bun as ``node`` (#3974)."""
    launcher = shutil.which("markdownlint-cli2") or ""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/node").symlink_to(shutil.which("bun") or "")
    monkeypatch.setenv("PATH", f"{tmp_path}/bin{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr(
        MarkdownlintPlugin,
        "_get_markdownlint_command",
        lambda *_args, **_kwargs: [launcher],
    )
    monkeypatch.setattr(
        "lintro.plugins.execution_preparation.verify_tool_version",
        lambda *_args, **_kwargs: None,
    )
    config = 'module.exports = {fix: true, globs: ["*.md"]};'
    config += "Promise.reject(new Error('late'));" if rejects else ""
    source = "# T\n" if rejects else _DIRTY
    files = {"package.json": "{}", ".markdownlint-cli2.cjs": config, "a.md": source}
    _write(tmp_path, files)

    result, found = _check(tmp_path, ["a.md"])

    expected = [] if rejects else ["a.md"]
    assert_that(found).described_as(str(result)).is_equal_to(expected)
    assert_that(result.success).is_false()
    assert_that((tmp_path / "a.md").read_text(encoding="utf-8")).is_equal_to(source)


@pytest.mark.markdownlint
def test_every_finding_reaches_a_pipe(tmp_path: Path) -> None:
    """The process ends only after its output is written (#3974)."""
    _write(tmp_path, {"package.json": "{}", "a.md": "# T\n" + "\nText \n" * 9000})

    _, found = _check(tmp_path, ["a.md"])

    assert_that(found).is_length(9000)


@pytest.mark.markdownlint
@pytest.mark.parametrize(
    "starts",
    ["node", "binary", "nothing", "wrapper", "drops-help", "drops-all"],
)
def test_a_launcher_that_skips_the_script_checks_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    starts: str,
) -> None:
    """Without the script the binary prints its help, which is no result (#3974).

    ``node``: the pinned fallback, by a stand-in ``bunx`` that acts on
    ``--package <spec> <command>`` as the real one does. ``binary``: one that
    starts the package's binary instead. ``nothing``: one that provides no
    package. ``wrapper``: an installed launcher that drops ``NODE_OPTIONS``.
    ``drops-help`` and ``drops-all``: installed ones that drop arguments.
    """
    binary = Path(shutil.which("markdownlint-cli2") or "").resolve()
    (tmp_path / "provided").mkdir()
    (tmp_path / "provided/markdownlint-cli2").symlink_to(binary.parent)
    body = {
        "node": f'shift 2; PATH="{tmp_path}/provided/.bin:$PATH" exec "$@"',
        "binary": f'shift 3; exec "{binary}" "$@"',
        "nothing": 'shift 2; PATH=/usr/bin:/bin exec "$@"',
        "wrapper": f'unset NODE_OPTIONS; exec "{binary}" "$@"',
        "drops-help": f'shift; exec "{binary}" "$@"',
        "drops-all": f'exec "{binary}"',
    }[starts]
    launcher = tmp_path / "bunx"
    launcher.write_text(f"#!/bin/sh\n{body}\n")
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    is_fallback = starts in ("node", "binary", "nothing")
    command = ["bunx", "markdownlint-cli2@1.2.3"] if is_fallback else [str(launcher)]
    monkeypatch.setattr(
        MarkdownlintPlugin,
        "_get_markdownlint_command",
        lambda *_args, **_kwargs: command,
    )
    options = "--no-warnings --import=data:text/javascript,0"
    monkeypatch.setenv("NODE_OPTIONS", options)
    save = "require('fs').writeFileSync('options', process.env.NODE_OPTIONS);"
    config = save + 'module.exports = {fix: true, globs: ["*.md"]};'
    files = {"package.json": "{}", "a.md": _DIRTY, ".markdownlint-cli2.cjs": config}
    _write(tmp_path, files)

    result, found = _check(tmp_path, ["a.md"])

    assert_that((tmp_path / "a.md").read_text(encoding="utf-8")).is_equal_to(_DIRTY)
    assert_that(found).is_equal_to(["a.md"] if starts == "node" else [])
    assert_that(result.execution_failed).is_equal_to(starts != "node")
    if starts == "node":
        assert_that((tmp_path / "options").read_text()).is_equal_to(options)
    assert_that(result.success).is_false()
