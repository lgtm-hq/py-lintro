"""Node tools never install a package while linting (#3619).

The lintro image used to link ``node`` to Bun, and Bun auto-installs a module it
cannot resolve from the registry at run time. Tools that resolve a preset,
plugin or compiler from the linted repository therefore downloaded packages at
lint time: astro check, svelte-check, markdownlint-cli2 (missing custom rule),
spectral (missing ruleset) and commitlint whenever its #3602 launcher was
bypassed, as it is for every non-root run (#3607). Real Node.js never does.

Each case points every registry setting at a local server that records hits,
empties bun's and npm's caches, runs the tool lintro would resolve in a
throwaway repository, and requires that the server saw no request. The cases
cover a repository without ``node_modules``, a missing preset or plugin, a
repository whose ``node_modules`` lacks the preset, an ESM config, and a
non-root run with the entrypoint's environment. A project-local preset
overriding the bundled one is covered in ``test_commitlint_integration.py``.

The module also checks that every Node tool's entry point really runs on Node.js
and not on Bun.

The app image FROMs a digest-pinned tools image. Until it consumes one built
with real Node.js (``/opt/node``), these tests skip there; once it does, a
``node`` that is Bun fails them.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - runs the tools under test with fixed argv
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.tool_name import ToolName
from lintro.tools.core.command_builders import NodeJSBuilder
from lintro.tools.core.node_fallback import (
    TOOLS_IMAGE_ENV,
    reset_registry_fallback_notices,
)
from lintro.tools.core.snapshots import probe_tool, snapshot_to_unavailable_result
from tests.integration._tools import (
    NO_MIN_VERSION,
    in_tools_image,
    require_command,
    require_tool,
)

#: Where docker/tools.Dockerfile installs Node.js (scripts/utils/install-node.sh).
_IMAGE_NODE = Path("/opt/node/bin/node")
_RUN_TIMEOUT_SECONDS = 180


def _node_is_bun() -> bool | None:
    """Report whether ``node`` on PATH is Bun.

    Returns:
        True for Bun, False for Node.js, None when there is no ``node``.
    """
    node = shutil.which("node")
    if node is None:
        return None
    result = subprocess.run(  # nosec B603 - fixed argv against the PATH node
        [node, "-p", "process.versions.bun || ''"],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    return bool(result.stdout.strip())


_NODE_IS_BUN = _node_is_bun()

pytestmark = [
    pytest.mark.skipif(
        in_tools_image() and not _IMAGE_NODE.exists(),
        reason=(
            "this lintro image predates real Node.js (#3619); the app image "
            "FROMs a digest-pinned tools image, and these tests apply once it "
            "consumes one built with /opt/node"
        ),
    ),
    pytest.mark.skipif(
        not in_tools_image() and _NODE_IS_BUN is not False,
        reason="node on PATH is missing or is Bun",
    ),
]


@dataclass(frozen=True)
class Case:
    """One tool run against one repository layout.

    Attributes:
        tool: Tool whose resolved command runs.
        files: Repository files, by relative path.
        args: Arguments after the tool's command.
        stdin: Text piped to the tool, if any.
        passes_in_image: The run must exit 0 inside the image, where the
            bundled preset is installed beside the CLI.
    """

    tool: ToolName
    files: dict[str, str]
    args: tuple[str, ...] = ()
    stdin: str | None = None
    passes_in_image: bool = False


_CONVENTIONAL = "module.exports = { extends: ['@commitlint/config-conventional'] };\n"
_OPENAPI = 'openapi: 3.0.0\ninfo:\n  title: t\n  version: "1"\npaths: {}\n'
_COMMIT = "feat: add a thing\n"

_CASES: dict[str, Case] = {
    "commitlint-missing-preset": Case(
        tool=ToolName.COMMITLINT,
        files={
            "commitlint.config.js": (
                "module.exports = { extends: ['@commitlint/config-lab-missing'] };\n"
            ),
        },
        stdin=_COMMIT,
    ),
    "commitlint-without-node_modules": Case(
        tool=ToolName.COMMITLINT,
        files={"commitlint.config.js": _CONVENTIONAL},
        stdin=_COMMIT,
        passes_in_image=True,
    ),
    "commitlint-node_modules-without-preset": Case(
        tool=ToolName.COMMITLINT,
        files={
            "commitlint.config.js": _CONVENTIONAL,
            "node_modules/left-pad/package.json": '{"name":"left-pad","version":"1.3.0"}\n',
            "node_modules/left-pad/index.js": "module.exports = () => '';\n",
        },
        stdin=_COMMIT,
        passes_in_image=True,
    ),
    "commitlint-esm-preset": Case(
        tool=ToolName.COMMITLINT,
        files={
            "commitlint.config.mjs": (
                "export default { extends: ['@commitlint/config-conventional'] };\n"
            ),
        },
        stdin=_COMMIT,
        passes_in_image=True,
    ),
    "stylelint-missing-config": Case(
        tool=ToolName.STYLELINT,
        files={
            ".stylelintrc.json": '{"extends":"stylelint-config-lab-missing"}\n',
            "a.css": "a{color:red}\n",
        },
        args=("a.css",),
    ),
    "prettier-missing-plugin": Case(
        tool=ToolName.PRETTIER,
        files={
            ".prettierrc.json": '{"plugins":["prettier-plugin-lab-missing"]}\n',
            "a.js": "const a = 1;\n",
        },
        args=("--check", "a.js"),
    ),
    "markdownlint-missing-custom-rule": Case(
        tool=ToolName.MARKDOWNLINT,
        files={
            ".markdownlint-cli2.jsonc": (
                '{"customRules":["markdownlint-rule-lab-missing"]}\n'
            ),
            "a.md": "# T\n\ntext\n",
        },
        args=("a.md",),
    ),
    "html-validate-missing-plugin": Case(
        tool=ToolName.HTML_VALIDATE,
        files={
            ".htmlvalidate.json": (
                '{"plugins":["html-validate-plugin-lab-missing"],'
                '"extends":["html-validate:recommended"]}\n'
            ),
            "a.html": (
                '<!DOCTYPE html><html lang="en"><head><title>t</title></head>'
                "<body></body></html>\n"
            ),
        },
        args=("a.html",),
    ),
    "spectral-missing-ruleset": Case(
        tool=ToolName.SPECTRAL,
        files={
            ".spectral.yaml": 'extends: ["@lab-missing/spectral-ruleset"]\n',
            "openapi.yaml": _OPENAPI,
        },
        args=("lint", "openapi.yaml"),
    ),
    "oxlint-missing-js-plugin": Case(
        tool=ToolName.OXLINT,
        files={
            ".oxlintrc.json": '{"jsPlugins":["oxlint-plugin-lab-missing"]}\n',
            "a.js": "const a = 1; export default a;\n",
        },
        args=("a.js",),
    ),
    "oxfmt-plain": Case(
        tool=ToolName.OXFMT,
        files={"a.js": "const a = 1; export default a;\n"},
        args=("--check", "a.js"),
    ),
    "tsc-missing-extends": Case(
        tool=ToolName.TSC,
        files={
            "tsconfig.json": (
                '{"extends":"@lab-missing/tsconfig","compilerOptions":{"noEmit":true}}\n'
            ),
            "a.ts": (
                'import x from "lab-missing-module"; '
                "export const a: number = 1; console.log(x);\n"
            ),
        },
        args=("-p", "."),
    ),
    "astro-check-without-node_modules": Case(
        tool=ToolName.ASTRO_CHECK,
        files={
            "package.json": (
                '{"name":"as","private":true,"type":"module",'
                '"dependencies":{"astro":"*"}}\n'
            ),
            "astro.config.mjs": "export default {};\n",
            "src/pages/index.astro": "---\nconst a: number = 1;\n---\n<p>{a}</p>\n",
        },
        args=("check",),
    ),
    "svelte-check-without-node_modules": Case(
        tool=ToolName.SVELTE_CHECK,
        files={
            "package.json": (
                '{"name":"sv","private":true,"type":"module",'
                '"dependencies":{"svelte":"*"}}\n'
            ),
            "a.svelte": '<script lang="ts">let a: number = 1;</script>\n<p>{a}</p>\n',
        },
    ),
    "vue-tsc-without-node_modules": Case(
        tool=ToolName.VUE_TSC,
        files={
            "package.json": '{"name":"vu","private":true,"dependencies":{"vue":"*"}}\n',
            "tsconfig.json": (
                '{"compilerOptions":{"noEmit":true,"strict":true},"include":["*.vue"]}\n'
            ),
            "a.vue": (
                '<script setup lang="ts">const a: number = 1</script>\n'
                "<template><p>{{ a }}</p></template>\n"
            ),
        },
        args=("--noEmit", "-p", "."),
    ),
}


def _binary(tool: ToolName) -> str:
    """Return the executable a Node tool runs as.

    Args:
        tool: Node tool.

    Returns:
        Executable name, e.g. ``astro`` for ``astro_check``.
    """
    builder = NodeJSBuilder()
    package = builder.package_names[tool]
    return builder.binary_names.get(tool, package)


def _require(tool: ToolName) -> pytest.MarkDecorator:
    """Gate a case on its tool being installed (a failure inside the image).

    Args:
        tool: Node tool.

    Returns:
        The availability mark.
    """
    return require_tool(_binary(tool), min_version=NO_MIN_VERSION)


def _params() -> list[object]:
    """Build one parameter per case, each gated on its own tool.

    Returns:
        pytest parameters for :data:`_CASES`.
    """
    return [
        pytest.param(case, id=name, marks=_require(case.tool))
        for name, case in _CASES.items()
    ]


@pytest.fixture
def shared_tmp() -> Iterator[Path]:
    """Create a scratch directory any uid can use.

    pytest's ``tmp_path`` lives under a 0700 directory, which a dropped uid
    cannot enter.

    Yields:
        Path: A world-accessible directory, removed afterwards.
    """
    path = Path(tempfile.mkdtemp(prefix="lintro-node-offline-"))
    path.chmod(0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _write(root: Path, files: dict[str, str]) -> None:
    """Write a repository layout and make it readable by any uid.

    Args:
        root: Repository root.
        files: File contents by relative path.
    """
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    for path in [root, *root.rglob("*")]:
        path.chmod(0o777 if path.is_dir() else 0o666)


def _run(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    stdin: str | None,
) -> subprocess.CompletedProcess[str]:
    """Run a tool to completion; a hang fails the test instead of the job.

    Args:
        argv: Command to run.
        cwd: Repository root.
        env: Environment for the tool.
        stdin: Text to pipe in, if any.

    Returns:
        The completed process.
    """
    return subprocess.run(  # nosec B603 - argv is a resolved tool command
        argv,
        cwd=str(cwd),
        env=env,
        input=stdin,
        capture_output=True,
        check=False,
        text=True,
        timeout=_RUN_TIMEOUT_SECONDS,
    )


def _resolved(tool: ToolName, repo: Path) -> list[str]:
    """Resolve the command lintro would run for *tool* in *repo*.

    Args:
        tool: Node tool.
        repo: Repository the tool runs in.

    Returns:
        The command prefix.
    """
    return NodeJSBuilder().get_command_in(tool.value, tool, cwd=repo)


@pytest.mark.parametrize("case", _params())
def test_node_tool_does_not_install_packages_at_lint_time(
    case: Case,
    shared_tmp: Path,
    registry_requests: list[str],
) -> None:
    """The resolved tool runs without a single registry request.

    Args:
        case: Tool and repository layout.
        shared_tmp: Scratch directory for the repository.
        registry_requests: Paths requested from the recording registry.
    """
    repo = shared_tmp / "repo"
    repo.mkdir()
    _write(repo, case.files)
    env = {**os.environ, "HOME": str(shared_tmp)}

    result = _run(
        [*_resolved(case.tool, repo), *case.args],
        cwd=repo,
        env=env,
        stdin=case.stdin,
    )

    output = f"exit {result.returncode}\n{result.stdout}\n{result.stderr}"
    assert_that(registry_requests).described_as(output).is_empty()
    if case.passes_in_image and in_tools_image():
        assert_that(result.returncode).described_as(output).is_equal_to(0)


def _as_entrypoint_user(
    shared_tmp: Path,
) -> tuple[Callable[[list[str]], list[str]], dict[str, str]]:
    """Reproduce how the image's entrypoint runs a non-root uid.

    ``scripts/docker/entrypoint.sh`` moves ``BUN_INSTALL`` to a writable
    directory and puts its ``bin`` and the image's bun bin ahead of the rest of
    ``PATH`` for any uid outside the ``tools`` group, which is how #3607's run
    reached bun's raw global ``commitlint`` link instead of the launcher.

    Args:
        shared_tmp: Scratch directory any uid can use.

    Returns:
        A function wrapping argv to run as that uid, and the environment.
    """
    env = {**os.environ, "HOME": str(shared_tmp)}
    image_bun = os.environ.get("BUN_INSTALL", "")
    bun_install = shared_tmp / ".bun"
    (bun_install / "bin").mkdir(parents=True)
    _write(bun_install, {})
    env["BUN_INSTALL"] = str(bun_install)
    path = [str(bun_install / "bin")]
    if image_bun:
        path.append(str(Path(image_bun) / "bin"))
    env["PATH"] = os.pathsep.join([*path, env.get("PATH", "")])

    if os.geteuid() != 0:
        return (lambda argv: argv), env
    gosu = shutil.which("gosu")
    if gosu is None:
        pytest.skip("running as root without gosu; cannot drop to a non-root uid")
    return (lambda argv: [gosu, "65534:65534", *argv]), env


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _CASES[name],
            id=name,
            marks=_require(ToolName.COMMITLINT),
        )
        for name in ("commitlint-without-node_modules", "commitlint-missing-preset")
    ],
)
def test_commitlint_as_a_non_root_user_does_not_install_packages(
    case: Case,
    shared_tmp: Path,
    registry_requests: list[str],
) -> None:
    """The #3607 path: a dropped uid resolves bun's raw commitlint link.

    Under real Node.js that link needs no launcher: the bundled preset answers
    and nothing is fetched.

    Args:
        case: commitlint repository layout.
        shared_tmp: Scratch directory any uid can use.
        registry_requests: Paths requested from the recording registry.
    """
    repo = shared_tmp / "repo"
    repo.mkdir()
    _write(repo, case.files)
    wrap, env = _as_entrypoint_user(shared_tmp)
    commitlint = shutil.which("commitlint", path=env["PATH"])
    assert_that(commitlint).is_not_none()
    assert commitlint is not None  # narrow for mypy

    result = _run(wrap([commitlint]), cwd=repo, env=env, stdin=case.stdin)

    output = f"exit {result.returncode}\n{result.stdout}\n{result.stderr}"
    assert_that(registry_requests).described_as(output).is_empty()
    if case.passes_in_image and in_tools_image():
        assert_that(result.returncode).described_as(output).is_equal_to(0)


_RUNTIME_PROBE = (
    "require('fs').appendFileSync(process.env.LINTRO_RUNTIME_PROBE, "
    "(process.versions.bun ? 'bun' : 'node') + '\\n');\n"
)


@pytest.mark.parametrize(
    "tool",
    [
        pytest.param(tool, id=tool.value, marks=_require(tool))
        for tool in NodeJSBuilder().package_names
    ],
)
def test_node_tool_entry_point_runs_on_node(tool: ToolName, tmp_path: Path) -> None:
    """Every Node tool's entry point, as installed, starts real Node.js.

    A ``--require`` preload records the runtime of each JavaScript process the
    tool starts. Bun ignores the preload or reports itself, so a tool still
    running on Bun leaves no ``node`` record. A native executable (such as
    TypeScript 7's ``tsc``) starts no JavaScript runtime and is skipped.

    Args:
        tool: Node tool.
        tmp_path: Scratch directory for the preload and its record.
    """
    command = _resolved(tool, tmp_path)
    with Path(command[0]).resolve().open("rb") as entry_point:
        if entry_point.read(2) != b"#!":
            pytest.skip(f"{command[0]} is a native executable; no JS runtime runs")
    preload = tmp_path / "runtime-probe.cjs"
    preload.write_text(_RUNTIME_PROBE, encoding="utf-8")
    record = tmp_path / "runtimes.txt"
    env = {
        **os.environ,
        "NODE_OPTIONS": f"--require={preload}",
        "LINTRO_RUNTIME_PROBE": str(record),
    }

    result = _run(
        [*command, "--version"],
        cwd=tmp_path,
        env=env,
        stdin=None,
    )

    runtimes = record.read_text(encoding="utf-8").split() if record.exists() else []
    output = f"exit {result.returncode}\n{result.stdout}\n{result.stderr}"
    assert_that(runtimes).described_as(output).is_not_empty()
    assert_that(set(runtimes)).described_as(output).is_equal_to({"node"})


@require_command("bunx", [shutil.which("bunx") or "bunx"], min_version=NO_MIN_VERSION)
def test_missing_tool_in_the_image_fails_without_fetching(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    registry_requests: list[str],
) -> None:
    """With only ``bunx`` to reach prettier, the image refuses and fails loudly.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Repository without ``node_modules``.
        registry_requests: Paths requested from the recording registry.
    """
    bunx = shutil.which("bunx")
    assert bunx is not None  # narrow for mypy; gated above
    only_bunx = tmp_path / "path"
    only_bunx.mkdir()
    (only_bunx / "bunx").symlink_to(bunx)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("PATH", str(only_bunx))
    monkeypatch.setenv(TOOLS_IMAGE_ENV, "1")
    reset_registry_fallback_notices()

    snapshot = probe_tool("prettier", search_root=repo)
    result = snapshot_to_unavailable_result(snapshot, strict=False)

    assert_that(snapshot.command).is_equal_to(("prettier",))
    assert_that(result.success).is_false()
    assert_that(result.output).contains("image regression")
    assert_that(registry_requests).is_empty()
