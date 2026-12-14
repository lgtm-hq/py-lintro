"""Resolve whether a run emits the per-tool performance profile.

``lintro chk --profile`` and ``lintro fmt --profile`` turn the profile on for one
invocation. Some callers cannot add a flag (a CI wrapper that builds the command
line itself), so the same switch is also reachable from the environment and from
config.

Precedence, highest first:

1. the ``--profile`` flag (it can only turn the profile on);
2. the ``LINTRO_PROFILE`` environment variable (it can turn it on or off);
3. ``execution.profile`` in the lintro config;
4. off.

An unrecognised ``LINTRO_PROFILE`` value is ignored with a warning, the same way
an invalid ``LINTRO_VERSION_TIMEOUT`` is, so it never half-enables profiling.
"""

from __future__ import annotations

import os
from typing import Final

from loguru import logger

#: Environment variable that switches the performance profile on or off.
PROFILE_ENV_VAR: Final[str] = "LINTRO_PROFILE"

_TRUE_VALUES: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES: Final[frozenset[str]] = frozenset({"0", "false", "no", "off"})

#: Invalid values already reported, so a watch loop warns once per value.
_warned_values: set[str] = set()


def profile_from_env() -> bool | None:
    """Read ``LINTRO_PROFILE``.

    Returns:
        bool | None: ``True`` or ``False`` for a recognised value (trimmed,
            case-insensitive ``1/true/yes/on`` or ``0/false/no/off``). ``None``
            when the variable is unset, blank or not recognised; an
            unrecognised value is logged once per process and then ignored.
    """
    raw = os.environ.get(PROFILE_ENV_VAR)
    if raw is None:
        return None
    value = raw.strip().lower()
    if not value:
        return None
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    if raw not in _warned_values:
        _warned_values.add(raw)
        logger.warning(
            f"Invalid {PROFILE_ENV_VAR} '{raw}'; ignoring it "
            "(use 1/true/yes/on or 0/false/no/off)",
        )
    return None


def resolve_profile(*, flag: bool, configured: bool) -> bool:
    """Decide whether this run renders the performance profile.

    Args:
        flag: Whether ``--profile`` was passed.
        configured: The ``execution.profile`` config value.

    Returns:
        bool: ``True`` when the flag is set; otherwise the ``LINTRO_PROFILE``
            value when it is recognised; otherwise ``configured``.
    """
    if flag:
        return True
    env_value = profile_from_env()
    if env_value is not None:
        return env_value
    return configured
