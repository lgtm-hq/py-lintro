"""Decide which rules a Semgrep run loads (#3614).

Precedence, highest first:

1. The lintro ``config`` option, when set explicitly (CLI ``--tool-options``,
   ``.lintro-config.yaml`` or ``[tool.lintro.semgrep]``): one ``--config`` per
   entry. An explicit ``auto`` stays ``auto``.
2. ``SEMGREP_RULES``, when it holds at least one entry: Semgrep reads it
   itself, so no ``--config`` is passed.
3. ``.semgrep.yml``, ``.semgrep.yaml`` and ``.semgrep/`` in the directory
   Semgrep runs from: one ``--config`` each. Semgrep stopped reading these on
   its own in 1.38.0 and aborts when one sits in its working directory without
   ``--config``, so this tier is lintro policy, not upstream behaviour.
4. Nothing: Semgrep's own default, the registry ``auto`` ruleset.

Enabled rule packs are extra ``--config`` entries in every tier. Passing any
``--config`` makes Semgrep ignore ``SEMGREP_RULES``, so with packs tier 2
expands the variable into explicit entries, and tier 4 runs the packs alone
instead of adding registry rules.

The resolution is made once per scan and every batch reuses its arguments.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path

from lintro.enums.native_config_status import NativeConfigStatus
from lintro.models.core.check_plan import NativeConfig
from lintro.tools.core.option_validators import normalize_str_or_list
from lintro.utils.option_paths import option_path_value
from lintro.utils.tool_metadata import ToolNote
from lintro.utils.url_redaction import display_url, is_url

SEMGREP_RULES_ENV: str = "SEMGREP_RULES"
REGISTRY_AUTO: str = "auto"
# Files first, in the order Semgrep's own deprecation message names them.
LOCAL_CONFIG_FILES: tuple[str, ...] = (".semgrep.yml", ".semgrep.yaml")
LOCAL_CONFIG_DIR: str = ".semgrep"
# Semgrep's settings file is not a rule file: a directory holding nothing
# else is not a rule configuration, and passing one that holds it fails.
_SETTINGS_FILES: frozenset[str] = frozenset({"settings.yml", "settings.yaml"})
_REGISTRY_PREFIXES: tuple[str, ...] = ("p/", "r/", "s/")
# Rule test fixtures, which Semgrep's directory loader does not load.
_FIXTURE_SUFFIXES: tuple[str, ...] = (
    ".test.yml",
    ".test.yaml",
    ".fixed.yml",
    ".fixed.yaml",
)


class RuleOrigin(StrEnum):
    """Where a Semgrep run's rules came from, highest precedence first."""

    LINTRO_CONFIG = auto()
    SEMGREP_RULES = auto()
    LOCAL_CONFIG = auto()
    SEMGREP_DEFAULT = auto()


@dataclass(frozen=True)
class RuleSource:
    """The rules one Semgrep scan loads, and the arguments that select them.

    Attributes:
        origin: The precedence tier that supplied the rules.
        rules: Rule entries from that tier, excluding packs; ``("auto",)``
            for Semgrep's default.
        packs: Enabled rule pack names.
        configs: Every ``--config`` value to pass, packs included; empty
            when Semgrep picks its rules itself.
    """

    origin: RuleOrigin
    rules: tuple[str, ...]
    packs: tuple[str, ...]
    configs: tuple[str, ...]

    @property
    def uses_auto(self) -> bool:
        """Whether the scan loads the registry ``auto`` ruleset.

        Returns:
            True when ``auto`` is one of the rule entries in effect.
        """
        return REGISTRY_AUTO in self.rules

    @property
    def remote_urls(self) -> tuple[str, ...]:
        """The exact rule URLs Semgrep is given, which may carry secrets.

        Returns:
            Every rule entry and ``--config`` value that is a URL.
        """
        return tuple(entry for entry in (*self.rules, *self.configs) if is_url(entry))

    def note(self, cwd: str | None) -> ToolNote:
        """Describe the rule source for the result's notes.

        Args:
            cwd: Directory Semgrep ran from, used to tell local paths from
                registry rulesets.

        Returns:
            A note naming the source, its entries, any packs, and whether
            registry or remote rules are in use. A URL is shown by scheme
            and host only: its userinfo, path, query and fragment can hold
            credentials or a signed token, and only Semgrep's argv gets them.
        """
        named = ", ".join(display_url(rule) for rule in self.rules)
        where = {
            RuleOrigin.LINTRO_CONFIG: f"the lintro config option ({named})",
            RuleOrigin.SEMGREP_RULES: f"{SEMGREP_RULES_ENV} ({named})",
            RuleOrigin.LOCAL_CONFIG: f"the repository's Semgrep config ({named})",
            RuleOrigin.SEMGREP_DEFAULT: (
                "rule packs only; no config, SEMGREP_RULES or local config set"
                if not self.rules
                else "Semgrep's default (auto), as no config, SEMGREP_RULES or "
                "local config is set"
            ),
        }[self.origin]
        sentences = [f"Semgrep rules: {where}."]
        if self.packs:
            sentences.append(f"Rule packs: {', '.join(self.packs)}.")
        registry = registry_entries(self.rules, cwd)
        if registry:
            sentences.append(f"Registry rules in use: {', '.join(registry)}.")
        remote = [display_url(rule) for rule in self.rules if is_url(rule)]
        if remote:
            sentences.append(f"Remote rules in use: {', '.join(remote)}.")
        summary = {
            RuleOrigin.LINTRO_CONFIG: "rules: lintro config",
            RuleOrigin.SEMGREP_RULES: f"rules: {SEMGREP_RULES_ENV}",
            # A .semgrep/ beside settings.yml lists every rule file.
            RuleOrigin.LOCAL_CONFIG: (
                f"rules: {named}" if len(self.rules) <= 3 else "rules: local config"
            ),
            RuleOrigin.SEMGREP_DEFAULT: (
                "rules: packs only" if not self.rules else "rules: registry auto"
            ),
        }[self.origin]
        if registry and self.origin is not RuleOrigin.SEMGREP_DEFAULT:
            summary += " (registry)"
        if remote:
            summary += " (remote)"
        return ToolNote(summary=summary, message=" ".join(sentences))


def registry_entries(rules: Sequence[str], cwd: str | None) -> list[str]:
    """Return the entries Semgrep fetches from its registry.

    Args:
        rules: Rule entries, as passed to ``--config``.
        cwd: Directory Semgrep runs from; an entry naming an existing path
            there is a local file, whatever its prefix.

    Returns:
        ``auto`` and the ``p/``, ``r/`` and ``s/`` rulesets, in order.
    """
    root = Path(cwd) if cwd is not None else Path.cwd()
    return [
        rule
        for rule in rules
        if rule == REGISTRY_AUTO
        or (rule.startswith(_REGISTRY_PREFIXES) and not (root / rule).exists())
    ]


def split_semgrep_rules(value: str | None) -> list[str]:
    """Split ``SEMGREP_RULES`` the way Semgrep's command line (click) does.

    Args:
        value: The variable's value, or None when unset.

    Returns:
        Whitespace-separated entries, with no shell quoting; empty when the
        variable is unset or blank, which Semgrep treats as absent.
    """
    return value.split() if value else []


def local_configs(root: Path) -> list[str]:
    """Return the repository Semgrep configs in Semgrep's working directory.

    Args:
        root: Directory Semgrep runs from.

    Returns:
        Each present config as a ``--config`` value relative to ``root``, so
        rule ids carry no machine-specific path prefix. ``.semgrep/`` is
        passed whole, unless it also holds Semgrep's settings file, which
        Semgrep would reject as a rule file: then each rule file is passed,
        which gives the same rule ids.
    """
    found = [name for name in LOCAL_CONFIG_FILES if (root / name).is_file()]
    directory = root / LOCAL_CONFIG_DIR
    rule_files = _rule_files(directory)
    if not rule_files:
        return found
    if any((directory / name).exists() for name in _SETTINGS_FILES):
        found.extend(path.relative_to(root).as_posix() for path in rule_files)
    else:
        found.append(f"{LOCAL_CONFIG_DIR}/")
    return found


def _rule_files(directory: Path) -> list[Path]:
    """List the rule YAML files in a ``.semgrep/`` directory.

    Args:
        directory: Candidate configuration directory.

    Returns:
        Sorted ``.yml`` and ``.yaml`` files, skipping hidden entries, rule
        test fixtures (``*.test.yml``, ``*.fixed.yml`` and their ``.yaml``
        forms, which Semgrep's directory loader skips) and the top-level
        settings file; empty when ``directory`` is not one.
    """
    if not directory.is_dir():
        return []
    return sorted(
        path
        for path in directory.rglob("*")
        if path.suffix in {".yml", ".yaml"}
        and path.is_file()
        and not path.name.endswith(_FIXTURE_SUFFIXES)
        and not any(part.startswith(".") for part in path.relative_to(directory).parts)
        and not (path.parent == directory and path.name in _SETTINGS_FILES)
    )


def validate_config(config: object) -> list[str] | str | None:
    """Validate the ``config`` option: one entry or a list of entries.

    Args:
        config: Option value, or None when unset.

    Returns:
        The value, unchanged when it is a string or None.

    Raises:
        ValueError: If the value is not a string or list of strings, or has
            an empty entry or no entry.
    """
    entries = normalize_str_or_list(config, "config")
    if entries is None:
        return None
    if not entries or not all(entry.strip() for entry in entries):
        raise ValueError(
            "config must be a non-empty rule source (auto, a ruleset such as "
            "p/python, or a rule file or directory), or a list of them",
        )
    return config if isinstance(config, str) else list(entries)


def resolve_rule_source(
    *,
    config: object,
    config_explicit: bool,
    packs: Sequence[str],
    pack_paths: Sequence[str],
    cwd: str | None,
) -> RuleSource:
    """Pick the rules for a Semgrep run by the module's precedence.

    Args:
        config: The validated ``config`` option: a string or list of strings.
        config_explicit: Whether the user set ``config``.
        packs: Enabled rule pack names.
        pack_paths: The packs' installed rule files, in the same order.
        cwd: Directory Semgrep runs from; None means the current directory.

    Returns:
        The chosen source and its ``--config`` arguments. ``SEMGREP_RULES``
        is read from this process's environment, which Semgrep inherits.
    """
    extra = tuple(option_path_value(path) for path in pack_paths)
    names = tuple(packs)
    if config_explicit:
        rules = tuple(normalize_str_or_list(config, "config") or [])
        configs = tuple(option_path_value(rule) for rule in rules) + extra
        return RuleSource(RuleOrigin.LINTRO_CONFIG, rules, names, configs)
    env_rules = tuple(split_semgrep_rules(os.environ.get(SEMGREP_RULES_ENV)))
    if env_rules:
        # Semgrep ignores the variable once any --config is given, so packs
        # need its entries spelled out. Relative entries stay relative:
        # Semgrep resolves them against the directory it runs from, as it
        # would for the variable, and rule ids keep the same prefix. A
        # leading ~ is expanded first, as Semgrep expands it in the variable.
        configs = (
            tuple(option_path_value(rule) for rule in env_rules) + extra
            if extra
            else ()
        )
        return RuleSource(RuleOrigin.SEMGREP_RULES, env_rules, names, configs)
    root = Path(cwd) if cwd is not None else Path.cwd()
    local = tuple(local_configs(root))
    if local:
        return RuleSource(RuleOrigin.LOCAL_CONFIG, local, names, local + extra)
    if extra:
        return RuleSource(RuleOrigin.SEMGREP_DEFAULT, (), names, extra)
    # A .semgrep/ with no rule file is not a rule config, but Semgrep aborts
    # on an empty one when no --config is given, so name its default.
    configs = (REGISTRY_AUTO,) if (root / LOCAL_CONFIG_DIR).exists() else ()
    return RuleSource(RuleOrigin.SEMGREP_DEFAULT, (REGISTRY_AUTO,), names, configs)


def semgrep_native_config(source: RuleSource, cwd: str | None) -> NativeConfig:
    """Describe the rule config a scan loads, from its actual ``--config``.

    The status follows the command line, not the origin tier: whatever lintro
    passes with ``--config`` is what Semgrep loads, packaged rule packs
    included. URLs are shown by scheme and host only, as in the run's notes.

    Args:
        source: The resolved rule source of the scan.
        cwd: Directory Semgrep runs from.

    Returns:
        The rule config entry for ``lintro config explain`` (#3677).
    """
    packs = f" Rule packs: {', '.join(source.packs)}." if source.packs else ""
    if not source.configs:
        env_files = [
            rule
            for rule in source.rules
            if rule not in registry_entries(source.rules, cwd)
        ]
        if source.origin is RuleOrigin.SEMGREP_RULES and env_files:
            # No --config: Semgrep reads the variable itself.
            return NativeConfig(
                NativeConfigStatus.SELECTED,
                path=", ".join(display_url(rule) for rule in env_files),
                detail=f"No --config is passed; Semgrep reads {SEMGREP_RULES_ENV}.",
            )
        if source.origin is RuleOrigin.SEMGREP_RULES:
            shown = ", ".join(source.rules)
            return NativeConfig(
                NativeConfigStatus.NONE,
                detail=f"No --config is passed; Semgrep reads {SEMGREP_RULES_ENV}, "
                f"which names only registry rulesets ({shown}), so no config file "
                "is loaded.",
            )
        return NativeConfig(
            NativeConfigStatus.NONE,
            detail="No --config is passed, so Semgrep uses its registry default "
            "(auto) and loads no config file.",
        )
    registry = set(registry_entries(source.configs, cwd))
    files = [entry for entry in source.configs if entry not in registry]
    shown = ", ".join(display_url(entry) for entry in source.configs)
    origin = {
        RuleOrigin.LINTRO_CONFIG: "the semgrep config option",
        RuleOrigin.SEMGREP_RULES: f"{SEMGREP_RULES_ENV}, spelled out for the packs",
        RuleOrigin.LOCAL_CONFIG: "the repository's Semgrep config in the "
        "directory Semgrep runs from",
        RuleOrigin.SEMGREP_DEFAULT: "the enabled rule packs alone",
    }[source.origin]
    if not files:
        return NativeConfig(
            NativeConfigStatus.NONE,
            detail=f"Only registry rulesets are passed with --config ({shown}), "
            f"from {origin}; no config file is loaded.{packs}",
        )
    return NativeConfig(
        NativeConfigStatus.SELECTED,
        path=shown,
        detail=f"Passed with --config, from {origin}.{packs}",
    )
