"""Contract for Lintro's safe YAML loader."""

import ast
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that
from packaging.version import Version
from yaml.constructor import ConstructorError

from lintro.rules import available_rule_packs, resolve_rule_pack
from lintro.utils.yaml_loader import safe_load

_SEQUENCE = """
first: &a {enabled: true, x: 1}
second: &b {enabled: false, x: 2}
result: {<<: [*a, *b]}
"""


def test_merge_sequence_first_mapping_wins() -> None:
    """Precedence must not depend on key length or string interning."""
    assert_that(safe_load(_SEQUENCE)["result"]).is_equal_to({"enabled": True, "x": 1})


@pytest.mark.xfail(
    Version(yaml.__version__) >= Version("6.0.4"),
    strict=True,
    reason="yaml/pyyaml#953: once fixed, delete the flatten_mapping override",
)
def test_stock_pyyaml_merge_precedence() -> None:
    """Flag a fixed upstream release while allowing pre-regression versions."""
    assert_that(yaml.safe_load(_SEQUENCE)["result"]).is_equal_to(
        {"enabled": True, "x": 1},
    )


def test_nested_merges_and_aliases() -> None:
    """Repeated pairs retain their highest precedence and local keys win."""
    data = safe_load("""
base: &base {enabled: true, limit: 1}
alias: *base
child: &child {<<: *base, limit: 2}
result: {<<: [*base, *child, *base], enabled: false}
""")
    assert_that(data["alias"]).is_same_as(data["base"])
    assert_that(data["child"]).is_equal_to({"enabled": True, "limit": 2})
    assert_that(data["result"]).is_equal_to({"enabled": False, "limit": 1})


@pytest.mark.parametrize("operand", ["42", "[{}, null]", "[[]]"])
def test_invalid_merge(operand: str) -> None:
    """Reject invalid merge sources.

    Args:
        operand: Invalid YAML merge value.
    """
    with pytest.raises(ConstructorError, match="expected a mapping"):
        safe_load(f"<<: {operand}")


def test_duplicate_keys_and_yaml_11_scalars() -> None:
    """Duplicate keys remain last-wins and implicit YAML 1.1 types are retained."""
    data = safe_load("key: ignored\nkey: [yes, off, 012, 12, 1.5, null, ~]")
    assert_that(data).is_equal_to({"key": [True, False, 10, 12, 1.5, None, None]})


@pytest.mark.timeout(5)
def test_repeated_merges_are_bounded() -> None:
    """Each level would double the pair count without alias deduplication."""
    lines = ["base: &a0 {limit: 1}"]
    for i in range(30):
        lines.append(f"level{i}: &a{i+1} {{<<: [*a{i}, *a{i}]}}")
    assert_that(safe_load("\n".join(lines))["level29"]).is_equal_to({"limit": 1})


def test_packaged_rules_have_no_merge_keys() -> None:
    """Packaged rules must be independent of PyYAML's merge precedence."""
    packs = available_rule_packs()
    assert_that(packs).is_not_empty()
    for name in packs:
        text = resolve_rule_pack(name).read_text(encoding="utf-8")
        assert_that(text).described_as(name).does_not_match(r"(?s).*<<\s*:")


def test_no_direct_yaml_loads() -> None:
    """Keep all config reads on the shared loader."""
    root = Path(__file__).resolve().parents[3] / "lintro"
    direct_calls: list[tuple[str, str]] = []
    for path in root.rglob("*.py"):
        if path == root / "utils/yaml_loader.py":
            continue
        source = path.read_text(encoding="utf-8")
        if "yaml" not in source:
            continue
        nodes = list(ast.walk(ast.parse(source)))
        modules = {
            alias.asname or alias.name
            for node in nodes
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name == "yaml"
        }
        forbidden = {
            f"{name}.{func}" for name in modules for func in ("load", "safe_load")
        }
        forbidden.update(
            alias.asname or alias.name
            for node in nodes
            if isinstance(node, ast.ImportFrom) and node.module == "yaml"
            for alias in node.names
            if alias.name in {"load", "safe_load"}
        )
        direct_calls.extend(
            (path.relative_to(root).as_posix(), ast.unparse(node.func))
            for node in nodes
            if isinstance(node, ast.Call) and ast.unparse(node.func) in forbidden
        )
    # Only packaged data may use stock safe_load. The layer contract
    # forbids importing lintro.utils from lintro.rules.
    assert_that(direct_calls).is_equal_to([("rules/__init__.py", "yaml.safe_load")])
