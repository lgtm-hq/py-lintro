"""Recipes and project-local provenance shared by init and doctor (#3678)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from difflib import unified_diff
from pathlib import Path
from typing import Any

import yaml
from tomlkit.exceptions import TOMLKitError

from lintro import __version__
from lintro.config.lintro_config import LintroConfig
from lintro.config.native_edits import add_native, managed_text, read_native
from lintro.config.tool_config_generator import TOOL_BUILTIN_DEFAULTS

# This allowlist is also the only source of paths doctor may read. Never
# follow a filename or a selector supplied by a provenance record.
NATIVE_FILES = {
    "prettier": ".prettierrc.json",
    "markdownlint": ".markdownlint-cli2.jsonc",
    "yamllint": ".yamllint",
    "html_validate": ".htmlvalidate.json",
    "ruff": "pyproject.toml",
}
DEFAULT_WIDTH = 88
CONFIG_ERRORS = (OSError, ValueError, TOMLKitError, yaml.YAMLError)


def _digest(text: str) -> str:
    """Hash the exact UTF-8 content, including its line endings."""
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _settings(tool: str, width: int) -> dict[str, Any]:
    """Express rules in their native spellings."""
    if tool == "prettier":
        return {**TOOL_BUILTIN_DEFAULTS[tool], "printWidth": width}
    if tool == "markdownlint":
        return {
            "config": {
                "MD013": {"line_length": width, "code_blocks": False, "tables": False},
            },
        }
    if tool == "yamllint":
        return {
            "extends": "default",
            "rules": {
                "comments": {"min-spaces-from-content": 1},
                "line-length": {"max": width},
            },
        }
    if tool == "html_validate":
        return {"extends": ["html-validate:recommended", "html-validate:prettier"]}
    if tool == "ruff":
        return {"line-length": width}
    raise ValueError(f"No native recipe for {tool}")


@dataclass(frozen=True)
class Recipe:
    """Reproducible recipe with explicit generation inputs."""

    tool: str
    width: int

    @property
    def name(self) -> str:
        """Return the project-relative filename."""
        return NATIVE_FILES[self.tool]

    @property
    def settings(self) -> dict[str, Any]:
        """Return the native settings for these inputs."""
        return _settings(self.tool, self.width)

    @classmethod
    def from_record(
        cls,
        tool: str,
        record: dict[str, Any],
        width: int | None = None,
    ) -> Recipe:
        """Replay the original generation inputs unless explicitly reseeded."""
        inputs = record.get("inputs", {})
        if not isinstance(inputs, dict):
            raise ValueError("invalid generation inputs")
        seed = width if width is not None else inputs.get("line_length", DEFAULT_WIDTH)
        if type(seed) is not int or not 1 <= seed <= 500:
            raise ValueError("invalid generation width")
        return cls(tool, seed)

    def changes(self, text: str) -> str:
        """Show only settings within the recipe's scope."""
        current = _projection(read_native(self.name, text), self.settings)
        return (
            native_diff(
                self.name,
                add_native(self.name, "", current),
                add_native(self.name, "", self.settings),
            )
            or "No differences in recipe keys."
        )

    def record(self, text: str) -> dict[str, Any]:
        """Record independent recipe, inputs and managed content fingerprints."""
        inputs = {} if self.tool == "html_validate" else {"line_length": self.width}
        return {
            "version": __version__,
            "inputs": inputs,
            "inputs_hash": _digest(json.dumps(inputs, sort_keys=True)),
            "recipe": _digest(add_native(self.name, "", self.settings)),
            "content": _digest(managed_text(self.name, text)),
        }


def native_diff(name: str, current: str, proposed: str) -> str:
    """Render a reviewable diff even if the last line lacks a newline."""
    return "\n".join(
        unified_diff(
            current.splitlines(),
            proposed.splitlines(),
            fromfile=name,
            tofile=f"{name} (recipe)",
            lineterm="",
        ),
    )


def _projection(current: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """Limit diagnostic diffs to recipe keys, excluding unrelated project data."""
    result = {}
    for key, value in settings.items():
        if key in current:
            actual = current[key]
            if isinstance(actual, dict) and isinstance(value, dict):
                actual = _projection(actual, value)
            result[key] = actual
    return result


def _notice(path: Path, tool: str, record: dict[str, Any]) -> dict[str, str] | None:
    """Compare today's recipe at the original seed independently of user edits."""
    recipe = Recipe.from_record(tool, record)
    if path.is_symlink() or not path.is_file():
        return {"status": "unavailable", "message": "Missing or unsafe generated file"}
    text = path.read_bytes().decode()
    expected = recipe.record(text)
    if all(record.get(key) == expected[key] for key in ("recipe", "inputs_hash")):
        return None
    if record.get("content") == expected["content"]:
        return {"status": "update_available", "message": "Recipe update available"}
    return {
        "status": "conflict",
        "message": "Warning: recipe changed and file is user-edited",
        "diff": recipe.changes(text),
    }


def native_notices(config: LintroConfig, tools: list[str]) -> list[dict[str, str]]:
    """Report actionable differences without changing the project's lint verdict."""
    if not config.config_path or not config._generated:
        return []
    root = Path(config.config_path).parent
    notices = []
    for tool, name in NATIVE_FILES.items():
        if tools and tool not in tools:
            continue
        record = config._generated.get(name)
        if not isinstance(record, dict):
            continue
        try:
            notice = _notice(root / name, tool, record)
        except CONFIG_ERRORS:
            notice = {
                "status": "unavailable",
                "message": "Cannot compare generated file",
            }
        if notice:
            notices.append(
                {"path": name, **notice, "hint": "lintro init --update-native-configs"},
            )
    return notices


def format_notices(notices: list[dict[str, str]]) -> str:
    """Render doctor advisories for both text output modes."""
    return "\n".join(
        f"{item['path']}: {item['message']}. Run {item['hint']}.\n"
        f"{item.get('diff', '')}"
        for item in notices
    ).rstrip()
