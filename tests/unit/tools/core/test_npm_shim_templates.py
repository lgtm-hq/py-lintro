"""A shim counts only when the whole file is a generated template (#3758).

Each case adds or changes one thing in a working shim. The shell would run a
different vue-tsc than the decoy 3.4.1 installed beside it, so reading that
decoy would pass the pin; the resolver must read nothing instead.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.tools.core.npm_package_version import resolve_npm_package_version
from tests.unit.tools.core import vue_tsc_layouts as layouts

pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="builds POSIX symlinks and executable scripts",
)

#: The generated npm shim the edited cases start from.
NPM_SHIM = ("npm-cmd-shim-6.0.3-local", "vue-tsc")


def _project(root: Path, *, version: str = "3.4.1") -> Path:
    """Install vue-tsc beside an empty ``node_modules/.bin``.

    Args:
        root: Project root.
        version: Version the installed package declares.

    Returns:
        The project's ``node_modules/.bin`` directory.
    """
    layouts.write_package(root / "node_modules" / "vue-tsc", version=version)
    bin_dir = root / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    return bin_dir


def _write(path: Path, text: str) -> Path:
    """Write an executable shim.

    Args:
        path: Shim to create.
        text: Its contents.

    Returns:
        The shim.
    """
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize(
    "launch",
    ['"$VUE_TSC_BIN"', '"/elsewhere/node_modules/vue-tsc/bin/vue-tsc.js"'],
    ids=["dynamic-override", "second-literal-target"],
)
def test_competing_launch_behind_a_trailing_comment_reads_nothing(
    tmp_path: Path,
    launch: str,
) -> None:
    """An ``exec ... # comment`` line before the real launch is refused."""
    bin_dir = _project(tmp_path)
    entry = tmp_path / "node_modules" / "vue-tsc" / "bin" / "vue-tsc.js"
    shim = _write(
        bin_dir / "vue-tsc",
        "#!/bin/sh\n"
        'if [ -n "$VUE_TSC_BIN" ]; then\n'
        f'  exec node {launch} "$@" # project override\n'
        "fi\n"
        f'exec node "{entry}" "$@"\n',
    )

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_none()


@pytest.mark.parametrize(
    "spelled",
    ["exact-repro", "generated-template"],
)
def test_variable_inside_a_relative_script_path_reads_nothing(
    tmp_path: Path,
    spelled: str,
) -> None:
    """``$basedir/../$VUE_TSC_ROOT/../vue-tsc/...`` is never cancelled out."""
    bin_dir = _project(tmp_path)
    variable_path = "../$VUE_TSC_ROOT/../vue-tsc/bin/vue-tsc.js"
    if spelled == "exact-repro":
        text = (
            '#!/bin/sh\nbasedir=$(dirname "$0")\n'
            f'exec node "$basedir/{variable_path}" "$@"\n'
        )
    else:
        generated = layouts.GENERATED_SHIMS / NPM_SHIM[0] / NPM_SHIM[1]
        text = generated.read_text(encoding="utf-8").replace(
            "../vue-tsc/bin/vue-tsc.js",
            variable_path,
        )
    shim = _write(bin_dir / "vue-tsc", text)

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_none()


@pytest.mark.parametrize(
    "comment",
    [None, "# readlink\n"],
    ids=["as-generated", "comment"],
)
def test_comment_never_switches_the_shim_directory(
    tmp_path: Path,
    comment: str | None,
) -> None:
    """A linked npm shim runs from the link's directory, comment or not.

    The as-generated case is the control: the shell and the resolver both
    take the project's 3.0.0. With ``# readlink`` appended the file is no
    generated shape, so it reads nothing rather than the other install.
    """
    other_bin = _project(tmp_path / "other")
    shim = layouts.generated_shim(*NPM_SHIM, other_bin)
    if comment is not None:
        shim.write_text(shim.read_text(encoding="utf-8") + comment, encoding="utf-8")
    project_bin = _project(tmp_path / "project", version="3.0.0")
    link = project_bin / "vue-tsc"
    link.symlink_to(os.path.relpath(shim, project_bin))

    version = resolve_npm_package_version(link, "vue-tsc")

    expected = "3.0.0" if comment is None else None
    assert_that(version).is_equal_to(expected)


def test_batch_echo_is_not_a_launch(tmp_path: Path) -> None:
    """``echo node "...vue-tsc.js" %*`` only prints; it launches nothing."""
    bin_dir = _project(tmp_path)
    shim = _write(
        bin_dir / "vue-tsc.cmd",
        'echo node "%~dp0\\..\\vue-tsc\\bin\\vue-tsc.js" %*\r\n',
    )

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_none()


def test_linked_pnpm_shim_that_resolves_symlinks_reads_its_real_directory(
    tmp_path: Path,
) -> None:
    """Pnpm's 9.0.8 template follows ``$0``'s links, so its real directory counts.

    The control for the template flag: the shim itself resolves the link
    before computing ``basedir``, so the store beside the real shim runs.
    """
    real_root = tmp_path / "real"
    layouts.write_package(real_root / layouts.PNPM_STORE_PACKAGE)
    shim = layouts.generated_shim(
        "pnpm-cmd-shim-9.0.8-store",
        "vue-tsc",
        real_root / "node_modules" / ".bin",
    )
    project_bin = _project(tmp_path / "project", version="3.0.0")
    link = project_bin / "vue-tsc"
    link.symlink_to(os.path.relpath(shim, project_bin))

    version = resolve_npm_package_version(link, "vue-tsc")

    assert_that(version).is_equal_to(layouts.VUE_TSC_VERSION)


def test_launch_with_a_trailing_redirection_reads_nothing(tmp_path: Path) -> None:
    """``exec node ... "$@" >/dev/null`` still launches; the shim is refused.

    The shell runs the first ``exec`` (the 3.0.0 store); a reader that skips
    the redirected line would take the second launch, the decoy 3.4.1.
    """
    bin_dir = _project(tmp_path)
    store = layouts.write_package(
        tmp_path / "store" / "node_modules" / "vue-tsc",
        version="3.0.0",
    )
    decoy = tmp_path / "node_modules" / "vue-tsc" / "bin" / "vue-tsc.js"
    shim = _write(
        bin_dir / "vue-tsc",
        "#!/bin/sh\n"
        f'exec node "{store}" "$@" >/dev/null\n'
        f'exec node "{decoy}" "$@"\n',
    )

    assert_that(resolve_npm_package_version(shim, "vue-tsc")).is_none()
