"""Insert missing native keys without reserializing the user's document."""

from __future__ import annotations

import json
import re
import tomllib
from typing import Any

import tomlkit
import yaml
from yaml.nodes import MappingNode, ScalarNode

from lintro.utils.jsonc import load_jsonc
from lintro.utils.yaml_loader import safe_compose, safe_load

# Keep offsets into the original JSONC, even for comments containing braces.
_JSONC_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|//[^\r\n]*|/\*.*?\*/', re.DOTALL)


def _mapping(value: object) -> dict[str, Any]:
    """Require a mapping before attempting a structural edit."""
    if not isinstance(value, dict):
        raise ValueError("expected a configuration mapping")
    return value


def read_native(name: str, text: str) -> dict[str, Any]:
    """Parse only the section the recipe addresses."""
    if name == "pyproject.toml":
        tool = _mapping(tomllib.loads(text).get("tool", {}))
        return _mapping(tool.get("ruff", {}))
    if name.endswith(".jsonc"):
        return _mapping(load_jsonc(text))
    if name.endswith(".json"):
        return _mapping(json.loads(text))
    return _mapping(safe_load(text))


def managed_text(name: str, text: str) -> str:
    """Isolate Ruff's table so unrelated pyproject changes never cause drift."""
    if name != "pyproject.toml":
        return text
    table = _mapping(tomlkit.parse(text).get("tool", {})).get("ruff", {})
    return tomlkit.dumps(_mapping(table)).rstrip("\r\n")


def _toml(text: str, recipe: dict[str, Any]) -> str:
    """Keep TOML trivia, including comments and neighboring tables."""
    current = read_native("pyproject.toml", text)
    if "line_length" in current:
        return text
    doc = tomlkit.parse(text)
    for key, value in recipe.items():
        if key not in current:
            doc.setdefault("tool", {}).setdefault("ruff", {})[key] = value
    result = doc.as_string()
    if "\r\n" in text:
        result = re.sub(r"(?<!\r)\n", "\r\n", result)
    if read_native("pyproject.toml", result) != {**recipe, **current}:
        raise ValueError("could not safely extend tool.ruff")
    return result


def _insert(node: MappingNode, values: dict[str, Any], newline: str) -> tuple[int, str]:
    """Insert before the first key, leaving existing delimiters and trivia intact."""
    start = node.start_mark
    if node.flow_style:
        body = json.dumps(values, ensure_ascii=False)[1:-1]
        if node.value and node.value[0][0].start_mark.line > start.line:
            pad = " " * node.value[0][0].start_mark.column
            body = newline + pad + body
        return start.index + 1, body + ("," if node.value else "")
    pad = " " * start.column
    lines = yaml.safe_dump(values, sort_keys=False, width=1000).splitlines()
    return start.index, "".join(line + newline + pad for line in lines)


def _edits(
    node: MappingNode,
    wanted: dict[str, Any],
    newline: str,
    *,
    metadata: bool,
) -> list[tuple[int, int, str]]:
    """Locate additions and, only inside generated metadata, scalar refreshes."""
    fields = {
        key.value: value for key, value in node.value if isinstance(key, ScalarNode)
    }
    if len(fields) != len(node.value):
        raise ValueError("duplicate or complex mapping key")
    missing = {key: value for key, value in wanted.items() if key not in fields}
    edits = []
    if missing:
        start, addition = _insert(node, missing, newline)
        edits.append((start, start, addition))
    for key, value in wanted.items():
        child = fields.get(key)
        if isinstance(child, MappingNode) and isinstance(value, dict):
            edits.extend(_edits(child, value, newline, metadata=metadata))
        elif metadata and child is not None:
            if not isinstance(child, ScalarNode) or isinstance(value, dict):
                raise ValueError("invalid generated metadata")
            if child.value != str(value):
                edits.append(
                    (child.start_mark.index, child.end_mark.index, json.dumps(value)),
                )
    return edits


def _splice(text: str, wanted: dict[str, Any], *, jsonc: bool, metadata: bool) -> str:
    """Use parser source marks for YAML block or flow mappings and JSON objects."""
    source = text
    if jsonc:
        source = _JSONC_TOKEN.sub(
            lambda m: m[0] if m[0].startswith('"') else " " * len(m[0]),
            text,
        ).replace("\t", " ")
    node = safe_compose(source)
    if not isinstance(node, MappingNode):
        raise ValueError("expected a configuration mapping")
    newline = "\r\n" if "\r\n" in text else "\n"
    edits = _edits(node, wanted, newline, metadata=metadata)
    for start, end, insertion in sorted(edits, reverse=True):
        text = text[:start] + insertion + text[end:]
    return text


def _add_missing(existing: dict[str, Any], recipe: dict[str, Any]) -> dict[str, Any]:
    """Compute the expected result independently of offsets and YAML aliases."""
    result = existing.copy()
    for key, value in recipe.items():
        if key not in result:
            result[key] = value
        elif isinstance(value, dict) and isinstance(result[key], dict):
            result[key] = _add_missing(result[key], value)
    return result


def add_native(name: str, text: str, recipe: dict[str, Any]) -> str:
    """Render a fresh recipe or make verified, additive edits to a native file."""
    if name == "pyproject.toml":
        return _toml(text, recipe)
    if not text.strip():
        if name.endswith((".json", ".jsonc")):
            return json.dumps(recipe, indent=2) + "\n"
        return str(yaml.safe_dump(recipe, sort_keys=False, explicit_start=True))
    current = read_native(name, text)
    updated = _splice(
        text,
        recipe,
        jsonc=name.endswith((".json", ".jsonc")),
        metadata=False,
    )
    if read_native(name, updated) != _add_missing(current, recipe):
        raise ValueError("cannot add keys without changing other settings")
    return updated


def record_generated(text: str, records: dict[str, Any]) -> str:
    """Change only the relevant project provenance, retaining user comments."""
    if not records:
        return text
    project = _mapping(safe_load(text))
    expected = {**_mapping(project.get("generated", {})), **records}
    if (
        "generated" not in project
        and not text.rstrip().endswith("...")
        and not text.lstrip().startswith("{")
    ):
        newline = "\r\n" if "\r\n" in text else "\n"
        block = yaml.safe_dump({"generated": records}, sort_keys=False, width=1000)
        updated = text + newline + block.replace("\n", newline)
    else:
        updated = _splice(text, {"generated": records}, jsonc=False, metadata=True)
    if safe_load(updated) != {**project, "generated": expected}:
        raise ValueError("cannot record provenance without changing other settings")
    return updated
