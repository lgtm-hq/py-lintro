"""Shared usage and abort handling for check and format."""

from collections.abc import Iterator
from contextlib import contextmanager

import click
import yaml

from lintro.config.config_loader import get_config
from lintro.exceptions.errors import ConfigurationError, RunAbortedError
from lintro.utils.execution.exit_codes import usage_error_exit_code


def _resolve_exit_code_detail(flag: bool | None) -> bool:
    """Resolve the exit-code contract for a run that stopped on an error.

    Args:
        flag: The ``--exit-code-detail`` / ``--no-exit-code-detail`` value, or
            None when neither was given.

    Returns:
        The flag when given, otherwise ``execution.exit_code_detail`` when the
        config loads, otherwise False.
    """
    if flag is not None:
        return flag
    try:
        return get_config().execution.exit_code_detail is True
    except (ConfigurationError, yaml.YAMLError):
        return False


def usage_code(flag: bool | None) -> int:
    """Resolve the usage error code for a command.

    Args:
        flag: Explicit detail setting, or None to consult check configuration.

    Returns:
        The command's exit code for invalid input.
    """
    return usage_error_exit_code(detail=_resolve_exit_code_detail(flag))


@contextmanager
def handle_run_errors(exit_code_detail: bool | None) -> Iterator[None]:
    """Report configuration and run errors under the selected contract.

    Args:
        exit_code_detail: Explicit setting, or None for configured check runs.

    Yields:
        None: Run the command with CLI error handling.

    Raises:
        SystemExit: The corresponding usage or abort code.
        yaml.YAMLError: Invalid YAML under the original contract.
    """
    try:
        yield
    except ConfigurationError as exc:
        # The lintro config, or a baseline file the user named, could not be
        # loaded: a bad invocation, so 2 under the detailed contract.
        click.echo(str(exc), err=True)
        raise SystemExit(usage_code(exit_code_detail)) from exc
    except yaml.YAMLError as exc:
        # A lintro config that is not valid YAML is the same bad invocation.
        # Without the detailed contract the error escapes as it always has.
        if not _resolve_exit_code_detail(exit_code_detail):
            raise
        click.echo(
            f"Error: the lintro configuration is not valid YAML: {exc}",
            err=True,
        )
        raise SystemExit(usage_error_exit_code(detail=True)) from exc
    except RunAbortedError as exc:
        click.echo(f"Error: {exc}", err=True)
        raise SystemExit(exc.exit_code) from exc
