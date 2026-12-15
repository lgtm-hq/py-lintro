"""Fail-closed gate for the agent CLIs' project-config isolation (#2925).

On a ``lintro review --pr`` run the CLI's working directory is the pull
request's head worktree, so the Claude and Codex providers start their binary
with flags that keep it from loading project configuration from there. Those
flags are a security bound, like the read-only ``--tools`` list: a binary that
does not offer them, or that is older than the release in which they cover
everything they need to, is refused before any session starts. The reactive
unknown-option backstop would otherwise drop a flag and run with the pull
request's configuration loaded.
"""

from __future__ import annotations

from lintro.ai.exceptions import AINotAvailableError
from lintro.ai.providers.cli_contracts import flag_named_in, format_version
from lintro.ai.providers.cli_transport import CliTransport

__all__ = ["require_isolation_flags"]


async def require_isolation_flags(
    *,
    cli: CliTransport,
    flags: tuple[str, ...],
    cli_name: str,
    min_version: tuple[int, ...] | None = None,
) -> None:
    """Refuse an isolated call the binary cannot make safely.

    Args:
        cli: The provider's CLI transport; its ``--help`` and ``--version``
            probes are cached.
        flags: The isolation flags the call will send.
        cli_name: Display name for the error, e.g. ``"Claude CLI"``.
        min_version: Oldest release whose flags isolate fully. When set, a
            binary below it, or whose version cannot be read, is refused:
            an unverified version is not a safe one.

    Raises:
        AINotAvailableError: When ``--help`` is unreadable or does not name
            one of *flags*, or the version is below *min_version* or unknown.
    """
    contract = cli.contract
    hint = contract.upgrade_hint if contract is not None else ""
    if min_version is not None:
        version = await cli.binary_version()
        if version is None or version < min_version:
            shown = "unknown" if version is None else format_version(version)
            raise AINotAvailableError(
                f"{cli_name} {shown} cannot be verified to isolate the pull "
                "request's project configuration (needs "
                f"{format_version(min_version)} or newer), so no review session "
                f"is started. {hint}",
            )
    help_text = await cli.help_text()
    lowered = help_text.lower() if help_text is not None else ""
    missing = [flag for flag in flags if not flag_named_in(lowered, flag)]
    if help_text is not None and not missing:
        return
    why = (
        "its --help could not be read"
        if help_text is None
        else f"it does not offer {', '.join(missing)}"
    )
    raise AINotAvailableError(
        f"{cli_name} cannot be isolated from the pull request's project "
        f"configuration ({why}), so no review session is started. {hint}",
    )
