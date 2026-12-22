"""Unit tests for tsc plugin execution."""

from __future__ import annotations

import json
import subprocess  # nosec B404 - subprocess is used to drive the tool/CLI under test; invocations use shell=False
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.tools.tsc.definition import TscPlugin
from tests.test_samples_helpers import copy_sample

# =============================================================================
# Tests for TscPlugin.check method
# =============================================================================


def test_check_with_mocked_subprocess_success(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Check returns success when no issues found.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "typescript",
        "tsc",
        "tsc_const_x_clean.ts",
        dest_name="main.ts",
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            tsc_plugin,
            "_run_subprocess",
            return_value=(True, ""),
        ):
            result = tsc_plugin.check([str(test_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_check_with_mocked_subprocess_issues(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Check returns issues when tsc finds type errors.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "typescript",
        "tsc",
        "tsc_const_x_string.ts",
        dest_name="main.ts",
    )

    tsc_output = f"{test_file}(1,7): error TS2322: Type 'string' is not assignable to type 'number'."

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            tsc_plugin,
            "_run_subprocess",
            return_value=(False, tsc_output),
        ):
            result = tsc_plugin.check([str(test_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_greater_than(0)


def test_check_with_timeout(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Check handles timeout correctly.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "typescript",
        "tsc",
        "tsc_const_x_clean.ts",
        dest_name="main.ts",
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            tsc_plugin,
            "_run_subprocess",
            side_effect=subprocess.TimeoutExpired(cmd=["tsc"], timeout=60),
        ):
            result = tsc_plugin.check([str(test_file)], {})

    assert_that(result.success).is_false()
    # A timeout is an execution failure, not a lint finding (#1768).
    assert_that(result.timed_out).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_check_with_no_typescript_files(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Check returns success when no TypeScript files found.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    non_ts_file = tmp_path / "test.txt"
    non_ts_file.write_text("Not a TypeScript file")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        result = tsc_plugin.check([str(non_ts_file)], {})

    assert_that(result.success).is_true()
    assert_that(result.output).is_not_none().contains(
        "No .ts/.tsx/.mts/.cts/.js/.mjs/.cjs/.jsx files",
    )


def test_check_parses_multiple_issues(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Check correctly parses multiple issues from output.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    test_file = copy_sample(
        tmp_path,
        "tools",
        "typescript",
        "tsc",
        "tsc_dual_type_errors.ts",
        dest_name="main.ts",
    )

    tsc_output = f"""{test_file}(1,7): error TS2322: Type 'string' is not assignable to type 'number'.
{test_file}(2,7): error TS2322: Type 'number' is not assignable to type 'string'."""

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            tsc_plugin,
            "_run_subprocess",
            return_value=(False, tsc_output),
        ):
            result = tsc_plugin.check([str(test_file)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_equal_to(2)


# =============================================================================
# Tests for issue #851 — respect tsconfig include/exclude
# =============================================================================


def test_check_respects_tsconfig_include(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """When tsconfig has explicit include, no temp config is created.

    The plugin should run tsc -p <tsconfig> directly, respecting the
    project's scoping rather than overriding it with all discovered files.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    # Create tsconfig with explicit include at the project root
    tsconfig = tmp_path / "tsconfig.json"
    tsconfig.write_text(
        json.dumps({"include": ["*.ts"], "compilerOptions": {"strict": True}}),
    )

    # Create a .ts file alongside the tsconfig
    test_file = copy_sample(
        tmp_path,
        "tools",
        "typescript",
        "tsc",
        "tsc_const_x_clean.ts",
        dest_name="app.ts",
    )

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            tsc_plugin,
            "_run_subprocess",
            return_value=(True, ""),
        ) as mock_run:
            result = tsc_plugin.check([str(test_file)], {})

    assert_that(result.success).is_true()

    # Verify --project points to the real tsconfig (not a temp file)
    cmd = mock_run.call_args[1].get("cmd") or mock_run.call_args[0][0]
    project_idx = cmd.index("--project")
    project_arg = cmd[project_idx + 1]
    assert_that(project_arg).is_equal_to(str(tsconfig.resolve()))


def test_check_creates_temp_when_no_include(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """When tsconfig has no include, temp config is created (backward compat).

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    # Create tsconfig WITHOUT include
    tsconfig = tmp_path / "tsconfig.json"
    tsconfig.write_text(
        json.dumps({"compilerOptions": {"strict": True}}),
    )

    test_file = copy_sample(
        tmp_path,
        "tools",
        "typescript",
        "tsc",
        "tsc_const_x_clean.ts",
        dest_name="app.ts",
    )

    temp_created = False
    original_create = tsc_plugin._create_temp_tsconfig

    def spy_create(*args: Any, **kwargs: Any) -> Path:
        nonlocal temp_created
        temp_created = True
        return original_create(*args, **kwargs)

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(
            tsc_plugin,
            "_create_temp_tsconfig",
            side_effect=spy_create,
        ):
            with patch.object(
                tsc_plugin,
                "_run_subprocess",
                return_value=(True, ""),
            ):
                tsc_plugin.check([str(test_file)], {})

    assert_that(temp_created).is_true()


# =============================================================================
# Tests for multi-project support
# =============================================================================


def test_check_multi_project_runs_per_project(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """When multiple tsconfigs found, tsc runs once per project.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    # Create monorepo with two sub-projects
    api_dir = tmp_path / "packages" / "api"
    web_dir = tmp_path / "packages" / "web"
    api_dir.mkdir(parents=True)
    web_dir.mkdir(parents=True)

    (api_dir / "tsconfig.json").write_text(
        json.dumps({"include": ["src/**/*.ts"]}),
    )
    (web_dir / "tsconfig.json").write_text(
        json.dumps({"include": ["src/**/*.ts"]}),
    )
    (tmp_path / "tsconfig.json").write_text(
        json.dumps(
            {
                "references": [
                    {"path": "./packages/api"},
                    {"path": "./packages/web"},
                ],
            },
        ),
    )

    # Create test files
    (api_dir / "src").mkdir()
    (web_dir / "src").mkdir()
    copy_sample(
        api_dir / "src",
        "tools",
        "typescript",
        "tsc",
        "tsc_const_x_clean.ts",
        dest_name="server.ts",
    )
    copy_sample(
        web_dir / "src",
        "tools",
        "typescript",
        "tsc",
        "tsc_const_y_hello.ts",
        dest_name="app.ts",
    )

    run_count = 0
    observed_cwds: list[str] = []

    def mock_run(
        cmd: list[str],
        timeout: float = 60,
        cwd: str | None = None,
        **kwargs: object,
    ) -> tuple[bool, str]:
        nonlocal run_count
        run_count += 1
        if cwd:
            observed_cwds.append(cwd)
        return (True, "")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(tsc_plugin, "_run_subprocess", side_effect=mock_run):
            result = tsc_plugin.check([str(tmp_path)], {})

    assert_that(result.success).is_true()
    # Should run at least twice (once per sub-project)
    assert_that(run_count).is_greater_than_or_equal_to(2)
    # Each sub-project directory should have been used as the working directory
    api_cwd = str(api_dir.resolve())
    web_cwd = str(web_dir.resolve())
    assert_that(observed_cwds).contains(api_cwd)
    assert_that(observed_cwds).contains(web_cwd)


def test_check_multi_project_aggregates_issues(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Multi-project mode aggregates issues across sub-projects.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    api_dir = tmp_path / "packages" / "api"
    web_dir = tmp_path / "packages" / "web"
    api_dir.mkdir(parents=True)
    web_dir.mkdir(parents=True)

    (api_dir / "tsconfig.json").write_text(
        json.dumps({"include": ["src/**/*.ts"]}),
    )
    (web_dir / "tsconfig.json").write_text(
        json.dumps({"include": ["src/**/*.ts"]}),
    )
    (tmp_path / "tsconfig.json").write_text(
        json.dumps(
            {
                "references": [
                    {"path": "./packages/api"},
                    {"path": "./packages/web"},
                ],
            },
        ),
    )

    (api_dir / "src").mkdir()
    (web_dir / "src").mkdir()
    api_file = copy_sample(
        api_dir / "src",
        "tools",
        "typescript",
        "tsc",
        "tsc_const_x_clean.ts",
        dest_name="server.ts",
    )
    web_file = copy_sample(
        web_dir / "src",
        "tools",
        "typescript",
        "tsc",
        "tsc_const_y_hello.ts",
        dest_name="app.ts",
    )

    def mock_run(
        cmd: list[str],
        timeout: float = 60,
        cwd: str | None = None,
        **kwargs: object,
    ) -> tuple[bool, str]:
        # Return one error per project
        if cwd and "api" in cwd:
            return (False, f"{api_file}(1,7): error TS2322: Type mismatch.")
        return (False, f"{web_file}(1,7): error TS2322: Type mismatch.")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(tsc_plugin, "_run_subprocess", side_effect=mock_run):
            result = tsc_plugin.check([str(tmp_path)], {})

    assert_that(result.success).is_false()
    assert_that(result.issues_count).is_greater_than_or_equal_to(2)


# =============================================================================
# Tests for TscPlugin.fix method
# =============================================================================


def test_fix_raises_not_implemented(tsc_plugin: TscPlugin) -> None:
    """Fix raises NotImplementedError.

    Args:
        tsc_plugin: The TscPlugin instance to test.
    """
    with pytest.raises(NotImplementedError, match="cannot automatically fix"):
        tsc_plugin.fix(paths=["src"], options={})


# =============================================================================
# _resolve_base_tsconfig: a project option naming a directory
# =============================================================================


@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_resolve_base_tsconfig_maps_project_directory_to_its_tsconfig(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
    absolute: bool,
) -> None:
    """A ``project`` directory resolves to the ``tsconfig.json`` inside it.

    tsc accepts a directory for ``--project``; callers that parse the base
    tsconfig need the file, not the directory.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
        absolute: Whether the project option is an absolute path.
    """
    from lintro.tools.ts_checker.execution import _resolve_base_tsconfig

    tsconfig = tmp_path / "typed" / "tsconfig.json"
    tsconfig.parent.mkdir()
    tsconfig.write_text("{}", encoding="utf-8")
    project = str(tsconfig.parent) if absolute else "typed"

    resolved = _resolve_base_tsconfig(
        tsc_plugin,
        tmp_path,
        discovered_tsconfig=None,
        explicit_project=project,
    )

    assert_that(resolved).is_not_none()
    assert_that(str(resolved)).is_equal_to(str(tsconfig.resolve()))


def test_ancestor_lookup_keeps_a_link_beside_its_discovered_target(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """An ancestor link to a discovered tsconfig is added as its own project.

    ``tsconfig.json`` links to ``pkg/tsconfig.json``. Both resolve to the
    same file, but tsc reads the link from the root, so ``ok.js`` needs the
    root project even though ``pkg/tsconfig.json`` was already discovered.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    from lintro.tools.ts_checker.execution import _with_ancestor_tsconfigs
    from lintro.utils.tsconfig import resolve_extends_chain

    root = tmp_path.resolve()
    target = root / "pkg" / "tsconfig.json"
    target.parent.mkdir()
    target.write_text("{}", encoding="utf-8")
    (root / "tsconfig.json").symlink_to(Path("pkg") / "tsconfig.json")
    (root / "ok.js").write_text("const ok = 1;\n", encoding="utf-8")

    result = _with_ancestor_tsconfigs(
        tsc_plugin,
        root,
        [str(root / "ok.js")],
        [resolve_extends_chain(target)],
    )

    assert_that([info.project_dir for info in result]).is_equal_to(
        [root / "pkg", root],
    )


def test_multi_project_rebases_paths_inside_a_symlinked_workspace(
    tsc_plugin: TscPlugin,
    tmp_path: Path,
) -> None:
    """Issues stay inside a workspace that is reached through a symlink.

    ``ws_link`` links to ``real_ws``, which holds the ``pkg`` and ``other``
    projects. tsc runs in the resolved ``real_ws/pkg`` and prints ``bad.js``
    relative to it. The invocation directory keeps the link, so rebasing
    against it unresolved named ``../real_ws/pkg/bad.js``.

    Args:
        tsc_plugin: The TscPlugin instance to test.
        tmp_path: Temporary directory path for test files.
    """
    real = tmp_path.resolve() / "real_ws"
    for name in ("pkg", "other"):
        (real / name).mkdir(parents=True)
        (real / name / "tsconfig.json").write_text(
            json.dumps({"compilerOptions": {"checkJs": True}}),
            encoding="utf-8",
        )
    (real / "pkg" / "bad.js").write_text("const x = 1;\n", encoding="utf-8")
    (real / "other" / "ok.js").write_text("const y = 1;\n", encoding="utf-8")
    link = tmp_path / "ws_link"
    link.symlink_to(real, target_is_directory=True)

    def mock_run(
        cmd: list[str],
        timeout: float = 60,
        cwd: str | None = None,
        **kwargs: object,
    ) -> tuple[bool, str]:
        if cwd is not None and Path(cwd).name == "pkg":
            return (False, "bad.js(1,7): error TS2322: Type mismatch.")
        return (True, "")

    with patch(
        "lintro.plugins.execution_preparation.verify_tool_version",
        return_value=None,
    ):
        with patch.object(tsc_plugin, "_run_subprocess", side_effect=mock_run):
            result = tsc_plugin.check([str(link)], {})

    assert_that(
        [Path(issue.file).as_posix() for issue in result.issues or []],
    ).is_equal_to(["pkg/bad.js"])
