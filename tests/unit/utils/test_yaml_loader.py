"""Contract for Lintro's safe YAML loader."""

import ast
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that
from packaging.version import Version
from yaml.constructor import ConstructorError

from lintro.rules import available_rule_packs
from lintro.utils.yaml_loader import safe_load

_RULES_ROOT = Path(__file__).resolve().parents[3] / "lintro" / "rules"
_RAW_READERS = frozenset(
    {
        "load",
        "load_all",
        "safe_load",
        "safe_load_all",
        "full_load",
        "full_load_all",
        "unsafe_load",
        "unsafe_load_all",
        "Loader",
        "BaseLoader",
        "SafeLoader",
        "FullLoader",
        "UnsafeLoader",
        "CLoader",
        "CBaseLoader",
        "CSafeLoader",
        "CFullLoader",
        "CUnsafeLoader",
    },
)

_SEQUENCE = """
first: &a {enabled: true, x: 1}
second: &b {enabled: false, x: 2}
result: {<<: [*a, *b]}
"""


def test_merge_sequence_first_mapping_wins() -> None:
    """Precedence must not depend on key length or string interning."""
    assert_that(safe_load(_SEQUENCE)["result"]).is_equal_to({"enabled": True, "x": 1})


@pytest.mark.xfail(
    Version(yaml.__version__) == Version("6.0.4"),
    strict=True,
    reason="yaml/pyyaml#953: 6.0.4 reverses the precedence; 6.0.5 fixes it",
)
def test_stock_pyyaml_merge_precedence() -> None:
    """Stock PyYAML merges independent mappings correctly outside 6.0.4."""
    assert_that(yaml.safe_load(_SEQUENCE)["result"]).is_equal_to(
        {"enabled": True, "x": 1},
    )


_SHARED_ALIAS = """
base: &base {limit: 1}
child: &child {<<: *base, limit: 2}
result: {<<: [*base, *child]}
"""


def test_merge_sequence_with_shared_alias_first_mapping_wins() -> None:
    """The first mapping wins even when a later one merges it too."""
    assert_that(safe_load(_SHARED_ALIAS)["result"]).is_equal_to({"limit": 1})


@pytest.mark.xfail(
    Version(yaml.__version__) >= Version("6.0.4"),
    strict=True,
    reason=(
        "PyYAML 6.0.5 drops the first mapping's pairs when a later one merges the "
        "same alias; once fixed, delete the flatten_mapping override"
    ),
)
def test_stock_pyyaml_shared_alias_merge_precedence() -> None:
    """Flag the PyYAML release that makes the flatten_mapping override redundant."""
    assert_that(yaml.safe_load(_SHARED_ALIAS)["result"]).is_equal_to({"limit": 1})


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


def test_first_invalid_merge_operand_is_reported() -> None:
    """With several invalid operands the error names the first, as stock does."""
    with pytest.raises(ConstructorError) as raised:
        safe_load("<<: [1, [2]]")

    assert_that(str(raised.value)).contains("but found scalar")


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
    assert_that(available_rule_packs()).is_not_empty()
    shipped = sorted(
        path for pattern in ("*.yaml", "*.yml") for path in _RULES_ROOT.rglob(pattern)
    )
    assert_that(shipped).is_not_empty()
    for path in shipped:
        text = path.read_text(encoding="utf-8")
        assert_that(text).described_as(path.name).does_not_match(r"(?s).*<<\s*:")


def _raw_yaml_reads(source: str) -> list[str]:
    """List references to PyYAML's own document readers in one module.

    Args:
        source: Python source text.

    Returns:
        list[str]: Each raw reader reference, as written in the source.
    """
    nodes = list(ast.walk(ast.parse(source)))
    found: list[str] = []
    modules: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            modules.update(
                alias.asname or "yaml"
                for alias in node.names
                if alias.name.split(".")[0] == "yaml"
            )
        elif isinstance(node, ast.ImportFrom) and node.module == "yaml":
            found.extend(
                f"from yaml import {alias.name}"
                for alias in node.names
                if alias.name == "*" or alias.name in _RAW_READERS
            )
    found.extend(
        ast.unparse(node)
        for node in nodes
        if isinstance(node, ast.Attribute)
        and node.attr in _RAW_READERS
        and ast.unparse(node.value) in modules
    )
    return found


@pytest.mark.parametrize(
    "source",
    [
        "import yaml\nyaml.safe_load('a')",
        "import yaml\nyaml.load('a', Loader=yaml.Loader)",
        "import yaml\nyaml.full_load('a')",
        "import yaml\nlist(yaml.safe_load_all('a'))",
        "import yaml\nyaml.SafeLoader('a').get_single_data()",
        "import yaml\nread = yaml.safe_load",
        "import yaml as y\ny.safe_load('a')",
        "import yaml.constructor\nyaml.safe_load('a')",
        "from yaml import safe_load\nsafe_load('a')",
        "from yaml import safe_load as sl\nsl('a')",
        "from yaml import CSafeLoader",
        "from yaml import *\nsafe_load('a')",
        "def f():\n    import yaml\n    return yaml.unsafe_load('a')",
    ],
)
def test_raw_yaml_read_is_detected(source: str) -> None:
    """Every way of reaching a stock PyYAML reader is reported.

    Args:
        source: A module body that reads YAML without the shared loader.
    """
    assert_that(_raw_yaml_reads(source)).is_not_empty()


def test_yaml_writes_and_errors_are_not_reported() -> None:
    """Dumping and catching PyYAML errors stay allowed."""
    source = (
        "import yaml\ntry:\n    yaml.safe_dump({})\nexcept yaml.YAMLError:\n    pass"
    )

    assert_that(_raw_yaml_reads(source)).is_empty()


def test_no_direct_yaml_loads() -> None:
    """Keep all config reads on the shared loader."""
    root = Path(__file__).resolve().parents[3] / "lintro"
    direct: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        if path == root / "utils/yaml_loader.py":
            continue
        source = path.read_text(encoding="utf-8")
        if "yaml" not in source:
            continue
        direct.extend(
            (path.relative_to(root).as_posix(), reference)
            for reference in _raw_yaml_reads(source)
        )
    # Only packaged data may use stock safe_load. The layer contract
    # forbids importing lintro.utils from lintro.rules.
    assert_that(direct).is_equal_to([("rules/__init__.py", "yaml.safe_load")])
