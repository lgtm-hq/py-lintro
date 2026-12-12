"""Guidance for the ``bunx``/``npx`` registry fallback used by Node tools.

Lintro resolves a pinned Node tool from a project-local ``node_modules/.bin``
install first, then a binary on ``PATH``, and only then through a package
runner carrying an explicit version. That last branch is second-class: it needs
network access to the npm registry and it imposes the pinned package's own
``engines`` floor on the consumer's runtime.

Both facts used to be invisible — the fallback was selected silently and, when
it failed, the user saw the tool's raw error with no hint that a devDependency
would fix it. This module builds the messages that make that path explain
itself (see issue #1767).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from loguru import logger

from lintro.utils.npx_call import NPX_CACHE_OPTION, PACKAGE_FLAGS

#: An exact npm pin: ``MAJOR.MINOR.PATCH`` with an optional prerelease and
#: build suffix. Partial versions (``1.2``), wildcards (``1.x``), ranges
#: (``^1.2.3``) and dist-tags (``latest``) all let the runner choose (#2043).
EXACT_SEMVER: re.Pattern[str] = re.compile(
    r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?",
)

# Package runners used as the last-resort registry fallback for Node tools.
REGISTRY_RUNNERS: frozenset[str] = frozenset({"bunx", "npx"})

# ``PACKAGE_FLAGS`` (from :mod:`lintro.utils.npx_call`, which the executor's
# npx rewrite shares) are the runner flags that carry the package spec when it
# differs from the executable name (``bunx --package typescript@6.0.3 tsc``).
# Both ``bunx`` and ``npx`` accept the short and long spelling. ``--yes`` is
# *not* a package flag; it is a boolean runner flag (see ``RUNNER_FLAGS``).

#: Flags on every npx fallback so npm configuration cannot change what runs
#: (#2043). Verified with npx 11.20.0 against a localhost registry: each one
#: overrides the same setting from the environment and from the project, user
#: (``~/.npmrc`` or ``userconfig``) and global (``globalconfig``) npmrc files.
#: ``--workspaces=false`` and ``--include-workspace-root=false`` stop workspace
#: selection moving the run into a member with its own ``node_modules/.bin``;
#: ``--bin-links=true`` makes the installed pin's executable exist;
#: ``--global=false`` stops ``global=true`` breaking the run;
#: ``--offline=false`` and ``--prefer-offline=false`` stop npx settling for
#: whatever an existing cache holds; an empty ``--node-options=`` stops a
#: ``node-options`` setting (``--require=<preload>``) being exported to the
#: tool as ``NODE_OPTIONS`` (#3460; npm 10.9.9 and 11.20.0 export it only when
#: the effective value is non-empty, and the command-line layer wins);
#: ``--ignore-scripts`` stops dependencies' install scripts running, so an
#: install holds exactly the published files lintro checks against the
#: lockfile (#3406; npx still runs the tool, checked with npm 11.20.0). The
#: inherited ``NODE_OPTIONS`` itself is filtered at spawn time by
#: :func:`lintro.utils.npx_call.npx_child_env`. The cache itself is lintro's
#: own per-pin directory, passed as ``--cache=<dir>`` by :func:`npx_runner_options` and
#: repaired before each run (:mod:`lintro.tools.core.npx_cache`). A
#: ``workspace=<name>`` set in an npmrc file conflicts with
#: ``--workspaces=false`` and npm exits with an error, which lintro reports as
#: an execution failure.
NPX_ISOLATION_FLAGS: tuple[str, ...] = (
    "--workspaces=false",
    "--include-workspace-root=false",
    "--bin-links=true",
    "--global=false",
    "--offline=false",
    "--prefer-offline=false",
    "--node-options=",
    "--ignore-scripts",
)

# Boolean runner flags that may precede the package spec or ``--package``.
# Skipped when recovering the spec from a resolved command. ``--yes`` / ``-y``
# is npx's non-interactive install flag, not a package selector; the isolation
# flags are fixed settings, not selectors either.
RUNNER_FLAGS: frozenset[str] = frozenset({"--yes", "-y", *NPX_ISOLATION_FLAGS})

# Node runtime floors that a pinned npm tool imposes on the consumer once the
# registry fallback (or a local install) is used. These come from the pinned
# package's own ``engines`` field, which is not carried in lintro's manifest, so
# they are recorded here and surfaced in the fallback guidance rather than being
# discovered only when a runner aborts on an unsupported runtime (#1767).
NODE_ENGINE_REQUIREMENTS: dict[str, str] = {
    "html-validate": "^22.22.0 || >= 24.8.0",
}

#: Set to ``1`` by ``docker/tools.Dockerfile`` and inherited by every lintro
#: image built on it. The image carries every Node tool, so a tool that is not
#: installed there is an image regression, never a reason to download one at
#: lint time: under this switch the registry fallback is refused (#3619), the
#: same policy the integration suite applies to a missing tool (#465). The name
#: is shared with ``tests/integration/_tools.py``.
TOOLS_IMAGE_ENV = "LINTRO_TOOLS_IMAGE"

# Packages whose fallback-selected notice has already been emitted. The notice
# is diagnostic, not per-invocation news, so it is emitted once per process to
# stay out of the way of a run that checks many files.
_FALLBACK_NOTICES_EMITTED: set[str] = set()

# Binaries whose refused-fallback error has already been logged, for the same
# reason.
_REFUSAL_NOTICES_EMITTED: set[str] = set()


def reset_registry_fallback_notices() -> None:
    """Forget which fallback notices have been emitted.

    Exposed so tests (and long-lived embedders) can exercise the one-time
    notice more than once in a single process.
    """
    _FALLBACK_NOTICES_EMITTED.clear()
    _REFUSAL_NOTICES_EMITTED.clear()


def registry_fallback_disabled(env: Mapping[str, str] | None = None) -> bool:
    """Report whether the ``bunx``/``npx`` registry fallback is refused.

    It is refused inside the lintro tools image and the images built on it
    (``LINTRO_TOOLS_IMAGE=1``). Everywhere else the fallback stays available.

    Args:
        env: Environment to read. Defaults to the process environment.

    Returns:
        True when lintro must not fetch a Node tool from the registry.
    """
    source = os.environ if env is None else env
    return source.get(TOOLS_IMAGE_ENV, "") == "1"


def registry_fallback_refusal(binary_name: str, spec: str) -> str:
    """Explain why a Node tool missing from the lintro image is not fetched.

    Args:
        binary_name: Executable that is neither project-local nor on ``PATH``.
        spec: The pinned ``package@version`` the fallback would have fetched.

    Returns:
        Message naming the missing executable, the refused fetch and the fix.
    """
    return (
        f"{binary_name} is not installed, and inside the lintro image "
        f"({TOOLS_IMAGE_ENV}=1) lintro does not fetch {spec} from the package "
        "registry at lint time. The image ships every Node tool, so this is an "
        "image regression; report it at "
        "https://github.com/lgtm-hq/py-lintro/issues, or add "
        f"{spec} to the project's devDependencies"
    )


def notify_registry_fallback_refused(binary_name: str, spec: str) -> None:
    """Log once, as an error, that a Node tool's registry fallback was refused.

    Args:
        binary_name: Executable that is neither project-local nor on ``PATH``.
        spec: The pinned ``package@version`` the fallback would have fetched.
    """
    if binary_name in _REFUSAL_NOTICES_EMITTED:
        return
    _REFUSAL_NOTICES_EMITTED.add(binary_name)
    logger.error(registry_fallback_refusal(binary_name, spec))


def split_npm_spec(spec: str) -> tuple[str, str | None]:
    """Split an npm ``package@version`` spec into its parts.

    Scoped packages start with ``@``, so the version separator is the *last*
    ``@`` rather than the first.

    Args:
        spec: npm spec such as ``html-validate@11.5.6`` or ``@scope/pkg@1.0.0``.

    Returns:
        Tuple of package name and version, with version None when the spec
        carries no pin.
    """
    separator = spec.rfind("@")
    if separator <= 0:
        return spec, None
    return spec[:separator], spec[separator + 1 :]


def registry_fallback_spec(command: Sequence[str]) -> str | None:
    """Extract the npm spec from a resolved registry-fallback command.

    Handles the shapes the builder emits:

    - ``[bunx, spec]`` when the executable and package share a name
    - ``[bunx, "--package", spec, binary]`` when they differ
    - ``[npx, "--yes", "--package", spec, binary]`` always, including when
      the names match

    Boolean runner flags such as ``--yes`` are skipped until ``--package``
    or the spec is reached. ``--yes`` is not a package flag and must not be
    added to :data:`PACKAGE_FLAGS`.

    Args:
        command: Resolved command list, as returned by a command builder.

    Returns:
        The ``package@version`` spec, or None when *command* is not a registry
        fallback.
    """
    if len(command) < 2 or command[0] not in REGISTRY_RUNNERS:
        return None
    index = 1
    while index < len(command) and (
        command[index] in RUNNER_FLAGS or command[index].startswith(NPX_CACHE_OPTION)
    ):
        index += 1
    if index >= len(command):
        return None
    if command[index] in PACKAGE_FLAGS:
        # The --package shape is ``[..., flag, spec, binary]``; anything
        # shorter is a malformed command, not a fallback to report on.
        return command[index + 1] if len(command) >= index + 3 else None
    return command[index]


def npx_runner_options(spec: str) -> list[str]:
    """Return the options every npx fallback carries before ``--package``.

    Args:
        spec: Pinned npm spec the command will run.

    Returns:
        The fixed isolation flags followed by ``--cache=<lintro cache for spec>``.
    """
    from lintro.tools.core.npx_cache import npx_cache_dir

    return [*NPX_ISOLATION_FLAGS, f"{NPX_CACHE_OPTION}{npx_cache_dir(spec)}"]


def _cache_reason(
    command: Sequence[str],
    *,
    package: str,
    pin: str,
    pathsep: str,
) -> str | None:
    """Refuse unless the command's npx cache is lintro's and runs the pin.

    The cache must be lintro's per-pin cache, resolve inside lintro's cache
    root and hold no ``PATH`` separator. Every ``_npx`` entry in it is then
    validated under npm's lock, and any entry that would not run the pin is
    deleted so npx reinstalls it (see :mod:`lintro.tools.core.npx_cache`).

    Args:
        command: Resolved npx command.
        package: npm package from the spec.
        pin: Exact pinned version from the spec.
        pathsep: ``PATH`` separator of the platform npx runs on.

    Returns:
        Why the cache cannot be trusted, or None.
    """
    from lintro.tools.core.npx_cache import (
        NpxCacheError,
        NpxCacheLockError,
        npx_cache_dir,
        repair_npx_cache,
    )

    cache = npx_cache_dir(f"{package}@{pin}")
    options = [arg for arg in command if arg.startswith(NPX_CACHE_OPTION)]
    if options != [f"{NPX_CACHE_OPTION}{cache}"]:
        return "the npx command does not use lintro's own npm cache"
    try:
        repair_npx_cache(
            cache,
            package=package,
            pin=pin,
            binary=command[-1],
            pathsep=pathsep,
            # No wait here: the spawn-time check waits for a held lock within
            # the tool's timeout, so the two never add up past it (#3502).
            lock_wait=0.0,
        )
    except NpxCacheLockError as exc:
        # Not a reason to skip the tool: the spawn-time check waits for the
        # lock within the tool's timeout and verifies the entry, or fails the
        # run as an execution failure (#3406). It logs its own wait.
        logger.debug(f"{exc} The npx run checks the entry itself first.")
    except (NpxCacheError, OSError) as exc:
        return f"lintro's npm cache cannot be trusted ({exc})"
    return None


def _workspace_env_reason(env: Mapping[str, str]) -> str | None:
    """Refuse when the environment selects an npm workspace.

    ``workspace=<name>`` cannot be cleared by a flag. Only the environment is
    checked: the same setting in an npmrc file conflicts with
    ``--workspaces=false`` and npm fails loudly, which lintro reports as an
    execution failure rather than a pass.

    Args:
        env: Environment npx would inherit.

    Returns:
        Why npx cannot be trusted, or None.
    """
    for key, value in env.items():
        if key.lower() == "npm_config_workspace":
            return f"npm workspace selection is configured ({key}={value})"
    return None


def _project_reason(
    cwd: Path,
    package: str,
    *,
    checked_at_spawn: frozenset[Path] = frozenset(),
) -> str | None:
    """Refuse when npm's project tree could already hold something to run.

    Args:
        cwd: Directory npx would run in.
        package: npm package the spec names.
        checked_at_spawn: Directories whose ``node_modules`` the spawn-time
            check of lintro's npx cache refuses itself, before npx starts and
            as an execution failure (#3406); they are not refused here, where
            a refusal would skip the tool.

    Returns:
        Why npx cannot be trusted, or None.
    """
    origin = cwd.resolve()
    for directory in (origin, *origin.parents):
        tree = directory / "node_modules"
        if tree.exists() and directory not in checked_at_spawn:
            return f"a node_modules tree exists at {tree.as_posix()}"
        manifest = directory / "package.json"
        if not manifest.exists():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return f"{manifest.as_posix()} cannot be read"
        if not isinstance(data, dict):
            return f"{manifest.as_posix()} cannot be read"
        if "workspaces" in data:
            # npm loads every member's node_modules from the workspace root.
            return f"{manifest.as_posix()} declares npm workspaces"
        if data.get("name") == package:
            return f"{manifest.as_posix()} is the {package} package itself"
    return None


def _spawn_checked_directories(
    package: str,
    pin: str,
    command: Sequence[str] | None,
) -> frozenset[Path]:
    """Return the directories the npx spawn check refuses ``node_modules`` in.

    Args:
        package: npm package the spec names.
        pin: Exact pinned version.
        command: The generated npx command, or None when it is not known.

    Returns:
        Every directory above lintro's ``_npx`` for the pin, and ``_npx``
        itself, when *command* runs from that cache; otherwise none.
    """
    from lintro.tools.core.npx_cache import npx_cache_dir

    if command is None:
        return frozenset()
    npx_root = Path(os.path.realpath(npx_cache_dir(f"{package}@{pin}"))) / "_npx"
    return frozenset((npx_root, *npx_root.parents))


def npx_pin_refusal(
    *,
    cwd: Path,
    package: str,
    pin: str,
    environ: Mapping[str, str] | None = None,
    command: Sequence[str] | None = None,
    pathsep: str = os.pathsep,
) -> str | None:
    """Refuse an npx-only fallback unless npx can only run the pinned package.

    ``npx --package <pkg>@<pin> <bin>`` reuses whatever npm finds in its
    project tree and then runs ``<bin>`` by name from any ancestor
    ``node_modules/.bin``, so an installed tree can make it launch a different
    version than the pin, or nothing (#2043). The generated command carries
    :func:`npx_runner_options`: flags that neutralise workspace, bin-link,
    global and offline settings from every config source, and a lintro-owned
    ``--cache``. npm settings in npmrc files are otherwise left to npm: the
    flags win, or npm fails loudly and the run is an execution failure. What
    remains is refused here:

    - a ``node_modules`` directory in *cwd* or any ancestor;
    - a ``package.json`` in *cwd* or any ancestor that declares
      ``workspaces`` (npm loads members' trees from the root), is the package
      itself, or cannot be parsed;
    - ``npm_config_workspace`` set in the environment, in any case;
    - a command whose ``--cache`` is not lintro's per-pin cache, a cache
      that resolves outside lintro's cache root, holds the platform's ``PATH``
      separator or is not a directory, or a cache entry that would not run the
      pin and cannot be repaired.

    ``bunx <pkg>@<pin>`` always resolves from the registry and is not subject
    to this rule.

    Args:
        cwd: Directory npx would run in.
        package: npm package the spec names.
        pin: Exact pinned version.
        environ: Environment npx would inherit; defaults to ``os.environ``.
        command: The generated npx command, to check and repair its cache.
        pathsep: ``PATH`` separator of the platform npx runs on (injectable
            for tests).

    Returns:
        None when the pin is what npx runs, otherwise an actionable reason.
    """
    env = os.environ if environ is None else environ
    reason = (
        _project_reason(
            cwd,
            package,
            checked_at_spawn=_spawn_checked_directories(package, pin, command),
        )
        or _workspace_env_reason(env)
        or (
            _cache_reason(command, package=package, pin=pin, pathsep=pathsep)
            if command is not None
            else None
        )
    )
    if reason is None:
        return None
    return (
        f"only npx is available and {reason}; npx may run an unpinned copy. "
        f"Install {package}@{pin} locally or install bun."
    )


def is_registry_fallback_command(command: Sequence[str]) -> bool:
    """Report whether a resolved command is the ``bunx``/``npx`` fallback.

    Args:
        command: Resolved command list, as returned by a command builder.

    Returns:
        True when the command invokes the tool through a package runner rather
        than a project-local or PATH install.
    """
    return registry_fallback_spec(command) is not None


def registry_fallback_install_hint(command: Sequence[str]) -> str:
    """Build the project-local install guidance for a registry fallback.

    Args:
        command: Resolved ``[runner, spec, ...]`` command list.

    Returns:
        Multi-line guidance naming the pinned install commands and, when
        known, the Node runtime the pin requires.
    """
    spec = registry_fallback_spec(command) or ""
    package, _version = split_npm_spec(spec)
    lines = [
        f"Lintro prefers a project-local install of {package}. Add it to this project:",
        f"    bun add -D {spec}",
        f"    npm install -D {spec}",
    ]
    engines = NODE_ENGINE_REQUIREMENTS.get(package)
    if engines:
        lines.append(f"Note: {spec} requires Node {engines}.")
    return "\n".join(lines)


def _format_fallback_command(command: Sequence[str]) -> str:
    """Render a registry-fallback command for logs and user-facing hints.

    Every builder shape must round-trip, including npx's
    ``[npx, "--yes", "--package", spec, binary]``. Joining the resolved argv
    is the only representation that stays accurate for all of them.

    Args:
        command: Resolved command list, as returned by a command builder.

    Returns:
        Space-joined command suitable for wrapping in backticks.
    """
    return " ".join(command)


def registry_fallback_guidance(command: Sequence[str]) -> str:
    """Build the actionable message for a failed registry fallback.

    Args:
        command: Resolved ``[runner, spec, ...]`` command list.

    Returns:
        Message explaining what failed and how to make the tool resolve
        locally instead.
    """
    spec = registry_fallback_spec(command) or ""
    package, _version = split_npm_spec(spec)
    rendered = _format_fallback_command(command)
    return (
        f"{package} could not be run via `{rendered}`.\n"
        f"{registry_fallback_install_hint(command)}"
    )


def notify_registry_fallback_selected(command: Sequence[str]) -> None:
    """Warn once that a tool resolved to the registry fallback.

    The difference between the fast, lockfile-pinned local path and the
    fragile registry path is otherwise invisible until something breaks.

    Args:
        command: Resolved ``[runner, spec, ...]`` command list.
    """
    spec = registry_fallback_spec(command)
    if spec is None:
        return
    package, _version = split_npm_spec(spec)
    if package in _FALLBACK_NOTICES_EMITTED:
        return
    _FALLBACK_NOTICES_EMITTED.add(package)
    rendered = _format_fallback_command(command)
    logger.warning(
        f"No project-local or PATH install of {package} found; falling back to "
        f"`{rendered}`, which needs registry access.\n"
        f"{registry_fallback_install_hint(command)}",
    )
