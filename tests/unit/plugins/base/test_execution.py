"""Unit tests for BaseToolPlugin execution-related methods and ExecutionContext."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.models.core.tool_result import ToolResult
from lintro.plugins.base import (
    DEFAULT_EXCLUDE_PATTERNS,
    DEFAULT_TIMEOUT,
    ExecutionContext,
    PreparedExecution,
)
from lintro.utils.path_filtering import walk_files_with_excludes
from lintro.utils.project_detection import (
    _LINTRO_GENERATED_DIRS,
    _VENDOR_SKIP_DIRS,
    _iter_project_files,
)

from .conftest import NoFixPlugin

if TYPE_CHECKING:
    from tests.unit.plugins.conftest import FakeToolPlugin


# =============================================================================
# ExecutionContext Tests
# =============================================================================


def test_execution_context_default_values() -> None:
    """Verify ExecutionContext initializes with expected default values."""
    ctx = ExecutionContext()

    assert_that(ctx.files).is_empty()
    assert_that(ctx.rel_files).is_empty()
    assert_that(ctx.cwd).is_equal_to(str(Path.cwd()))
    assert_that(ctx.early_result).is_none()
    assert_that(ctx.timeout).is_equal_to(DEFAULT_TIMEOUT)


def test_execution_context_should_skip_false_when_no_early_result() -> None:
    """Verify should_skip is False when no early_result is set."""
    ctx = ExecutionContext()

    assert_that(ctx.should_skip).is_false()


def test_execution_context_should_skip_true_when_early_result_set() -> None:
    """Verify should_skip is True when early_result is set."""
    result = ToolResult(name="test", success=True, output="", issues_count=0)
    ctx = ExecutionContext(early_result=result)

    assert_that(ctx.should_skip).is_true()
    assert_that(ctx.early_result).is_instance_of(ToolResult)


# =============================================================================
# BaseToolPlugin.fix Tests
# =============================================================================


def test_fix_raises_not_implemented_when_can_fix_true_but_not_overridden(
    fake_tool_plugin: FakeToolPlugin,
) -> None:
    """Verify fix raises NotImplementedError when can_fix is True but not overridden.

    Args:
        fake_tool_plugin: The fake tool plugin instance to test.
    """
    with pytest.raises(NotImplementedError, match="Subclass must implement"):
        fake_tool_plugin.fix([], {})


def test_fix_raises_not_implemented_when_cannot_fix() -> None:
    """Verify fix raises NotImplementedError when can_fix is False."""
    plugin = NoFixPlugin()

    with pytest.raises(NotImplementedError, match="does not support fixing"):
        plugin.fix([], {})


# =============================================================================
# BaseToolPlugin._validate_paths Tests
# =============================================================================


def test_validate_paths_valid(fake_tool_plugin: FakeToolPlugin, tmp_path: Path) -> None:
    """Verify valid paths pass validation without raising.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
    """
    test_file = tmp_path / "test.py"
    test_file.write_text("print('hello')")

    fake_tool_plugin._validate_paths([str(test_file)])
    # Should not raise


def test_validate_paths_nonexistent_raises(fake_tool_plugin: FakeToolPlugin) -> None:
    """Verify nonexistent path raises FileNotFoundError.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
    """
    with pytest.raises(FileNotFoundError, match="does not exist"):
        fake_tool_plugin._validate_paths(["/nonexistent/path"])


def test_validate_paths_inaccessible_raises(
    fake_tool_plugin: FakeToolPlugin,
    tmp_path: Path,
) -> None:
    """Verify inaccessible path raises PermissionError.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
    """
    test_file = tmp_path / "test.py"
    test_file.write_text("print('hello')")

    with (
        patch("os.access", return_value=False),
        pytest.raises(PermissionError, match="not accessible"),
    ):
        fake_tool_plugin._validate_paths([str(test_file)])


# =============================================================================
# BaseToolPlugin._get_cwd Tests
# =============================================================================


def test_get_cwd_single_file(fake_tool_plugin: FakeToolPlugin, tmp_path: Path) -> None:
    """Verify single file returns its parent directory as cwd.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
    """
    test_file = tmp_path / "test.py"
    test_file.write_text("")

    result = fake_tool_plugin._get_cwd([str(test_file)])

    assert_that(result).is_equal_to(str(tmp_path))


def test_get_cwd_multiple_files_same_directory(
    fake_tool_plugin: FakeToolPlugin,
    tmp_path: Path,
) -> None:
    """Verify multiple files in same directory return that directory as cwd.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
    """
    file1 = tmp_path / "a.py"
    file2 = tmp_path / "b.py"
    file1.write_text("")
    file2.write_text("")

    result = fake_tool_plugin._get_cwd([str(file1), str(file2)])

    assert_that(result).is_equal_to(str(tmp_path))


def test_get_cwd_multiple_files_different_directories(
    fake_tool_plugin: FakeToolPlugin,
    tmp_path: Path,
) -> None:
    """Verify multiple files in different directories return common parent as cwd.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
    """
    dir1 = tmp_path / "src"
    dir2 = tmp_path / "tests"
    dir1.mkdir()
    dir2.mkdir()
    file1 = dir1 / "a.py"
    file2 = dir2 / "b.py"
    file1.write_text("")
    file2.write_text("")

    result = fake_tool_plugin._get_cwd([str(file1), str(file2)])

    assert_that(result).is_equal_to(str(tmp_path))


def test_get_cwd_empty_paths_returns_none(fake_tool_plugin: FakeToolPlugin) -> None:
    """Verify empty paths list returns None.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
    """
    result = fake_tool_plugin._get_cwd([])

    assert_that(result).is_none()


def test_get_execution_cwd_anchors_to_project_root_regardless_of_scope(
    tmp_path: Path,
) -> None:
    """The anchor is the files' project root, identical across input scopes.

    Regression for #1616: walking up from a single file's directory or from the
    whole-repo common ancestor reaches the same project marker, so the path a
    tool sees for a file is stable across file/directory/``.`` invocations.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    from lintro.plugins.file_discovery import get_execution_cwd

    (tmp_path / ".git").mkdir()  # project marker at the root
    nested = tmp_path / "src" / "gen"
    nested.mkdir(parents=True)
    target = nested / "foo.ts"
    target.write_text("const x = 1;\n")

    # Same discovered file, whether reached as a single file or among many.
    single = get_execution_cwd([str(target)])
    among_many = get_execution_cwd([str(target), str(tmp_path / "other.ts")])

    assert_that(Path(single).resolve()).is_equal_to(tmp_path.resolve())
    assert_that(Path(among_many).resolve()).is_equal_to(tmp_path.resolve())


def test_get_execution_cwd_anchors_to_nearest_nested_project_marker(
    tmp_path: Path,
) -> None:
    """A file in a nested project anchors to that project, not the outer repo.

    The nearest marker wins so a tool's own config discovery (e.g. tsconfig for
    a monorepo package) resolves against the project the file belongs to. A file
    scanned together with siblings from the same package therefore shares that
    package's anchor.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    from lintro.plugins.file_discovery import get_execution_cwd

    (tmp_path / ".git").mkdir()  # outer repo root
    pkg = tmp_path / "packages" / "a"
    (pkg / "src").mkdir(parents=True)
    (pkg / "package.json").write_text("{}\n")  # nested project marker
    file_one = pkg / "src" / "foo.ts"
    file_one.write_text("const x = 1;\n")
    file_two = pkg / "src" / "bar.ts"
    file_two.write_text("const y = 2;\n")

    single = get_execution_cwd([str(file_one)])
    both = get_execution_cwd([str(file_one), str(file_two)])

    assert_that(Path(single).resolve()).is_equal_to(pkg.resolve())
    assert_that(Path(both).resolve()).is_equal_to(pkg.resolve())


def test_get_execution_cwd_falls_back_to_common_ancestor_without_marker(
    tmp_path: Path,
) -> None:
    """Without a project marker, the anchor is the files' common ancestor.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    from lintro.plugins.file_discovery import get_execution_cwd

    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    target = nested / "foo.ts"
    target.write_text("const x = 1;\n")

    result = get_execution_cwd([str(target)])

    assert_that(Path(result).resolve()).is_equal_to(nested.resolve())


def test_get_execution_cwd_bounds_marker_search_depth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project marker beyond the depth bound is ignored (falls back).

    Guards against anchoring to a distant unrelated marker, e.g. a
    dotfile-managed ``~/.git`` far above a marker-less working directory.

    Args:
        tmp_path: Pytest temporary directory fixture.
        monkeypatch: Pytest monkeypatch fixture.
    """
    import lintro.plugins.file_discovery as fd

    monkeypatch.setattr(fd, "_PROJECT_ROOT_SEARCH_MAX_DEPTH", 2)
    (tmp_path / ".git").mkdir()  # marker far above the files
    deep = tmp_path / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    target = deep / "foo.ts"
    target.write_text("const x = 1;\n")

    result = fd.get_execution_cwd([str(target)])

    # .git is 4 levels up but the search stops after 2 -> fall back to common.
    assert_that(Path(result).resolve()).is_equal_to(deep.resolve())


# =============================================================================
# BaseToolPlugin._prepare_execution Tests
# =============================================================================


def test_prepare_execution_version_check_fails_returns_early_result(
    fake_tool_plugin: FakeToolPlugin,
) -> None:
    """Verify early result is returned when version check fails.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
    """
    skip_result = ToolResult(
        name="fake-tool",
        success=True,
        output="Version check failed",
        issues_count=0,
        skipped=True,
        skip_reason="Version check failed",
    )

    with (
        patch(
            "lintro.plugins.execution_preparation.discover_files",
            return_value=["/tmp/sample.py"],
        ),
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=skip_result,
        ),
    ):
        ctx = fake_tool_plugin._prepare_execution(["."], {})

        assert_that(ctx.should_skip).is_true()
        assert_that(ctx.early_result).is_equal_to(skip_result)
        assert_that(ctx.early_result).is_instance_of(ToolResult)


def test_prepare_execution_empty_paths_returns_early_result(
    fake_tool_plugin: FakeToolPlugin,
) -> None:
    """Verify early result is returned for empty paths.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
    """
    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        ctx = fake_tool_plugin._prepare_execution([], {})

        assert_that(ctx.should_skip).is_true()


def test_prepare_execution_no_files_found_returns_early_result(
    fake_tool_plugin: FakeToolPlugin,
    tmp_path: Path,
) -> None:
    """Verify early result is returned when no files are found.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
    """
    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch(
            "lintro.plugins.execution_preparation.discover_files",
            return_value=[],
        ),
    ):
        ctx = fake_tool_plugin._prepare_execution([str(tmp_path)], {})

        assert_that(ctx.should_skip).is_true()


def test_prepare_execution_successful_returns_context_with_files(
    fake_tool_plugin: FakeToolPlugin,
    tmp_path: Path,
) -> None:
    """Verify successful preparation returns context with discovered files.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
    """
    test_file = tmp_path / "test.py"
    test_file.write_text("print('hello')")

    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch(
            "lintro.plugins.execution_preparation.discover_files",
            return_value=[str(test_file)],
        ),
    ):
        ctx = fake_tool_plugin._prepare_execution([str(tmp_path)], {})

        assert_that(ctx.should_skip).is_false()
        assert_that(ctx.files).is_length(1)
        assert_that(ctx.files).is_equal_to([str(test_file)])


def test_prepare_execution_cwd_and_rel_files_are_scope_independent(
    fake_tool_plugin: FakeToolPlugin,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cwd and rel_files must not depend on the input path scope.

    Regression for #1616: the tool subprocess is anchored to the project root
    (process cwd), so the path a tool sees for a given file — and thus config
    ``overrides`` keyed on it — is identical whether the user passed a file, a
    directory, or ``.``. Previously the cwd was the commonpath/dirname of the
    discovered files, which varied by scope.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
        monkeypatch: Pytest monkeypatch fixture.
    """
    (tmp_path / ".git").mkdir()  # project marker at the root
    nested = tmp_path / "src" / "gen"
    nested.mkdir(parents=True)
    target = nested / "foo.ts"
    target.write_text("const x = 1;\n")
    monkeypatch.chdir(tmp_path)

    contexts = []
    for scope in (["."], ["src/gen"], ["src/gen/foo.ts"]):
        with (
            patch(
                "lintro.plugins.execution_preparation.verify_tool_version",
                return_value=None,
            ),
            patch(
                "lintro.plugins.execution_preparation.discover_files",
                return_value=[str(target)],
            ),
        ):
            contexts.append(fake_tool_plugin._prepare_execution(scope, {}))

    cwds = {ctx.cwd for ctx in contexts}
    rel_file_sets = {tuple(ctx.rel_files) for ctx in contexts}

    # Identical across all three invocation scopes.
    assert_that(cwds).is_length(1)
    assert_that(rel_file_sets).is_length(1)
    # Anchored to the project root, with the full relative path preserved.
    cwd0 = contexts[0].cwd
    assert_that(cwd0).is_not_none()
    assert_that(Path(str(cwd0)).resolve()).is_equal_to(tmp_path.resolve())
    assert_that(contexts[0].rel_files).is_equal_to(["src/gen/foo.ts"])


# =============================================================================
# BaseToolPlugin._get_executable_command Tests
# =============================================================================


@pytest.mark.parametrize(
    ("tool_name", "expected_contains"),
    [
        pytest.param("ruff", ["-m", "ruff"], id="python_bundled_ruff"),
        pytest.param("pytest", ["-m", "pytest"], id="python_bundled_pytest"),
    ],
)
def test_get_executable_command_python_bundled_tools_fallback(
    fake_tool_plugin: FakeToolPlugin,
    tool_name: str,
    expected_contains: list[str],
) -> None:
    """Verify Python bundled tools fall back to python -m when not in PATH.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tool_name: Name of the tool being tested.
        expected_contains: List of expected substrings in the command.
    """
    with (
        patch("shutil.which", return_value=None),
        patch(
            "lintro.tools.core.command_builders._is_compiled_binary",
            return_value=False,
        ),
    ):
        result = fake_tool_plugin._get_executable_command(tool_name)

    for item in expected_contains:
        assert_that(result).contains(item)


@pytest.mark.parametrize(
    "tool_name",
    [
        pytest.param("ruff", id="python_bundled_ruff"),
        pytest.param("pytest", id="python_bundled_pytest"),
    ],
)
def test_get_executable_command_python_bundled_tools_path_binary_outside_venv(
    fake_tool_plugin: FakeToolPlugin,
    tool_name: str,
) -> None:
    """Verify Python bundled tools prefer PATH binary when outside venv.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tool_name: Name of the tool being tested.
    """
    expected_path = f"/usr/local/bin/{tool_name}"
    # Simulate running outside a venv (prefix == base_prefix)
    with (
        patch("shutil.which", return_value=expected_path),
        patch(
            "lintro.tools.core.command_builders.sys.prefix",
            "/usr/local",
        ),
        patch(
            "lintro.tools.core.command_builders.sys.base_prefix",
            "/usr/local",
        ),
        patch(
            "lintro.tools.core.command_builders._is_compiled_binary",
            return_value=False,
        ),
    ):
        result = fake_tool_plugin._get_executable_command(tool_name)

    assert_that(result).is_equal_to([expected_path])


@pytest.mark.parametrize(
    "tool_name",
    [
        pytest.param("ruff", id="python_bundled_ruff"),
        pytest.param("pytest", id="python_bundled_pytest"),
    ],
)
def test_get_executable_command_python_bundled_tools_python_module_in_venv(
    fake_tool_plugin: FakeToolPlugin,
    tool_name: str,
) -> None:
    """Verify Python bundled tools prefer python -m when tool is in venv bin.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tool_name: Name of the tool being tested.
    """

    # Mock shutil.which to find tool in venv scripts dir but not via PATH
    def which_side_effect(
        name: str,
        path: str | None = None,
    ) -> str | None:
        if path is not None:
            return f"/app/.venv/bin/{name}"  # Found in venv scripts
        return f"/usr/local/bin/{name}"  # Also in PATH

    # Simulate running inside a venv with tool present in venv scripts
    with (
        patch("shutil.which", side_effect=which_side_effect),
        patch(
            "lintro.tools.core.command_builders.sys.prefix",
            "/app/.venv",
        ),
        patch(
            "lintro.tools.core.command_builders.sys.base_prefix",
            "/usr/local",
        ),
        patch(
            "lintro.tools.core.command_builders._is_compiled_binary",
            return_value=False,
        ),
        patch(
            "lintro.tools.core.command_builders.sysconfig.get_path",
            return_value="/app/.venv/bin",
        ),
    ):
        result = fake_tool_plugin._get_executable_command(tool_name)

    # Should return [python_exe, "-m", tool_name] when tool is in venv
    assert_that(result).is_length(3)
    assert_that(result[1]).is_equal_to("-m")
    assert_that(result[2]).is_equal_to(tool_name)


def test_get_executable_command_nodejs_tool_with_bunx(
    fake_tool_plugin: FakeToolPlugin,
    no_local_node_install: None,
) -> None:
    """Verify a Node.js tool on PATH is preferred over bunx (#1811).

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        no_local_node_install: Fixture removing any project-local
            Node install from resolution.
    """
    from lintro.enums.tool_name import ToolName

    with patch("shutil.which", return_value="/usr/bin/markdownlint-cli2"):
        result = fake_tool_plugin._get_executable_command(ToolName.MARKDOWNLINT)

        assert_that(result).is_equal_to(["/usr/bin/markdownlint-cli2"])


def test_get_executable_command_astro_check_with_bunx(
    fake_tool_plugin: FakeToolPlugin,
    no_local_node_install: None,
) -> None:
    """Verify astro-check resolves to the astro binary on PATH.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        no_local_node_install: Fixture removing any project-local Node
            install from resolution.
    """
    with patch("shutil.which", return_value="/usr/bin/astro"):
        result = fake_tool_plugin._get_executable_command("astro-check")

        assert_that(result).is_equal_to(["/usr/bin/astro"])


def test_get_executable_command_vue_tsc_with_bunx(
    fake_tool_plugin: FakeToolPlugin,
    no_local_node_install: None,
) -> None:
    """Verify vue-tsc resolves to the vue-tsc binary on PATH.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        no_local_node_install: Fixture removing any project-local Node
            install from resolution.
    """
    with patch("shutil.which", return_value="/usr/bin/vue-tsc"):
        result = fake_tool_plugin._get_executable_command("vue-tsc")

        assert_that(result).is_equal_to(["/usr/bin/vue-tsc"])


def test_get_executable_command_nodejs_tool_without_bunx(
    fake_tool_plugin: FakeToolPlugin,
    no_local_node_install: None,
) -> None:
    """Verify Node.js tools return tool name when bunx is not available.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        no_local_node_install: Fixture removing any project-local
            Node install from resolution.
    """
    from lintro.enums.tool_name import ToolName

    with patch("shutil.which", return_value=None):
        result = fake_tool_plugin._get_executable_command(ToolName.MARKDOWNLINT)

        assert_that(result).is_equal_to(["markdownlint-cli2"])


def test_get_executable_command_cargo_tool(fake_tool_plugin: FakeToolPlugin) -> None:
    """Verify Rust/Cargo tools return cargo command.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
    """
    result = fake_tool_plugin._get_executable_command("clippy")

    assert_that(result).is_equal_to(["cargo", "clippy"])


def test_get_executable_command_unknown_tool(fake_tool_plugin: FakeToolPlugin) -> None:
    """Verify unknown tools return just the tool name.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
    """
    result = fake_tool_plugin._get_executable_command("unknown-tool")

    assert_that(result).is_equal_to(["unknown-tool"])


# =============================================================================
# Module Constants Tests
# =============================================================================


@pytest.mark.parametrize(
    "pattern",
    [
        pytest.param(".git", id="git_directory"),
        # Directory-anchored: the trailing slash keeps the pattern off source
        # files whose basename contains "cache" (#2379).
        pytest.param("__pycache__/", id="pycache_directory"),
        pytest.param("*.pyc", id="pyc_files"),
        # `terraform init` vendors provider plugins and remote modules under
        # .terraform. Dropping it would hand third-party .tf downloads to
        # checkov, reporting findings nobody in the repository can fix.
        pytest.param(".terraform", id="terraform_vendor_directory"),
    ],
)
def test_default_exclude_patterns_contains_expected_patterns(pattern: str) -> None:
    """Verify DEFAULT_EXCLUDE_PATTERNS contains essential patterns.

    Args:
        pattern: The pattern to check for in DEFAULT_EXCLUDE_PATTERNS.
    """
    assert_that(pattern in DEFAULT_EXCLUDE_PATTERNS).is_true()


def test_default_exclude_patterns_is_not_empty() -> None:
    """Verify DEFAULT_EXCLUDE_PATTERNS is not empty."""
    assert_that(DEFAULT_EXCLUDE_PATTERNS).is_not_empty()


def test_vendored_terraform_is_pruned_by_discovery_and_detection(
    tmp_path: Path,
) -> None:
    """Neither walk reaches a ``.terraform`` download; both must prune it.

    Detection decides whether an IaC tool is selected at all, discovery
    decides which files reach its argv, so a vendored ``terraform init``
    download is only kept away from checkov when both walks skip it. Asserted
    by running the walks rather than by comparing the two constants: a
    refactor that stopped consulting either set would leave a membership
    assertion green while vendored ``.tf`` files reached the scanner.

    Args:
        tmp_path: Temporary project directory.
    """
    vendored = tmp_path / ".terraform" / "modules" / "x"
    vendored.mkdir(parents=True)
    (vendored / "vendored.tf").write_text('resource "aws_s3_bucket" "v" {}\n')
    own = tmp_path / "main.tf"
    own.write_text('output "noop" {\n  value = "ok"\n}\n')

    discovered = walk_files_with_excludes(
        paths=[str(tmp_path)],
        file_patterns=["*.tf"],
        exclude_patterns=list(DEFAULT_EXCLUDE_PATTERNS),
    )
    detected = [str(path) for path in _iter_project_files(tmp_path)]

    assert_that(discovered).is_length(1)
    assert_that(discovered[0]).ends_with("main.tf")
    assert_that([path for path in detected if "vendored.tf" in path]).is_empty()
    assert_that([path for path in detected if path.endswith("main.tf")]).is_length(1)
    # Fast tripwires alongside the behavioural assertions above: these name the
    # exact entry a future edit would have to remove.
    assert_that(DEFAULT_EXCLUDE_PATTERNS).contains(".terraform")
    assert_that(_VENDOR_SKIP_DIRS).contains(".terraform")


def test_directory_excludes_are_mirrored_in_the_detection_prune_set() -> None:
    """Every directory-style discovery exclude is also pruned by detection.

    Detection decides whether a tool is selected at all and discovery decides
    what reaches its argv, so the two prune sets have to agree. Only comments
    held them together, and the behavioural lockstep test above covers
    ``.terraform`` alone. This is the tripwire: dropping an entry from either
    side fails here instead of silently diverging (#2379).
    """
    directory_excludes = {
        pattern.rstrip("/")
        for pattern in DEFAULT_EXCLUDE_PATTERNS
        if pattern.endswith("/") and "/" not in pattern.rstrip("/")
    }
    lintro_output = {
        pattern.rstrip("/").removeprefix("**/.lintro/")
        for pattern in DEFAULT_EXCLUDE_PATTERNS
        if pattern.startswith("**/.lintro/")
    }

    assert_that(directory_excludes).contains(
        ".cache",
        ".terragrunt-cache",
        ".lintro-cache",
    )
    assert_that(sorted(directory_excludes - _VENDOR_SKIP_DIRS)).is_empty()
    # Nested excludes inside `.lintro/` are mirrored by the detection globs.
    assert_that(lintro_output).is_equal_to(set(_LINTRO_GENERATED_DIRS))
    assert_that(
        [
            pattern
            for pattern in DEFAULT_EXCLUDE_PATTERNS
            if "/" in pattern.rstrip("/") and not pattern.startswith("**/.lintro/")
        ],
    ).is_empty()


@pytest.mark.parametrize("base", [".", "packages/pkg"], ids=["root", "nested"])
def test_lintro_output_is_pruned_but_lintro_user_config_is_kept(
    tmp_path: Path,
    base: str,
) -> None:
    """Both walks skip Lintro's generated output but keep files users write.

    Lintro writes per-run reports and an ``.active`` lock under
    ``.lintro/run-*/`` and artifacts under ``.lintro/artifacts/``; an
    all-files scan (Semgrep's script pack) reported that lock as a target
    (#3437). ``.lintro/review-agents/*.md`` is documented user config and
    ``severity-baseline.json`` is kept state, so both stay visible.

    Args:
        tmp_path: Temporary project directory.
        base: Directory holding ``.lintro``, relative to ``tmp_path``.
    """
    lintro_dir = tmp_path / base / ".lintro"
    generated = [
        lintro_dir / "run-20260101-000000" / ".active",
        lintro_dir / "run-20260101-000000" / "report.md",
        lintro_dir / "artifacts" / "json" / "results.json",
    ]
    kept = [
        lintro_dir / "review-agents" / "policy.md",
        lintro_dir / "severity-baseline.json",
        tmp_path / ".lintro-ignore",
        tmp_path / "fmt.sh",
    ]
    for path in generated + kept:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n")

    discovered = walk_files_with_excludes(
        paths=[str(tmp_path)],
        file_patterns=["*"],
        exclude_patterns=list(DEFAULT_EXCLUDE_PATTERNS),
    )
    detected = set(_iter_project_files(tmp_path))

    expected = sorted(str(path) for path in kept)
    assert_that(sorted(str(Path(path)) for path in discovered)).is_equal_to(expected)
    assert_that(sorted(str(path) for path in detected)).is_equal_to(expected)


def test_cache_excludes_skip_directories_but_keep_cache_named_sources(
    tmp_path: Path,
) -> None:
    """Anchor cache excludes on directories, not on basenames (#2379).

    The former ``*cache*`` glob was gitignore-style, so it matched any file
    whose basename contained "cache" as well as the cache directories it was
    meant to prune. Sources such as ``lintro/ai/cache.py`` were then invisible
    to every tool with nothing reporting the skip. The trailing ``/`` in the
    replacement entries is what makes them directory-only, so this asserts both
    halves from one walk.

    Args:
        tmp_path: Temporary project directory.
    """
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    source = tmp_path / "lintro" / "ai"
    source.mkdir(parents=True)
    (source / "cache.py").write_text("VALUE = 1\n")
    lintro_cache_json = tmp_path / ".lintro-cache" / "ai" / "suggestion.json"
    lintro_cache_json.parent.mkdir(parents=True)
    lintro_cache_json.write_text("{}\n")
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_file_cache.py").write_text("VALUE = 2\n")
    for relative in (
        "__pycache__/x.py",
        ".pytest_cache/v/x.py",
        ".ruff_cache/x.py",
        ".mypy_cache/x.py",
        ".cache/x.py",
        ".lintro-cache/ai/x.py",
    ):
        cached = tmp_path / relative
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text("VALUE = 3\n")

    discovered = walk_files_with_excludes(
        paths=[str(tmp_path)],
        file_patterns=["*.py"],
        exclude_patterns=list(DEFAULT_EXCLUDE_PATTERNS),
    )

    relative_paths = sorted(
        str(Path(path).relative_to(tmp_path)) for path in discovered
    )
    assert_that(relative_paths).is_equal_to(
        ["lintro/ai/cache.py", "tests/test_file_cache.py"],
    )
    # Lintro's own cache is not only Python: a *.json scan must not pick up the
    # AI suggestion entries it writes under .lintro-cache/ai either.
    json_discovered = walk_files_with_excludes(
        paths=[str(tmp_path)],
        file_patterns=["*.json"],
        exclude_patterns=list(DEFAULT_EXCLUDE_PATTERNS),
    )
    assert_that(json_discovered).is_empty()


def test_repo_source_files_named_cache_are_discovered_by_the_real_walk() -> None:
    """The seven tracked ``*cache*`` files reach discovery from the repo root.

    Exercises the real walk over this checkout rather than a tmp tree, because
    the regression was reported against these exact tracked paths: every one of
    them sat outside the dogfood gate while ``lintro chk`` still reported a
    clean pass (#2379).
    """
    repo_root = Path(__file__).resolve().parents[4]
    expected = [
        "lintro/ai/cache.py",
        "lintro/utils/file_cache.py",
        "tests/unit/ai/test_cache.py",
        "tests/unit/cli/test_cli_cache_invalidation.py",
        "tests/unit/config/test_config_cwd_cache.py",
        "tests/unit/test_mypy_cache_dir.py",
        "tests/unit/utils/test_file_cache.py",
    ]

    discovered = walk_files_with_excludes(
        paths=[str(repo_root / "lintro"), str(repo_root / "tests")],
        file_patterns=["*.py"],
        exclude_patterns=list(DEFAULT_EXCLUDE_PATTERNS),
    )
    discovered_relative = {
        str(Path(path).resolve().relative_to(repo_root)) for path in discovered
    }

    assert_that(sorted(discovered_relative & set(expected))).is_equal_to(expected)


# =============================================================================
# BaseToolPlugin.prepare Tests
# =============================================================================


def test_prepare_returns_tool_result_when_version_check_fails(
    fake_tool_plugin: FakeToolPlugin,
) -> None:
    """Verify prepare hands back the skip result itself, not a context.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
    """
    skip_result = ToolResult(
        name="fake-tool",
        success=True,
        output="Version check failed",
        issues_count=0,
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=skip_result,
    ):
        prepared = fake_tool_plugin.prepare(paths=["."], options={})

    assert_that(prepared).is_instance_of(ToolResult)
    assert_that(prepared).is_same_as(skip_result)


def test_prepare_returns_tool_result_when_no_files_found(
    fake_tool_plugin: FakeToolPlugin,
    tmp_path: Path,
) -> None:
    """Verify the no-files early exit surfaces as a ToolResult.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
    """
    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch(
            "lintro.plugins.execution_preparation.discover_files",
            return_value=[],
        ),
    ):
        prepared = fake_tool_plugin.prepare(paths=[str(tmp_path)], options={})

    assert_that(prepared).is_instance_of(ToolResult)
    assert_that(cast("ToolResult", prepared).output).is_not_none().contains(
        "found to check",
    )


def test_prepare_returns_context_when_files_are_discovered(
    fake_tool_plugin: FakeToolPlugin,
    tmp_path: Path,
) -> None:
    """Verify prepare returns frozen, fully resolved execution metadata.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
        tmp_path: Pytest temporary directory fixture.
    """
    test_file = tmp_path / "test.py"
    test_file.write_text("print('hello')")

    with (
        patch(
            "lintro.plugins.execution_preparation.verify_tool_version",
            return_value=None,
        ),
        patch(
            "lintro.plugins.execution_preparation.discover_files",
            return_value=[str(test_file)],
        ),
    ):
        prepared = fake_tool_plugin.prepare(paths=[str(tmp_path)], options={})

    assert_that(prepared).is_instance_of(PreparedExecution)
    context = cast("PreparedExecution", prepared)
    assert_that(context.files).is_equal_to([str(test_file)])
    assert_that(context.cwd).is_instance_of(str)
    assert_that(context.timeout).is_equal_to(30.0)


def test_prepare_delegates_to_prepare_execution(
    fake_tool_plugin: FakeToolPlugin,
) -> None:
    """Verify prepare forwards its arguments to the preparation pipeline.

    Args:
        fake_tool_plugin: Fixture providing a FakeToolPlugin instance.
    """
    context = ExecutionContext(
        files=["a.py"],
        rel_files=["a.py"],
        cwd="/project",
        timeout=0.5,
    )

    with patch.object(
        type(fake_tool_plugin),
        "_prepare_execution",
        return_value=context,
    ) as prepare_execution:
        prepared = fake_tool_plugin.prepare(
            paths=["."],
            options={"verbose": True},
            no_files_message="No files to format.",
        )

    assert_that(cast("PreparedExecution", prepared).files).is_equal_to(["a.py"])
    assert_that(cast("PreparedExecution", prepared).cwd).is_equal_to("/project")
    assert_that(cast("PreparedExecution", prepared).timeout).is_equal_to(0.5)
    prepare_execution.assert_called_once_with(
        ["."],
        {"verbose": True},
        no_files_message="No files to format.",
    )
