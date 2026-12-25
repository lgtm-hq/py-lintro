"""Keep the opt-in script pack aligned with declared formatting capabilities."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that

import lintro.rules
from lintro.enums.capability import Cap
from lintro.exceptions.errors import ConfigurationError
from lintro.plugins.file_discovery import discover_files
from lintro.plugins.registry import ToolRegistry
from lintro.rules import available_rule_packs, resolve_rule_pack, rule_pack_info
from lintro.tools.semgrep.definition import SEMGREP_FILE_PATTERNS, SemgrepPlugin
from lintro.tools.semgrep.scan_root import hidden_pack_targets

PACK = "scripts/no-direct-formatter"
OTHER_PACK = "python/none-coercion"
RUNNER_TOKENS = {"bunx", "npx", "uvx", "--yes", "uv", "tool", "run"}


def _invoked_formatter(command: str) -> str:
    """Name the executable a literal example runs once runner prefixes go.

    Args:
        command: Example command line from the pack metadata.

    Returns:
        The executable name without any ``@version`` pin.
    """
    tokens = shlex.split(command)
    while tokens and tokens[0] in RUNNER_TOKENS:
        tokens.pop(0)
    return tokens[0].partition("@")[0] if tokens else ""


def _pack_examples() -> dict[str, str]:
    """Load the formatter examples declared in the pack metadata.

    Returns:
        Example command per formatter name.
    """
    rules = yaml.safe_load(resolve_rule_pack(PACK).read_text(encoding="utf-8"))["rules"]
    return {
        name: command
        for rule in rules
        for name, command in rule["metadata"]["lintro_formatters"].items()
    }


@pytest.mark.parametrize(
    ("command", "formatter"),
    [
        ("black x.py", "black"),
        ("uvx ruff@0.6.0 format x.py", "ruff"),
        ("bunx --yes prettier@3 --write .", "prettier"),
        ("uv tool run black x.py", "black"),
    ],
)
def test_invoked_formatter_reads_past_runners_and_pins(
    command: str,
    formatter: str,
) -> None:
    """The example check names the formatter, so a swapped example cannot pass.

    Args:
        command: Literal command line.
        formatter: Executable it runs.
    """
    assert_that(_invoked_formatter(command)).is_equal_to(formatter)


@pytest.mark.parametrize(("name", "command"), sorted(_pack_examples().items()))
def test_each_example_runs_its_own_formatter(name: str, command: str) -> None:
    """A ``ruff:`` entry holding ``black x.py`` would match but prove nothing.

    Args:
        name: Formatter key in the pack metadata.
        command: Example command declared for that key.
    """
    assert_that(_invoked_formatter(command)).described_as(name).is_equal_to(name)


def test_pack_metadata_drives_discovery_and_anchoring() -> None:
    """Pack flags come from YAML, not from a pack name hard-coded in the plugin."""
    scripts = rule_pack_info(PACK)
    other = rule_pack_info(OTHER_PACK)
    assert_that(scripts.discover_all_files).is_true()
    assert_that(scripts.anchored_directories).is_equal_to(("scripts/",))
    assert_that(scripts.rule_ids).contains(
        "lintro.scripts.no-direct-formatter.native-command",
    )
    assert_that(other.discover_all_files).is_false()
    assert_that(other.anchored_directories).is_empty()
    plugin = SemgrepPlugin()
    plugin.set_options(rule_packs=[OTHER_PACK])
    assert_that(plugin.definition.file_patterns).is_equal_to(SEMGREP_FILE_PATTERNS)
    plugin.set_options(rule_packs=[OTHER_PACK, PACK])
    assert_that(plugin.definition.file_patterns).is_equal_to(["*"])


def test_definition_reads_skip_pack_validation_until_packs_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated reads reuse the definition; a changed selection is validated again.

    Args:
        tmp_path: Empty rules directory that no pack name resolves in.
        monkeypatch: Point pack resolution at the empty directory.
    """
    plugin = SemgrepPlugin()
    plugin.set_options(rule_packs=[PACK])
    first = plugin.definition
    # With no packs installed, any validation or rules-directory glob would raise.
    monkeypatch.setattr(lintro.rules, "_RULES_ROOT", tmp_path)
    for _ in range(3):
        assert_that(plugin.definition).is_same_as(first)
    assert_that(first.file_patterns).is_equal_to(["*"])
    plugin.options["rule_packs"] = [OTHER_PACK]
    assert_that(lambda: plugin.definition).raises(ConfigurationError).when_called_with()


@pytest.mark.parametrize(
    ("packs", "marker"),
    [
        ([PACK], "pyproject.toml"),
        ([PACK], ".git"),
        ([OTHER_PACK], None),
        ([], None),
    ],
    ids=["pyproject", "git", "unanchored-pack", "no-packs"],
)
def test_nothing_is_hidden_with_a_marker_or_without_directory_packs(
    tmp_path: Path,
    packs: list[str],
    marker: str | None,
) -> None:
    """A marker, or no directory-scoped pack, never makes a run incomplete.

    Args:
        tmp_path: Holds the working directory.
        packs: Enabled packs.
        marker: Project marker created in the working directory, if any.
    """
    cwd = tmp_path / "scripts"
    cwd.mkdir()
    if marker is not None:
        (cwd / marker).touch()
    reason = hidden_pack_targets(
        packs=packs,
        cwd=str(cwd),
        files=["fmt.sh"],
        scopes=[str(cwd)],
    )
    assert_that(reason).is_none()


@pytest.mark.parametrize(
    ("run_from", "scope", "cwd", "files", "hidden"),
    [
        ("tree", "scripts", "scripts", ["fmt.sh", "lib/a.sh"], 2),
        ("tree", "scripts", "scripts/sub", ["fmt.sh"], 1),
        ("tree", "scripts/sub", "scripts/sub", ["fmt.sh"], 1),
        ("tree", "scripts/sub/fmt.sh", "scripts/sub", ["fmt.sh"], 1),
        ("tree/scripts", ".", "scripts/sub", ["fmt.sh"], 1),
        ("tree/scripts", "sub", "scripts/sub", ["fmt.sh"], 1),
        ("tree", "scripts", "scripts", ["nested/scripts/a.sh"], 0),
        ("tree", ".", ".", ["scripts/fmt.sh"], 0),
        ("tree/scripts/repo/pkg", ".", "scripts/repo/pkg", ["src/a.py"], 0),
        ("tree", ".", "scripts/sub", ["fmt.sh"], 1),
        ("tree", "tools/scripts", "tools", ["scripts"], 0),
    ],
    ids=[
        "cwd-is-scripts",
        "scripts-scope-nested-cwd",
        "typed-scripts-sub",
        "typed-file-under-scripts",
        "inside-scripts-nested-cwd",
        "invocation-directory-is-scripts",
        "pack-directory-visible-below-cwd",
        "cwd-above-scripts",
        "unrelated-scripts-ancestor",
        "dot-scope-nested-cwd",
        "typed-file-named-scripts",
    ],
)
def test_hidden_targets_need_a_pack_directory_in_scope_above_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    run_from: str,
    scope: str,
    cwd: str,
    files: list[str],
    hidden: int,
) -> None:
    """A pack directory hides files only between the scan scope and cwd.

    Args:
        tmp_path: Root of a marker-less tree.
        monkeypatch: Sets the directory lintro was started in.
        run_from: Directory, relative to ``tmp_path``, lintro was started in.
        scope: Path the user asked lintro to scan, relative to ``run_from``.
        cwd: Semgrep's working directory, relative to ``tmp_path / "tree"``.
        files: Targets relative to ``cwd``.
        hidden: Targets the pack cannot match.
    """
    root = tmp_path / "tree" / cwd
    for path in files:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("black x.py\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path / run_from)
    reason = hidden_pack_targets(
        packs=[PACK],
        cwd=str(root),
        files=files,
        scopes=[scope],
    )
    if hidden:
        assert_that(reason).is_not_none().contains(
            PACK,
            f"{hidden} file(s) under scripts/ were not checked",
            f"(first: {files[0]})",
            str(root),
            "pyproject.toml",
        )
    else:
        assert_that(reason).is_none()


@pytest.mark.parametrize(
    ("started", "scopes", "hidden"),
    [
        ("elsewhere", ["scripts/repo/pkg"], False),
        (".", ["scripts/repo/pkg"], True),
        ("scripts/repo/pkg/src", ["scripts"], True),
        ("elsewhere", ["scripts", "scripts/repo/pkg"], True),
    ],
    ids=[
        "outside-invocation-directory",
        "below-invocation-directory",
        "scope-above-invocation-directory",
        "widest-covering-scope",
    ],
)
def test_absolute_scopes_count_directories_from_their_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: str,
    scopes: list[str],
    hidden: bool,
) -> None:
    """An absolute scan path starts at the invocation directory or its own root.

    Args:
        tmp_path: Holds a marker-less checkout below a ``scripts`` directory.
        monkeypatch: Sets the directory lintro was started in.
        started: Invocation directory, relative to ``tmp_path``.
        scopes: Scanned directories, relative to ``tmp_path``, passed absolute.
        hidden: Whether ``scripts`` lies in scope above Semgrep's cwd.
    """
    package = tmp_path / "scripts" / "repo" / "pkg"
    (package / "src").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / started)
    reason = hidden_pack_targets(
        packs=[PACK],
        cwd=str(package),
        files=["src/a.py"],
        scopes=[str(tmp_path / scope) for scope in scopes],
    )
    if hidden:
        assert_that(reason).is_not_none().contains(
            "1 file(s) under scripts/ were not checked",
        )
    else:
        assert_that(reason).is_none()


def test_target_outside_every_scope_falls_back_to_cwd(tmp_path: Path) -> None:
    """Without a covering scope, a ``scripts`` working directory still counts.

    Args:
        tmp_path: Holds the marker-less working directory.
    """
    cwd = tmp_path / "scripts"
    cwd.mkdir()
    reason = hidden_pack_targets(
        packs=[PACK],
        cwd=str(cwd),
        files=["fmt.sh"],
        scopes=[],
    )
    assert_that(reason).is_not_none().contains(
        "1 file(s) under scripts/ were not checked",
    )


def test_pack_tracks_builtin_format_claimants() -> None:
    """Adding or removing FORMAT requires updating executable pack examples."""
    declared = {
        name
        for name, definition in ToolRegistry.get_definitions().items()
        if ToolRegistry.get_origin(name) == ToolRegistry.BUILTIN_ORIGIN
        and any(Cap.FORMAT in claim.capabilities for claim in definition.claims)
    }
    assert_that(set(_pack_examples())).is_equal_to(declared)
    assert_that(available_rule_packs()).contains(PACK)


@pytest.mark.parametrize("selected", [False, True], ids=["default-off", "opt-in"])
def test_pack_discovers_scripts_only_after_opt_in(
    tmp_path: Path,
    selected: bool,
) -> None:
    """Makefiles and extensionless scripts reach the engine only when selected.

    Args:
        tmp_path: Temporary candidate tree.
        selected: Whether to enable the script pack.
    """
    script = tmp_path / "scripts" / "generate"
    script.parent.mkdir()
    makefile = tmp_path / "Makefile"
    module = tmp_path / "build.mjs"
    for path in (script, makefile, module):
        path.write_text("black generated.py\n", encoding="utf-8")
    plugin = SemgrepPlugin()
    if selected:
        plugin.set_options(rule_packs=[PACK])
    files = discover_files([str(tmp_path)], plugin.definition, [])
    expected = {str(script), str(makefile), str(module)} if selected else set()
    assert_that(set(files)).is_equal_to(expected)

    plugin.reset_options()
    assert_that(discover_files([str(tmp_path)], plugin.definition, [])).is_empty()


@pytest.mark.parametrize(
    ("files", "hidden"),
    [
        (["build.mjs"], None),
        (["Makefile"], None),
        (["lib/build.mjs", "Makefile"], None),
        (["fmt.sh"], "fmt.sh"),
        (["Makefile", "build.mjs", "fmt.sh"], "fmt.sh"),
    ],
    ids=["mjs", "makefile", "nested", "shell", "mixed"],
)
def test_files_matched_by_name_are_not_hidden(
    tmp_path: Path,
    files: list[str],
    hidden: str | None,
) -> None:
    """Only files that need the ``scripts`` directory to match are hidden.

    Args:
        tmp_path: Holds the marker-less working directory.
        files: Targets relative to the ``scripts`` directory.
        hidden: The one target the pack cannot match, if any.
    """
    cwd = tmp_path / "scripts"
    cwd.mkdir()
    reason = hidden_pack_targets(
        packs=[PACK],
        cwd=str(cwd),
        files=files,
        scopes=[str(cwd)],
    )
    if hidden is None:
        assert_that(reason).is_none()
    else:
        assert_that(reason).is_not_none().contains("1 file(s)", f"(first: {hidden})")
