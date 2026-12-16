"""Plan and review native configuration additions for lintro init."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import click

from lintro.ai.paths import atomic_write_bytes
from lintro.cli_utils.config_explain import ExplainError, configure_for_planning
from lintro.cli_utils.config_explain_options import requested_config
from lintro.config.config_loader import (
    LINTRO_CONFIG_FILENAME,
    build_config_from_dict,
    load_config,
)
from lintro.config.generated import (
    CONFIG_ERRORS,
    NATIVE_FILES,
    Recipe,
    native_diff,
)
from lintro.config.lintro_config import LintroConfig
from lintro.config.native_edits import add_native, record_generated
from lintro.config.tool_config_generator import find_native_config
from lintro.enums.option_kind import OptionKind
from lintro.plugins.base import BaseToolPlugin
from lintro.tools.core.line_length_resolution import RUFF_STANDALONE_CONFIGS
from lintro.tools.html_validate.stdin_route import flat_config
from lintro.utils.path_utils import find_file_upward
from lintro.utils.planning import read_only_planning
from lintro.utils.yaml_loader import has_anchors_or_tags, safe_load


@dataclass(frozen=True)
class _Change:
    """One exact before/after pair, retained until the whole plan is validated."""

    path: Path
    before: str | None
    after: str

    def apply(self) -> None:
        """Refuse concurrent edits, dangling symlinks and unreviewed replacements."""
        if self.before is None:
            with self.path.open("xb") as stream:
                stream.write(self.after.encode())
        else:
            if self.path.is_symlink() or self.path.read_bytes() != self.before.encode():
                raise click.ClickException(f"{self.path} changed during init. Retry.")
            atomic_write_bytes(self.path, self.after.encode())


def _discovered(tool: BaseToolPlugin) -> Path | None:
    """Use the same native discovery and filenames as tool execution."""
    name = tool.definition.name
    root = Path.cwd()
    if name == "ruff":
        return find_file_upward(root, [*RUFF_STANDALONE_CONFIGS, "pyproject.toml"])
    if name == "html_validate":
        return flat_config(root) or find_file_upward(
            root,
            tool.definition.native_configs,
        )
    # Also protect executable spellings outside the fallback generator's
    # discovery set. They must never be shadowed by a generated JSON file.
    if name in {"prettier", "markdownlint"}:
        stem = ".prettierrc" if name == "prettier" else ".markdownlint-cli2"
        paths = [
            f"{stem}.{suffix}" for suffix in ("ts", "mts", "cts", "js", "mjs", "cjs")
        ]
        script = find_file_upward(root, paths)
        if script:
            return script
    return find_native_config(name)


def _skip_reason(name: str, config: LintroConfig, selected: set[str]) -> str | None:
    """Protect an explicitly selected source and any competing native config."""
    with read_only_planning():
        tool, provenance, _ = configure_for_planning(name, config, ".", {}, selected)
    selector = requested_config(tool, provenance)
    if selector:
        return f"{selector.option} selects a different source"
    if name == "yamllint" and tool.options.get("config_data"):
        return "config_data supplies the rules"
    # html-validate's built-in presets have no corresponding plugin option.
    if name != "html_validate":
        key = "config_data" if name == "yamllint" else "line_length"
        spec = tool.definition.option_kinds.get(key)
        if spec is None or spec.kind is not OptionKind.RULE:
            return f"{key} is not a native rule"
    found = _discovered(tool)
    if found and found != Path.cwd() / NATIVE_FILES[name]:
        return f"{found} is report-only"
    return None


def _review(
    recipe: Recipe,
    before: str,
    after: str,
    previous: dict[str, Any],
) -> bool:
    """Require confirmation for edits and for acknowledging a changed recipe."""
    if before != after:
        click.echo(native_diff(recipe.name, before, after))
        return click.confirm(f"Add missing keys to {recipe.name}?", default=False)
    expected = recipe.record(before)
    if previous and any(
        previous.get(key) != expected[key] for key in ("recipe", "inputs_hash")
    ):
        click.echo(recipe.changes(before))
        return click.confirm(
            f"Keep {recipe.name} as-is and acknowledge the new recipe?",
            default=False,
        )
    return False


def _matches_render(path: Path, rendered: str) -> bool:
    """Compare exact bytes without decoding or buffering arbitrary existing files."""
    expected = rendered.encode()
    try:
        with path.open("rb") as stream:
            return stream.read(len(expected) + 1) == expected
    except OSError:
        return False


def _plan_file(
    recipe: Recipe,
    previous: dict[str, Any],
    *,
    update: bool,
) -> _Change | None:
    """New files are exclusive creates. Existing files are opt-in and additive."""
    path = Path(recipe.name)
    if path.is_symlink():
        click.echo(f"Skipped {path} (symlink)")
        return None
    if not path.exists():
        return _Change(path, None, add_native(recipe.name, "", recipe.settings))
    if not previous and path.is_file():
        rendered = add_native(recipe.name, "", recipe.settings)
        if _matches_render(path, rendered):
            click.echo(f"Tracking {path} (matches recipe)")
            return _Change(path, rendered, rendered)
    if not update:
        click.echo(f"Skipped {path} (already exists)")
        return None
    if not path.is_file():
        raise click.ClickException(f"{path} is not a regular file")
    before = path.read_bytes().decode()
    if recipe.tool == "yamllint" and has_anchors_or_tags(before):
        click.echo(f"Skipped {path} (cannot safely edit YAML anchors or tags)")
        return None
    after = add_native(recipe.name, before, recipe.settings)
    if not _review(recipe, before, after, previous):
        return None
    return _Change(path, before, after)


def _plan(
    config: LintroConfig,
    selected: set[str],
    width: int | None,
    *,
    update: bool,
) -> tuple[list[_Change], dict[str, Any]]:
    """Build every change before touching the filesystem."""
    records: dict[str, Any] = {}
    changes = []
    for tool, name in NATIVE_FILES.items():
        if tool not in selected or not config.is_tool_enabled(tool):
            continue
        reason = _skip_reason(tool, config, selected)
        if reason:
            click.echo(f"Skipped {name} ({reason})")
            continue
        previous = config._generated.get(name, {})
        if not isinstance(previous, dict):
            raise click.ClickException(f"Invalid generated record for {name}")
        recipe = Recipe.from_record(tool, previous, width)
        change = _plan_file(recipe, previous, update=update)
        if change:
            records[name] = recipe.record(change.after)
            if change.before != change.after:
                changes.append(change)
    return changes, records


def _prior_records(text: str) -> dict[str, Any]:
    """Retain known project records independently of the replacement profile."""
    project = safe_load(text)
    records = project.get("generated") if isinstance(project, dict) else None
    if not isinstance(records, dict):
        return {}
    return {name: records[name] for name in NATIVE_FILES.values() if name in records}


def _apply_changes(changes: list[_Change]) -> list[str]:
    """Report completed writes if a later file prevents recording provenance."""
    written: list[str] = []
    try:
        for change in changes:
            change.apply()
            written.append(str(change.path))
    except (OSError, click.ClickException):
        if written:
            click.echo("Already written: " + ", ".join(written), err=True)
        raise
    return written


def initialize_native(
    path: Path,
    template: str,
    names: list[str],
    width: int | None,
    *,
    update: bool,
    force: bool,
) -> list[str]:
    """Generate project-owned files and persist provenance only for accepted changes."""
    if path.absolute() != Path.cwd() / LINTRO_CONFIG_FILENAME or path.is_symlink():
        raise click.UsageError(
            f"Native generation requires a local {LINTRO_CONFIG_FILENAME}",
        )
    try:
        before = path.read_bytes().decode() if path.exists() else None
        if before is not None and not force:
            config = load_config(path)
            content = before
            selected = set(config.execution.enabled_tools or config.tools or names)
        else:
            content = template
            config = build_config_from_dict(safe_load(content))
            if before is not None:
                config._generated = _prior_records(before)
            selected = set(names)
        changes, records = _plan(
            config,
            {name.lower().replace("-", "_") for name in selected},
            width,
            update=update,
        )
        if force:
            records = {**config._generated, **records}
        after = record_generated(content, records)
        if before != after:
            changes.append(_Change(path, before, after))
        return _apply_changes(changes)
    except (*CONFIG_ERRORS, ExplainError) as exc:
        raise click.ClickException(f"Native configuration failed: {exc}") from exc
