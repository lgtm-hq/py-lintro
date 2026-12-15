"""Auth-mode detection for the Anthropic ``claude`` CLI transport.

``claude --bare`` disables OAuth session login: in bare mode the binary
authenticates *only* against an API key (``ANTHROPIC_API_KEY`` or an
``apiKeyHelper`` declared in Claude Code settings). Sending it unconditionally
therefore made ``lintro review --transport cli`` unusable for every
subscription-authenticated user, who has a perfectly working ``claude`` login
and no API key at all (#1838).

This module decides, per call, whether ``--bare`` is safe to send:

* ``CliBareMode.AUTO`` (default) -- send it only when an API key is reachable
  by the CLI, so a bare invocation can actually authenticate.
* ``CliBareMode.ALWAYS`` / ``CliBareMode.NEVER`` -- explicit escape hatches, so
  neither detection false-negative nor false-positive requires a ``PATH`` shim
  to work around.

The override is readable from config (``ai.providers.anthropic.cli_bare``) and from the
``LINTRO_CLI_BARE`` environment variable, which wins so CI can force a mode
without editing a checked-in config file.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from loguru import logger

from lintro.ai.enums import CliBareMode
from lintro.ai.providers.anthropic.metadata import (
    ANTHROPIC_MANAGED_SETTINGS_ENV,
    managed_settings_path,
)

__all__ = [
    "BARE_MODE_ENV",
    "CLAUDE_API_KEY_ENV",
    "claude_api_key_available",
    "claude_cli_env",
    "claude_settings_env_value",
    "resolve_bare_mode",
    "should_send_bare",
]

#: Environment variable that overrides the configured
#: ``ai.providers.anthropic.cli_bare`` policy.
BARE_MODE_ENV = "LINTRO_CLI_BARE"

#: The only API-key variable the ``claude`` binary itself reads. A custom
#: ``ai.api_key_env`` renames the variable lintro reads; the CLI transport
#: re-exports its value under this name into the subprocess environment
#: (:func:`claude_cli_env`, #2549), so the binary sees it, and the bare-mode
#: decision is taken against that same child environment.
CLAUDE_API_KEY_ENV = "ANTHROPIC_API_KEY"

#: Truthy/falsey spellings accepted by ``LINTRO_CLI_BARE`` in addition to the
#: :class:`CliBareMode` values themselves.
_BOOLEAN_ALIASES: dict[str, CliBareMode] = {
    "1": CliBareMode.ALWAYS,
    "true": CliBareMode.ALWAYS,
    "yes": CliBareMode.ALWAYS,
    "on": CliBareMode.ALWAYS,
    "0": CliBareMode.NEVER,
    "false": CliBareMode.NEVER,
    "no": CliBareMode.NEVER,
    "off": CliBareMode.NEVER,
}


#: Upper bound on settings-file bytes read. A Claude settings file is a few
#: hundred bytes; the cap keeps a pathological or hostile file at one of these
#: well-known paths from being slurped into memory on every provider call.
_MAX_SETTINGS_BYTES = 256 * 1024


def _settings_candidates(
    *,
    cwd: str | None,
    env: Mapping[str, str] | None = None,
) -> tuple[Path, ...]:
    """Return the Claude Code settings files that may declare ``apiKeyHelper``.

    Mirrors Claude Code's own settings hierarchy closely enough for a
    presence check: the enterprise-managed file, the user-level file
    (relocatable via ``CLAUDE_CONFIG_DIR``), and the project-level files under
    the working directory the CLI is spawned in.

    Args:
        cwd: Working directory the CLI subprocess runs in, or ``None`` for the
            current process directory.
        env: Environment to read; the process environment when ``None``.

    Returns:
        Candidate settings paths, in no particular precedence order — any one
        of them declaring a helper is enough.
    """
    environment: Mapping[str, str] = os.environ if env is None else env
    config_dir = environment.get("CLAUDE_CONFIG_DIR", "").strip()
    user_dir = Path(config_dir) if config_dir else Path.home() / ".claude"
    project_dir = Path(cwd) if cwd else Path.cwd()
    managed = managed_settings_path(
        override=environment.get(ANTHROPIC_MANAGED_SETTINGS_ENV),
    )
    return (
        *((managed,) if managed is not None else ()),
        user_dir / "settings.json",
        project_dir / ".claude" / "settings.json",
        project_dir / ".claude" / "settings.local.json",
    )


def _read_settings(path: Path) -> str | None:
    """Read a candidate settings file, refusing anything that is not one.

    Args:
        path: Candidate settings file.

    Returns:
        The file's text, or ``None`` when *path* is not a regular file, is
        unreadable, or is larger than a settings file plausibly is. Refusing
        non-regular files matters: a FIFO left at one of these well-known paths
        would otherwise block every provider call forever.
    """
    try:
        if not path.is_file():
            return None
        with path.open("rb") as handle:
            raw = handle.read(_MAX_SETTINGS_BYTES + 1)
        if len(raw) > _MAX_SETTINGS_BYTES:
            logger.debug(f"Ignoring oversized Claude settings file: {path}")
            return None
        return raw.decode("utf-8")
    except (OSError, ValueError):
        return None


def _declares_api_key_helper(path: Path) -> bool:
    """Return whether *path* is a settings file declaring ``apiKeyHelper``.

    Args:
        path: Candidate settings file.

    Returns:
        True when the file parses as a JSON object carrying a non-empty
        ``apiKeyHelper`` string. Unreadable or malformed files are treated as
        "no helper" rather than as an error: settings files are outside
        lintro's control and a broken one must not fail a review.
    """
    raw = _read_settings(path)
    if raw is None:
        return False
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        logger.debug(f"Ignoring unparseable Claude settings file: {path}")
        return False
    if not isinstance(data, dict):
        return False
    helper = data.get("apiKeyHelper")
    return isinstance(helper, str) and bool(helper.strip())


def claude_api_key_available(
    *,
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
    project_settings: bool = True,
) -> bool:
    """Return whether the ``claude`` CLI can authenticate from an API key.

    Args:
        cwd: Working directory the CLI subprocess runs in, used to locate
            project-level settings. Defaults to the current directory.
        env: Environment to read; the process environment when ``None``.
        project_settings: Whether the CLI will load the project-level
            settings files under *cwd*. False when it runs with
            ``--setting-sources user`` (#2925): a helper declared only there
            is never reached, so it must not count.

    Returns:
        True when ``ANTHROPIC_API_KEY`` is set to a non-empty value, or when a
        settings file the CLI will load declares an ``apiKeyHelper``.
    """
    environment: Mapping[str, str] = os.environ if env is None else env
    if environment.get(CLAUDE_API_KEY_ENV, "").strip():
        return True
    candidates = _settings_candidates(cwd=cwd, env=environment)
    if not project_settings:
        # The candidates end with the two project-level files.
        candidates = candidates[:-2]
    return any(_declares_api_key_helper(candidate) for candidate in candidates)


def claude_settings_env_value(
    name: str,
    *,
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return a variable the Claude Code settings files export to the CLI.

    A settings file's ``env`` block is applied to the ``claude`` process, so a
    base URL set there routes a run exactly as the environment variable would
    (#2867). The highest-precedence file declaring *name* wins: managed,
    then project-local, project, user.

    Args:
        name: The variable name to look up in the ``env`` blocks.
        cwd: Working directory the CLI subprocess runs in.
        env: Environment used to locate the settings files.

    Returns:
        The non-empty string value, or ``None`` when no file sets it.
    """
    environment: Mapping[str, str] = os.environ if env is None else env
    candidates = _settings_candidates(cwd=cwd, env=environment)
    # Claude Code's effective precedence: the managed file, then the
    # project-local file, the project file and the user file. The
    # candidates tuple ends with user, project, local, in that order.
    ordered = (*candidates[:-3], *reversed(candidates[-3:]))
    for candidate in ordered:
        text = _read_settings(candidate)
        if text is None:
            continue
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            # A broken or hostile settings file must not fail a review.
            continue
        if not isinstance(data, dict):
            continue
        block = data.get("env")
        if not isinstance(block, dict):
            continue
        value = block.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def resolve_bare_mode(configured: CliBareMode = CliBareMode.AUTO) -> CliBareMode:
    """Return the effective bare-mode policy, honouring the env override.

    Args:
        configured: The mode set in ``ai.providers.anthropic.cli_bare``.

    Returns:
        The mode named by ``LINTRO_CLI_BARE`` when it is set to a recognised
        value, otherwise *configured*. An unrecognised value is warned about and
        ignored, because silently guessing a mode is exactly the failure this
        issue was about.
    """
    raw = os.environ.get(BARE_MODE_ENV)
    if raw is None:
        return configured
    normalized = raw.strip().lower()
    if not normalized:
        return configured
    alias = _BOOLEAN_ALIASES.get(normalized)
    if alias is not None:
        return alias
    try:
        return CliBareMode(normalized)
    except ValueError:
        # The value itself is deliberately not echoed: environment content is
        # untrusted input and log sinks are not a place to replay it.
        logger.warning(
            f"Ignoring invalid {BARE_MODE_ENV}: expected one of "
            f"{', '.join(mode.value for mode in CliBareMode)} "
            "(or a recognized boolean alias).",
        )
        return configured


def should_send_bare(
    *,
    configured: CliBareMode = CliBareMode.AUTO,
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
    project_settings: bool = True,
) -> bool:
    """Decide whether this ``claude`` invocation may carry ``--bare``.

    Args:
        configured: The mode set in ``ai.providers.anthropic.cli_bare``.
        cwd: Working directory the CLI subprocess runs in.
        env: The environment the subprocess will see; the process
            environment when ``None``. The caller passes the child
            environment so a re-exported key (#2549) counts.
        project_settings: Whether the CLI will load the project-level
            settings under *cwd* (#2925). False for a call isolated from an
            untrusted cwd, so a pull request cannot plant an ``apiKeyHelper``
            that switches ``--bare`` on.

    Returns:
        True when ``--bare`` should be appended to the command line.
    """
    mode = resolve_bare_mode(configured)
    if mode is CliBareMode.ALWAYS:
        return True
    if mode is CliBareMode.NEVER:
        return False
    return claude_api_key_available(
        cwd=cwd,
        env=env,
        project_settings=project_settings,
    )


def claude_cli_env(
    *,
    api_key_env: str,
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return the variables to add to the ``claude`` subprocess environment.

    ``ai.api_key_env`` renames the variable lintro reads its API key from,
    and the ``api`` transport honours it. The ``claude`` binary reads only
    ``ANTHROPIC_API_KEY``, so the renamed variable's value is exported under
    that name for the child process (#2549). The configured name wins: when
    both the renamed variable and a literal ``ANTHROPIC_API_KEY`` are set,
    the child sees the configured one, because a user who renamed the
    variable asked for that credential and the ``api`` transport would use
    the same one. The parent environment is never written.

    Args:
        api_key_env: The resolved ``ai.api_key_env`` for the provider.
        env: Environment to read; the process environment when ``None``.

    Returns:
        ``{"ANTHROPIC_API_KEY": value}`` when the variable is renamed and set
        to a non-blank value, else an empty mapping.
    """
    if api_key_env == CLAUDE_API_KEY_ENV:
        return {}
    environment: Mapping[str, str] = os.environ if env is None else env
    value = environment.get(api_key_env, "")
    if not value.strip():
        return {}
    return {CLAUDE_API_KEY_ENV: value}
