"""Provenance of effective per-tool option values (#3677).

The run configures each tool through one path
(``configure_tool_for_execution``). When it is handed an
:class:`OptionProvenance`, every layer of that path records where each value
it applied came from. ``lintro config explain`` passes one; a normal run
passes none and behaves exactly as before.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from lintro.enums.option_source_kind import OptionSourceKind


@dataclass(frozen=True)
class OptionSource:
    """Where one effective option value was set.

    Attributes:
        kind: The kind of place.
        file: The file that holds the value, when there is one.
        key: The key or flag inside that place, spelled as a user writes it,
            for example ``tools.ruff.timeout`` or ``[tool.lintro.ruff] timeout``.
    """

    kind: OptionSourceKind
    file: str | None = None
    key: str | None = None

    def describe(self) -> str:
        """Render the source for people.

        Returns:
            For example ``.lintro-config.yaml: tools.ruff.timeout`` or
            ``plugin default``.
        """
        label = self.key or str(self.kind).replace("-", " ")
        if self.kind is OptionSourceKind.PLUGIN_DEFAULT:
            return "plugin default"
        return f"{self.file}: {label}" if self.file else label


def _yaml_kind(path: str | None) -> OptionSourceKind:
    """Classify a config file by its syntax.

    Args:
        path: File the option was read from.

    Returns:
        ``pyproject`` for a TOML file, ``lintro-config`` otherwise.
    """
    if path is not None and Path(path).suffix == ".toml":
        return OptionSourceKind.PYPROJECT
    return OptionSourceKind.LINTRO_CONFIG


@dataclass
class OptionProvenance:
    """Recorder the configuration path writes sources into.

    Later layers overwrite earlier ones, so after configuration each key
    holds the source of the value in force.

    Attributes:
        project_path: The project config file selected for the run.
        global_path: The user-level ``.lintro-config.yaml``, if loaded.
        toml_path: The ``pyproject.toml`` whose ``[tool.lintro]`` applies.
        global_keys: Dotted YAML leaves the user-level file supplied and the
            project file did not override, as the loader tracked them.
        auto_install_origin: What decided the run-wide auto-install setting.
        sources: Option name to the source of its effective value.
    """

    project_path: str | None = None
    global_path: str | None = None
    toml_path: str | None = None
    global_keys: frozenset[str] = frozenset()
    auto_install_origin: str | None = None
    sources: dict[str, OptionSource] = field(default_factory=dict)

    def is_global_leaf(self, tool: str, key: str) -> bool:
        """Tell whether the user-level file supplied ``tools.<tool>.<key>``.

        Args:
            tool: Tool name, in either spelling.
            key: Key under the tool's block.

        Returns:
            True when the loader credits the leaf to the user-level file.
        """
        spellings = {tool, tool.replace("-", "_"), tool.replace("_", "-")}
        return any(f"tools.{name}.{key}" in self.global_keys for name in spellings)

    def record(self, key: str, source: OptionSource) -> None:
        """Record the source of a value that was just applied.

        Args:
            key: Plugin option name.
            source: Where the applied value came from.
        """
        self.sources[key] = source

    def record_yaml(
        self,
        tool: str,
        key: str,
        *,
        is_global: bool | None = None,
    ) -> None:
        """Record a value applied from a ``tools.<name>`` key.

        Args:
            tool: Registered tool name.
            key: Option name under ``tools.<name>``.
            is_global: Whether the user-level file supplied it; None looks
                the leaf up in :attr:`global_keys`.
        """
        if is_global is None:
            is_global = self.is_global_leaf(tool, key)
        path = self.global_path if is_global else self.project_path
        self.record(
            key,
            OptionSource(_yaml_kind(path), file=path, key=f"tools.{tool}.{key}"),
        )

    def record_toml(
        self,
        tool: str,
        key: str,
        *,
        table: bool = True,
        spelled: str | None = None,
    ) -> None:
        """Record a value applied from ``[tool.lintro]``.

        Args:
            tool: Registered tool name.
            key: Option name the value was applied as.
            table: Whether the per-tool table, not ``[tool.lintro]`` itself,
                held the key.
            spelled: The key as written in the file, when it differs.
        """
        where = f"[tool.lintro.{tool}]" if table else "[tool.lintro]"
        self.record(
            key,
            OptionSource(
                OptionSourceKind.PYPROJECT,
                file=self.toml_path,
                key=f"{where} {spelled or key}",
            ),
        )

    def record_cli(self, tool: str, key: str) -> None:
        """Record a ``--tool-options`` value.

        Args:
            tool: Registered tool name.
            key: Option name.
        """
        self.record(
            key,
            OptionSource(OptionSourceKind.CLI, key=f"--tool-options {tool}:{key}"),
        )

    def record_run(self, key: str, detail: str) -> None:
        """Record a value the run itself set.

        Args:
            key: Plugin option name.
            detail: What decided the value, in a few words.
        """
        self.record(key, OptionSource(OptionSourceKind.RUN, key=detail))
