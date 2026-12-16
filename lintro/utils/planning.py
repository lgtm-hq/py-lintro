"""Read-only planning for ``lintro config explain`` (#3677).

Explaining a tool builds the same plan a check runs, but must not write a
file or run a tool. Inside :func:`read_only_planning` the shared run code
skips its side effects:

- the version gate does not probe the tool (a probe can write, as Semgrep
  writes its settings and log under ``$HOME``);
- a tool snapshot missing from the cache raises :class:`ProbeRefusedError`
  before any probe is spawned, and the cache is not written;
- a config lintro would generate from ``defaults.<tool>`` is rendered but not
  written. Its argv holds a placeholder, and the content is kept on the
  session so the report can show it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from lintro.models.core.check_plan import GeneratedConfig


class ProbeRefusedError(RuntimeError):
    """A snapshot is not cached, and read-only planning will not probe it.

    Attributes:
        tools: The tools whose snapshot would need a probe.
    """

    tools: list[str]

    def __init__(self, tools: list[str]) -> None:
        """Name the tools that were not probed.

        Args:
            tools: Tools missing from the snapshot cache.
        """
        super().__init__(f"not probed during read-only planning: {', '.join(tools)}")
        self.tools = list(tools)


@dataclass
class PlanningSession:
    """What a read-only plan produced instead of writing it.

    Attributes:
        generated: Configs lintro would have written, in order.
    """

    generated: list[GeneratedConfig] = field(default_factory=list)

    def generate(self, tool: str, suffix: str, content: str) -> GeneratedConfig:
        """Record a config lintro would write, and name its placeholder.

        Args:
            tool: Tool the config is for.
            suffix: File suffix the tool needs, such as ``.json``.
            content: The exact file content a run writes.

        Returns:
            The recorded config; its placeholder stands for the file in argv.
        """
        config = GeneratedConfig(
            tool=tool,
            placeholder=f"<lintro-generated-{tool}-defaults{suffix}>",
            suffix=suffix,
            content=content,
        )
        self.generated.append(config)
        return config

    def find(self, placeholder: str) -> GeneratedConfig | None:
        """Look up a generated config by its argv placeholder.

        Args:
            placeholder: A command-line argument.

        Returns:
            The config the placeholder stands for, if any.
        """
        return next((g for g in self.generated if g.placeholder == placeholder), None)


_SESSION: ContextVar[PlanningSession | None] = ContextVar(
    "lintro_read_only_planning",
    default=None,
)


@contextmanager
def read_only_planning() -> Iterator[PlanningSession]:
    """Plan without side effects for the duration of the block.

    Yields:
        PlanningSession: Collects what would otherwise have been written.
    """
    session = PlanningSession()
    token = _SESSION.set(session)
    try:
        yield session
    finally:
        _SESSION.reset(token)


def planning_session() -> PlanningSession | None:
    """Return the active read-only planning session.

    Returns:
        The session inside :func:`read_only_planning`, otherwise None.
    """
    return _SESSION.get()
