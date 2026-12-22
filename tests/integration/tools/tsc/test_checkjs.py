"""Integration tests for tsc on JSDoc-typed JavaScript (issue #1185).

Every test drives ``TscPlugin.check`` against a real ``tsc`` and a project
written to ``tmp_path``. JavaScript reaches tsc only when the tsconfig that
governs it enables ``checkJs``; the decision is made per tsconfig, so one
package's setting never widens what a sibling package checks.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - the tests patch tsc's subprocess runner
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.tools.tsc.definition import TscPlugin
from tests.integration._tools import require_tool

pytestmark = require_tool("tsc")

#: JSDoc says ``number`` but the value is a string: tsc reports TS2322.
_BAD_JS = "/** @type {number} */\nconst x = 'not-a-number';\nvoid x;\n"
#: The same shape with a matching value: tsc reports nothing.
_CLEAN_JS = "/** @type {number} */\nconst x = 1;\nvoid x;\n"
#: A TypeScript type error tsc reports as TS2322.
_BAD_TS = "const y: number = 'not-a-number';\nexport { y };\n"
#: ``checkJs`` with the options a real JSDoc project would set.
_CHECK_JS = {"strict": True, "checkJs": True, "noEmit": True, "jsx": "preserve"}


def _write(path: Path, content: str | dict[str, Any]) -> Path:
    """Write a source file or a JSON tsconfig, creating parent directories.

    Args:
        path: File to write.
        content: Text for a source file, or a dict serialised as JSON.

    Returns:
        The written path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text, encoding="utf-8")
    return path


def _issue_files(result: Any) -> list[str]:
    """Return the file name of every issue in a result.

    Args:
        result: ToolResult returned by ``check``.

    Returns:
        File names (not paths) the issues point at.
    """
    return [Path(issue.file).name for issue in result.issues or []]


@pytest.mark.parametrize("suffix", [".js", ".mjs", ".cjs", ".jsx"])
def test_checkjs_reports_jsdoc_type_errors(tmp_path: Path, suffix: str) -> None:
    """A JS-only project with checkJs reports JSDoc type errors.

    Args:
        tmp_path: Temporary project directory.
        suffix: JavaScript file extension under test.
    """
    _write(tmp_path / "tsconfig.json", {"compilerOptions": _CHECK_JS})
    _write(tmp_path / f"bad{suffix}", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.no_files).is_false()
    assert_that(result.success).is_false()
    assert_that(_issue_files(result)).contains(f"bad{suffix}")


def test_checkjs_passes_clean_javascript(tmp_path: Path) -> None:
    """Correctly typed JavaScript under checkJs passes with no findings.

    Args:
        tmp_path: Temporary project directory.
    """
    _write(tmp_path / "tsconfig.json", {"compilerOptions": _CHECK_JS})
    js_file = _write(tmp_path / "clean.js", _CLEAN_JS)

    result = TscPlugin().check([str(js_file)], {})

    assert_that(result.no_files).is_false()
    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


@pytest.mark.parametrize(
    "compiler_options",
    [
        {"strict": True, "allowJs": True, "noEmit": True},
        {"strict": True, "allowJs": True, "checkJs": False, "noEmit": True},
        {"strict": True, "noEmit": True},
    ],
    ids=["allowjs-only", "checkjs-false", "checkjs-absent"],
)
def test_javascript_without_checkjs_runs_no_tsc(
    tmp_path: Path,
    compiler_options: dict[str, Any],
) -> None:
    """A JS-only project whose tsconfig does not enable checkJs is not checked.

    Args:
        tmp_path: Temporary project directory.
        compiler_options: ``compilerOptions`` that leave checkJs off.
    """
    _write(tmp_path / "tsconfig.json", {"compilerOptions": compiler_options})
    _write(tmp_path / "bad.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.no_files).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(result.output).contains("checkJs")


def test_ts_check_pragma_without_checkjs_is_not_honoured(tmp_path: Path) -> None:
    """A ``// @ts-check`` file needs checkJs in its tsconfig to be checked.

    Per-file pragma discovery is out of scope for #1185; this pins it.

    Args:
        tmp_path: Temporary project directory.
    """
    _write(tmp_path / "tsconfig.json", {"compilerOptions": {"strict": True}})
    _write(tmp_path / "pragma.js", f"// @ts-check\n{_BAD_JS}")

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.no_files).is_true()


def test_checkjs_is_gated_per_sibling_package(tmp_path: Path) -> None:
    """One package's checkJs never enables JavaScript checks in a sibling.

    The sibling packages hold only JavaScript, so tsc must not run for them
    at all: no per-package section appears in the output.

    Args:
        tmp_path: Temporary monorepo root.
    """
    packages = tmp_path / "packages"
    _write(packages / "typed" / "tsconfig.json", {"compilerOptions": _CHECK_JS})
    _write(packages / "typed" / "typed_bad.js", _BAD_JS)
    _write(
        packages / "plain" / "tsconfig.json",
        {"compilerOptions": {"strict": True, "allowJs": True, "noEmit": True}},
    )
    _write(packages / "plain" / "plain_bad.js", _BAD_JS)
    _write(packages / "unset" / "tsconfig.json", {"compilerOptions": {}})
    _write(packages / "unset" / "unset_bad.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(_issue_files(result)).is_equal_to(["typed_bad.js"])
    assert_that(result.output).contains("typed")
    assert_that(result.output).does_not_contain("plain")
    assert_that(result.output).does_not_contain("unset")


def test_sibling_without_checkjs_alone_runs_no_tsc(tmp_path: Path) -> None:
    """Targeting only the package without checkJs runs no tsc at all.

    Args:
        tmp_path: Temporary monorepo root.
    """
    packages = tmp_path / "packages"
    _write(packages / "typed" / "tsconfig.json", {"compilerOptions": _CHECK_JS})
    _write(packages / "typed" / "typed_bad.js", _BAD_JS)
    _write(packages / "plain" / "tsconfig.json", {"compilerOptions": {}})
    plain_js = _write(packages / "plain" / "plain_bad.js", _BAD_JS)

    result = TscPlugin().check([str(plain_js)], {})

    assert_that(result.no_files).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_mixed_typescript_and_javascript_with_checkjs(tmp_path: Path) -> None:
    """A mixed project with checkJs reports findings from both file kinds.

    Args:
        tmp_path: Temporary project directory.
    """
    _write(tmp_path / "tsconfig.json", {"compilerOptions": _CHECK_JS})
    _write(tmp_path / "typed.ts", _BAD_TS)
    _write(tmp_path / "jsdoc.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(_issue_files(result)).contains("typed.ts", "jsdoc.js")


@pytest.mark.parametrize(
    "tsconfig",
    [{"compilerOptions": {"strict": True}}, None],
    ids=["compiler-options-only", "no-tsconfig"],
)
def test_mixed_project_without_checkjs_checks_only_typescript(
    tmp_path: Path,
    tsconfig: dict[str, Any] | None,
) -> None:
    """Without checkJs, JavaScript is not handed to tsc next to TypeScript.

    Passing a ``.js`` file to tsc without ``allowJs`` makes it fail with
    TS6504; dropping it keeps the TypeScript check intact.

    Args:
        tmp_path: Temporary project directory.
        tsconfig: Project tsconfig, or ``None`` for a project without one.
    """
    if tsconfig is not None:
        _write(tmp_path / "tsconfig.json", tsconfig)
    _write(tmp_path / "typed.ts", _BAD_TS)
    _write(tmp_path / "jsdoc.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(_issue_files(result)).is_equal_to(["typed.ts"])
    assert_that(result.output or "").does_not_contain("TS6504")


def test_javascript_input_with_use_project_files_runs_native_project(
    tmp_path: Path,
) -> None:
    """With ``use_project_files`` the tsconfig selects files, even from JS input.

    Args:
        tmp_path: Temporary project directory.
    """
    _write(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {"strict": True}, "include": ["*.ts"]},
    )
    _write(tmp_path / "bad.ts", _BAD_TS)
    js_file = _write(tmp_path / "plain.js", _CLEAN_JS)

    result = TscPlugin().check([str(js_file)], {"use_project_files": True})

    assert_that(_issue_files(result)).contains("bad.ts")


def test_unresolved_extends_keeps_javascript(tmp_path: Path) -> None:
    """A tsconfig whose ``extends`` cannot be resolved still runs tsc.

    The missing parent may enable checkJs once installed, so gating fails
    closed and tsc reports the broken configuration instead of a silent pass.

    Args:
        tmp_path: Temporary project directory.
    """
    _write(
        tmp_path / "tsconfig.json",
        {"extends": "@example/missing-config/tsconfig.json"},
    )
    _write(tmp_path / "bad.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.no_files).is_false()
    assert_that(result.success).is_false()


def test_single_nested_checkjs_config_skips_unconfigured_sibling(
    tmp_path: Path,
) -> None:
    """A lone nested checkJs tsconfig does not enable JavaScript beside it.

    Only one tsconfig is discovered, so every input used to fall under it.
    JavaScript outside that tsconfig's directory has no tsconfig governing
    it and must be dropped, while TypeScript there is still checked.

    Args:
        tmp_path: Temporary project root with no root tsconfig.
    """
    _write(tmp_path / "typed" / "tsconfig.json", {"compilerOptions": _CHECK_JS})
    _write(tmp_path / "typed" / "ok.js", _CLEAN_JS)
    _write(tmp_path / "plain" / "bad.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.no_files).is_false()
    assert_that(_issue_files(result)).does_not_contain("bad.js")
    assert_that(result.success).is_true()


def test_single_nested_checkjs_config_still_checks_sibling_typescript(
    tmp_path: Path,
) -> None:
    """TypeScript outside the lone nested tsconfig keeps being checked.

    Args:
        tmp_path: Temporary project root with no root tsconfig.
    """
    _write(tmp_path / "typed" / "tsconfig.json", {"compilerOptions": _CHECK_JS})
    _write(tmp_path / "typed" / "ok.js", _CLEAN_JS)
    _write(tmp_path / "plain" / "bad.js", _BAD_JS)
    _write(tmp_path / "plain" / "typed.ts", _BAD_TS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(_issue_files(result)).is_equal_to(["typed.ts"])


def test_dotted_relative_extends_basename_inherits_checkjs(tmp_path: Path) -> None:
    """``extends: "./tsconfig.base"`` resolves to ``tsconfig.base.json``.

    TypeScript appends ``.json`` to the whole target. Replacing the
    ``.base`` suffix instead resolves back to the child, which drops the
    inherited checkJs and silently skips the JavaScript.

    Args:
        tmp_path: Temporary project directory.
    """
    _write(tmp_path / "tsconfig.base.json", {"compilerOptions": _CHECK_JS})
    _write(tmp_path / "tsconfig.json", {"extends": "./tsconfig.base"})
    _write(tmp_path / "bad.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.no_files).is_false()
    assert_that(_issue_files(result)).contains("bad.js")


def test_dotted_package_extends_subpath_inherits_checkjs(tmp_path: Path) -> None:
    """``extends: "pkg/tsconfig.strict"`` resolves to ``tsconfig.strict.json``.

    The package also ships a plain ``tsconfig.json``, which a suffix
    replacement would pick instead.

    Args:
        tmp_path: Temporary project directory.
    """
    package = tmp_path / "node_modules" / "@example" / "tsconfig"
    _write(package / "package.json", {"name": "@example/tsconfig"})
    # A sibling ``tsconfig.json`` without checkJs: replacing the ``.strict``
    # suffix would resolve to it and drop the JavaScript.
    _write(package / "tsconfig.json", {"compilerOptions": {"noEmit": True}})
    _write(package / "tsconfig.strict.json", {"compilerOptions": _CHECK_JS})
    _write(tmp_path / "tsconfig.json", {"extends": "@example/tsconfig/tsconfig.strict"})
    _write(tmp_path / "bad.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.no_files).is_false()
    assert_that(_issue_files(result)).contains("bad.js")


def test_scoped_parent_does_not_recheck_child_without_checkjs(
    tmp_path: Path,
) -> None:
    """A parent ``include`` glob cannot pull back a child that disables checkJs.

    The child tsconfig sets ``checkJs: false``, so its JavaScript is dropped.
    The parent's ``include: ["**/*.js"]`` would select that file again when
    tsc runs on the parent config as-is.

    Args:
        tmp_path: Temporary project root.
    """
    _write(
        tmp_path / "tsconfig.json",
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["**/*.js"],
        },
    )
    _write(tmp_path / "ok.js", _CLEAN_JS)
    _write(
        tmp_path / "plain" / "tsconfig.json",
        {"compilerOptions": {"allowJs": True, "checkJs": False, "noEmit": True}},
    )
    _write(tmp_path / "plain" / "bad.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.no_files).is_false()
    assert_that(_issue_files(result)).does_not_contain("bad.js")
    assert_that(result.success).is_true()


def test_scoped_parent_still_reports_its_own_javascript(tmp_path: Path) -> None:
    """Narrowing a scoped parent keeps the JavaScript its scope governs.

    Args:
        tmp_path: Temporary project root.
    """
    _write(
        tmp_path / "tsconfig.json",
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["**/*.js"],
        },
    )
    _write(tmp_path / "root_bad.js", _BAD_JS)
    _write(
        tmp_path / "plain" / "tsconfig.json",
        {"compilerOptions": {"allowJs": True, "checkJs": False, "noEmit": True}},
    )
    _write(tmp_path / "plain" / "bad.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(_issue_files(result)).is_equal_to(["root_bad.js"])


def test_scoped_parent_selecting_only_dropped_files_runs_no_tsc_for_it(
    tmp_path: Path,
) -> None:
    """A scoped parent whose ``include`` holds only dropped files is skipped.

    Args:
        tmp_path: Temporary project root.
    """
    _write(
        tmp_path / "tsconfig.json",
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["plain/**/*.js"],
        },
    )
    _write(tmp_path / "ok.js", _CLEAN_JS)
    _write(
        tmp_path / "plain" / "tsconfig.json",
        {"compilerOptions": {"allowJs": True, "checkJs": False, "noEmit": True}},
    )
    _write(tmp_path / "plain" / "bad.js", _BAD_JS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


#: A parent that checks JavaScript and a child that disables ``checkJs``.
_CHILD_OPT_OUT = {
    "compilerOptions": {"allowJs": True, "checkJs": False, "noEmit": True},
}
#: Clean and broken scripts with distinct globals, so one tsc run can load
#: several of them without a redeclaration error.
_OK_SCRIPT = "/** @type {number} */\nconst ok = 1;\nvoid ok;\n"
_ROOT_BAD_SCRIPT = "/** @type {number} */\nconst rootBad = 'oops';\nvoid rootBad;\n"
_CHILD_BAD_SCRIPT = "/** @type {number} */\nconst childBad = 'oops';\nvoid childBad;\n"


def _write_child_opt_out(root: Path, parent: dict[str, Any]) -> None:
    """Write a root tsconfig and a ``plain/`` child that disables checkJs.

    Args:
        root: Temporary project root.
        parent: The root ``tsconfig.json`` content.
    """
    _write(root / "tsconfig.json", parent)
    _write(root / "ok.js", _OK_SCRIPT)
    _write(root / "plain" / "tsconfig.json", _CHILD_OPT_OUT)
    _write(root / "plain" / "bad.js", _CHILD_BAD_SCRIPT)


def test_scoped_lone_nested_config_still_checks_ungoverned_typescript(
    tmp_path: Path,
) -> None:
    """A lone nested tsconfig with ``include`` does not hide TypeScript beside it.

    The nested config's own glob decides what it checks, so TypeScript
    outside its directory must run as its own ungoverned partition.

    Args:
        tmp_path: Temporary project root with no root tsconfig.
    """
    _write(
        tmp_path / "typed" / "tsconfig.json",
        {"compilerOptions": _CHECK_JS, "include": ["**/*.js"]},
    )
    _write(tmp_path / "typed" / "ok.js", _CLEAN_JS)
    _write(tmp_path / "plain" / "bad.js", _BAD_JS)
    _write(tmp_path / "plain" / "unchecked.ts", 'const e: number = "oops";\nvoid e;\n')

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.success).is_false()
    assert_that(_issue_files(result)).is_equal_to(["unchecked.ts"])
    assert_that(
        [getattr(issue, "code", None) for issue in result.issues or []],
    ).is_equal_to(["TS2322"])


@pytest.mark.parametrize(
    "scoping",
    [
        {"files": ["ok.js", "plain/bad.js"]},
        {"include": ["*.js"], "files": ["plain/bad.js"]},
    ],
    ids=["files-only", "include-and-files"],
)
def test_parent_files_list_does_not_recheck_child_without_checkjs(
    tmp_path: Path,
    scoping: dict[str, Any],
) -> None:
    """A parent's explicit ``files`` cannot pull back a child that opts out.

    Args:
        tmp_path: Temporary project root.
        scoping: The parent's ``files``/``include`` entries.
    """
    _write_child_opt_out(
        tmp_path,
        {"compilerOptions": {"checkJs": True, "noEmit": True}, **scoping},
    )

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.no_files).is_false()
    assert_that(_issue_files(result)).does_not_contain("bad.js")
    assert_that(result.success).is_true()


def test_targeting_root_file_does_not_check_child_without_checkjs(
    tmp_path: Path,
) -> None:
    """Checking one root file never type-checks a child that opts out.

    The child's JavaScript is not an input, so only the parent's own
    selection can bring it in; that selection is gated per tsconfig too.

    Args:
        tmp_path: Temporary project root.
    """
    _write_child_opt_out(
        tmp_path,
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["**/*.js"],
        },
    )

    result = TscPlugin().check([str(tmp_path / "ok.js")], {})

    assert_that(_issue_files(result)).does_not_contain("bad.js")
    assert_that(result.success).is_true()


def test_targeting_root_file_keeps_parent_javascript(tmp_path: Path) -> None:
    """Gating the parent's selection still reports the parent's own JavaScript.

    Args:
        tmp_path: Temporary project root.
    """
    _write_child_opt_out(
        tmp_path,
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["**/*.js"],
        },
    )
    _write(tmp_path / "root_bad.js", _ROOT_BAD_SCRIPT)

    result = TscPlugin().check([str(tmp_path / "ok.js")], {})

    assert_that(_issue_files(result)).is_equal_to(["root_bad.js"])


@pytest.mark.parametrize(
    "incremental",
    [{"incremental": True}, {"composite": True}],
    ids=["incremental", "composite"],
)
def test_narrowed_project_leaves_no_build_info(
    tmp_path: Path,
    incremental: dict[str, Any],
) -> None:
    """An incremental parent leaves no lintro build-info file behind.

    Args:
        tmp_path: Temporary project root.
        incremental: Compiler option that makes tsc write build info.
    """
    _write_child_opt_out(
        tmp_path,
        {
            "compilerOptions": {"checkJs": True, "noEmit": True, **incremental},
            "include": ["**/*.js"],
        },
    )

    for _ in range(2):
        result = TscPlugin().check([str(tmp_path)], {})
        assert_that(_issue_files(result)).does_not_contain("bad.js")
        assert_that(result.success).is_true()

    assert_that(sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))).is_empty()
    assert_that(sorted(p.name for p in tmp_path.rglob(".lintro-tsc-*"))).is_empty()


@pytest.mark.parametrize(
    "failure",
    ["timeout", "nonzero-exit", "invalid-json"],
)
def test_show_config_failure_does_not_check_child_without_checkjs(
    tmp_path: Path,
    failure: str,
) -> None:
    """When tsc cannot list a scoped parent's files, the run fails closed.

    Running the parent un-narrowed would type-check the child that opts
    out, so the selection failure is reported instead.

    Args:
        tmp_path: Temporary project root.
        failure: How the ``--showConfig`` call fails.
    """
    _write_child_opt_out(
        tmp_path,
        {
            "compilerOptions": {"checkJs": True, "noEmit": True},
            "include": ["**/*.js"],
        },
    )
    plugin = TscPlugin()
    original = plugin._run_subprocess_result

    def run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if "--showConfig" not in cmd:
            return original(cmd, *args, **kwargs)
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=1)
        listed = original(cmd, *args, **kwargs)
        if failure == "nonzero-exit":
            return replace(listed, returncode=2)
        return replace(listed, stdout="not json")

    with patch.object(plugin, "_run_subprocess_result", side_effect=run):
        result = plugin.check([str(tmp_path)], {})

    assert_that(_issue_files(result)).does_not_contain("bad.js")
    assert_that(result.success).is_false()
    assert_that(result.output or "").contains("--showConfig")
    if failure == "timeout":
        assert_that(result.timed_out).is_true()


def test_solution_config_without_root_files_passes(tmp_path: Path) -> None:
    """A solution tsconfig with ``files: []`` and references is a clean run.

    ``tsc --showConfig`` leaves out the empty ``files`` list, which proves
    the tsconfig selects no root file rather than failing to list them.

    Args:
        tmp_path: Temporary project root.
    """
    _write(
        tmp_path / "tsconfig.json",
        {
            "compilerOptions": {"allowJs": True},
            "files": [],
            "references": [{"path": "./plain"}],
        },
    )
    _write(
        tmp_path / "plain" / "tsconfig.json",
        {"compilerOptions": {"composite": True}},
    )
    _write(tmp_path / "root.ts", "const ok = 1;\n")
    _write(tmp_path / "plain" / "child.ts", "export const x = 1;\n")

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(result.output or "").does_not_contain("--showConfig")
    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


#: ``exports`` maps that send ``my-config/base`` to ``settings.json``: a
#: plain target lintro follows, and a conditional one it leaves to tsc.
_SETTINGS_EXPORTS: dict[str, Any] = {
    "redirect": {"./base": "./settings.json"},
    "conditional": {
        "./base": {"types": "./settings.json", "node": "./settings.json"},
    },
}


def _write_exported_base(root: Path, option: str, exports: dict[str, Any]) -> None:
    """Install a shared base config that a package ``exports`` map exposes.

    The package also ships a physical ``base.json`` at the specifier's own
    path that leaves the option off, so reading it instead of the exported
    file would miss the option.

    Args:
        root: Temporary project root.
        option: Compiler option the base enables.
        exports: The package's ``exports`` map.
    """
    package = root / "node_modules" / "my-config"
    _write(package / "package.json", {"name": "my-config", "exports": exports})
    _write(package / "settings.json", {"compilerOptions": {option: True}})
    _write(package / "base.json", {"compilerOptions": {}})


def _build_owned_cache(root: Path) -> bytes:
    """Run tsc natively so the project writes its own build-info cache.

    The native run also type-checks the child that opts out, so it may
    report errors; tsc writes the cache either way.

    Args:
        root: Temporary project root.

    Returns:
        The bytes of the cache tsc wrote.
    """
    tsc = shutil.which("tsc")
    assert tsc is not None
    subprocess.run(  # nosec B603 - fixed argv, no shell
        [tsc, "--noEmit", "--pretty", "false", "--project", "tsconfig.json"],
        cwd=root,
        check=False,
        capture_output=True,
    )
    return (root / "owned.tsbuildinfo").read_bytes()


@pytest.mark.parametrize("exports", sorted(_SETTINGS_EXPORTS))
@pytest.mark.parametrize("option", ["incremental", "composite"])
@pytest.mark.parametrize("scoped", [True, False], ids=["scoped", "unscoped"])
def test_temp_project_keeps_cache_from_exported_base(
    tmp_path: Path,
    option: str,
    scoped: bool,
    exports: str,
) -> None:
    """A base reached through package ``exports`` cannot expose the user cache.

    The temporary tsconfig inherits ``tsBuildInfoFile``. When the base
    turns on ``incremental`` or ``composite``, tsc writes build info, so the
    temporary tsconfig must point it at a private file.

    Args:
        tmp_path: Temporary project root.
        option: Compiler option the exported base enables.
        scoped: Whether the root tsconfig lists ``include`` (narrowed run)
            or not (file-targeted run).
        exports: Key of the ``exports`` map in :data:`_SETTINGS_EXPORTS`.
    """
    _write_exported_base(tmp_path, option, _SETTINGS_EXPORTS[exports])
    config: dict[str, Any] = {
        "extends": "my-config/base",
        "compilerOptions": {
            "checkJs": True,
            "noEmit": True,
            "tsBuildInfoFile": "owned.tsbuildinfo",
        },
    }
    if scoped:
        config["include"] = ["**/*.js"]
    _write_child_opt_out(tmp_path, config)
    before = _build_owned_cache(tmp_path)

    result = TscPlugin().check([str(tmp_path / "ok.js")], {})

    assert_that(result.success).is_true()
    assert_that((tmp_path / "owned.tsbuildinfo").read_bytes()).is_equal_to(before)
    assert_that(sorted(p.name for p in tmp_path.rglob("*.tsbuildinfo"))).is_equal_to(
        ["owned.tsbuildinfo"],
    )
    assert_that(sorted(p.name for p in tmp_path.rglob(".lintro-tsc-*"))).is_empty()


#: An ``extends`` parent lintro cannot read: a conditional ``exports`` map
#: or a package that is not installed.
_UNRESOLVED_PARENTS = ["conditional-exports", "missing-package"]


def _write_config_package(root: Path, kind: str, base: dict[str, Any]) -> None:
    """Install ``my-config/base`` as a package whose ``exports`` maps it.

    Args:
        root: Temporary project root.
        kind: ``exports`` for a plain map lintro follows,
            ``conditional-exports`` for one only tsc resolves, or
            ``missing-package`` to install nothing.
        base: Content of the exported ``base.json``.
    """
    if kind == "missing-package":
        return
    target: Any = "./base.json"
    if kind == "conditional-exports":
        target = {"types": "./base.json", "node": "./base.json"}
    package = root / "node_modules" / "my-config"
    _write(
        package / "package.json",
        {"name": "my-config", "exports": {"./base": target}},
    )
    _write(package / "base.json", base)


@pytest.mark.parametrize("parent", ["exports", *_UNRESOLVED_PARENTS])
def test_child_checkjs_opt_out_wins_over_its_package_parent(
    tmp_path: Path,
    parent: str,
) -> None:
    """A child's own ``checkJs: false`` holds whatever its parent resolves to.

    The child sets ``checkJs`` after its ``extends`` target, so no parent can
    turn it back on, and the root project must not check the child's
    JavaScript even when lintro cannot read that parent.

    Args:
        tmp_path: Temporary project root.
        parent: How the child's ``extends`` package is installed.
    """
    _write_config_package(tmp_path, parent, {})
    _write(
        tmp_path / "tsconfig.json",
        {"compilerOptions": {"checkJs": True, "noEmit": True}, "include": ["**/*.js"]},
    )
    _write(tmp_path / "ok.js", _OK_SCRIPT)
    _write(
        tmp_path / "plain" / "tsconfig.json",
        {"extends": "my-config/base", **_CHILD_OPT_OUT},
    )
    _write(tmp_path / "plain" / "bad.js", _CHILD_BAD_SCRIPT)

    result = TscPlugin().check([str(tmp_path / "ok.js")], {})

    assert_that(_issue_files(result)).does_not_contain("bad.js")
    assert_that(result.success).is_true()


@pytest.mark.parametrize("parent", _UNRESOLVED_PARENTS)
def test_local_checkjs_false_skips_javascript_despite_unresolved_parent(
    tmp_path: Path,
    parent: str,
) -> None:
    """A tsconfig's own ``checkJs: false`` drops JavaScript before tsc runs.

    Args:
        tmp_path: Temporary project root.
        parent: How the ``extends`` package is installed.
    """
    _write_config_package(tmp_path, parent, {})
    _write(
        tmp_path / "tsconfig.json",
        {
            "extends": "my-config/base",
            "compilerOptions": {"checkJs": False, "noEmit": True},
        },
    )
    _write(tmp_path / "app.ts", "export const app: number = 1;\n")
    _write(tmp_path / "script.js", _OK_SCRIPT)

    result = TscPlugin().check([str(tmp_path / "script.js")], {})

    assert_that(result.no_files).is_true()
    assert_that(result.output or "").does_not_contain("TS18003")


#: A base that limits the project to ``src``, as a shared config package might.
_SRC_ONLY = {"include": ["${configDir}/src/**/*.ts"]}


@pytest.mark.parametrize("parent", ["exports", "conditional-exports"])
def test_package_parent_scope_excludes_files_outside_it(
    tmp_path: Path,
    parent: str,
) -> None:
    """An ``include`` inherited through package ``exports`` keeps its scope.

    Native tsc checks only ``src``, so a broken file outside it must not be
    reported.

    Args:
        tmp_path: Temporary project root.
        parent: How the ``extends`` package exports its base.
    """
    _write_config_package(tmp_path, parent, _SRC_ONLY)
    _write(
        tmp_path / "tsconfig.json",
        {"extends": "my-config/base", "compilerOptions": {"noEmit": True}},
    )
    _write(tmp_path / "src" / "ok.ts", "export const ok = 1;\n")
    _write(tmp_path / "outside.ts", _BAD_TS)

    result = TscPlugin().check([str(tmp_path)], {})

    assert_that(_issue_files(result)).is_empty()
    assert_that(result.success).is_true()


@pytest.mark.parametrize("parent", ["exports", "conditional-exports"])
def test_package_parent_scope_checks_its_own_files(
    tmp_path: Path,
    parent: str,
) -> None:
    """Targeting any file runs the inherited scope, as native tsc would.

    Args:
        tmp_path: Temporary project root.
        parent: How the ``extends`` package exports its base.
    """
    _write_config_package(tmp_path, parent, _SRC_ONLY)
    _write(
        tmp_path / "tsconfig.json",
        {"extends": "my-config/base", "compilerOptions": {"noEmit": True}},
    )
    _write(tmp_path / "ok.ts", "export const ok = 1;\n")
    _write(tmp_path / "src" / "bad.ts", _BAD_TS)

    result = TscPlugin().check([str(tmp_path / "ok.ts")], {})

    assert_that(_issue_files(result)).contains("bad.ts")
    assert_that(result.success).is_false()


@pytest.mark.parametrize("parent", ["exports", "conditional-exports"])
@pytest.mark.parametrize("option", ["incremental", "composite"])
def test_package_parent_keeps_scope_and_cache(
    tmp_path: Path,
    option: str,
    parent: str,
) -> None:
    """A package base keeps both its scope and the user's build-info cache.

    The base limits the project to ``src`` and turns on build info. The run
    keeps that scope through a temp tsconfig whose build info is private,
    whether or not lintro can read the base.

    Args:
        tmp_path: Temporary project root.
        option: Compiler option the base enables.
        parent: How the ``extends`` package exports its base.
    """
    _write_config_package(
        tmp_path,
        parent,
        {**_SRC_ONLY, "compilerOptions": {option: True}},
    )
    _write(
        tmp_path / "tsconfig.json",
        {
            "extends": "my-config/base",
            "compilerOptions": {"noEmit": True, "tsBuildInfoFile": "owned.tsbuildinfo"},
        },
    )
    _write(tmp_path / "ok.ts", _BAD_TS)
    _write(tmp_path / "src" / "bad.ts", _BAD_TS)
    before = _build_owned_cache(tmp_path)

    result = TscPlugin().check([str(tmp_path / "ok.ts")], {})

    assert_that(_issue_files(result)).is_equal_to(["bad.ts"])
    assert_that((tmp_path / "owned.tsbuildinfo").read_bytes()).is_equal_to(before)
    assert_that(sorted(p.name for p in tmp_path.rglob(".lintro-tsc-*"))).is_empty()
