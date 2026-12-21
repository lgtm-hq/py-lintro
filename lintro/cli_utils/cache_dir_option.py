"""Shared ``--cache-dir`` option for ``lintro chk`` and ``lintro fmt`` (#3830)."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import click

from lintro.utils.native_cache import CACHE_DIR_ENV, resolve_cache_root

_F = TypeVar("_F", bound=Callable[..., object])

_HELP: str = (
    "Root directory for the tools' own caches. A tool whose cache lintro can "
    "move (mypy, ruff, pylint) uses <path>/<tool>/<fingerprint>/, keyed by "
    "platform, runtime, tool version and config. A cache location set for the "
    f"tool itself is kept. Overrides {CACHE_DIR_ENV}."
)


def _resolve(
    _ctx: click.Context,
    _param: click.Parameter,
    value: str | None,
) -> Path | None:
    """Validate the cache root from the flag or, without it, the environment.

    Args:
        _ctx: Click context (unused).
        _param: Click parameter (unused).
        value: The ``--cache-dir`` value, or None when the flag was not given.

    Returns:
        The validated root, or None when neither source names one.

    Raises:
        click.BadParameter: The value is empty or unsafe; names its source.
    """
    source = "--cache-dir"
    if value is None:
        value, source = os.environ.get(CACHE_DIR_ENV), CACHE_DIR_ENV
    if value is None:
        return None
    try:
        return resolve_cache_root(value)
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint=source) from exc


def cache_dir_option(func: _F) -> _F:
    """Attach ``--cache-dir`` to a command.

    Args:
        func: Click command callback to decorate.

    Returns:
        The decorated callback, receiving ``cache_dir`` as a validated path
        or None.
    """
    decorator = click.option(
        "--cache-dir",
        "cache_dir",
        default=None,
        metavar="PATH",
        callback=_resolve,
        help=_HELP,
    )
    return decorator(func)
