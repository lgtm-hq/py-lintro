"""Fail-closed gate for the agent CLIs' project-config isolation flags (#2925).

On a ``lintro review --pr`` run the CLI's working directory is the pull
request's head worktree, so the Claude and Codex providers start their binary
with flags that keep it from loading project configuration from there. Those
flags are a security bound, like the read-only ``--tools`` list: a binary that
does not offer them is refused before any session starts, rather than having
the reactive unknown-option backstop drop a flag and run with the pull
request's configuration loaded.
"""

from __future__ import annotations

from lintro.ai.exceptions import AINotAvailableError
from lintro.ai.providers.cli_contracts import flag_named_in
from lintro.ai.providers.cli_transport import CliTransport

__all__ = ["require_isolation_flags"]


async def require_isolation_flags(
    *,
    cli: CliTransport,
    flags: tuple[str, ...],
    cli_name: str,
) -> None:
    """Refuse an isolated call when the binary's help does not name every flag.

    Args:
        cli: The provider's CLI transport; its ``--help`` probe is cached.
        flags: The isolation flags the call will send.
        cli_name: Display name for the error, e.g. ``"Claude CLI"``.

    Raises:
        AINotAvailableError: When ``--help`` is unreadable or does not name
            one of *flags*.
    """
    help_text = await cli.help_text()
    lowered = help_text.lower() if help_text is not None else ""
    missing = [flag for flag in flags if not flag_named_in(lowered, flag)]
    if help_text is not None and not missing:
        return
    contract = cli.contract
    hint = contract.upgrade_hint if contract is not None else ""
    why = (
        "its --help could not be read"
        if help_text is None
        else f"it does not offer {', '.join(missing)}"
    )
    raise AINotAvailableError(
        f"{cli_name} cannot be isolated from the pull request's project "
        f"configuration ({why}), so no review session is started. {hint}",
    )
