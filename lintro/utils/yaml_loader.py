"""Safe YAML loading with consistent merge precedence across PyYAML versions."""

from typing import IO, Any

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, Node, SequenceNode
from yaml.tokens import AnchorToken, TagToken


class _SafeLoader(yaml.SafeLoader):
    """Keep PyYAML's safe constructors and correct merge order (yaml/pyyaml#953)."""

    def flatten_mapping(self, node: MappingNode) -> None:
        """Place merged pairs before local keys, with earlier sources winning.

        Args:
            node: Mapping to flatten in place.

        Raises:
            ConstructorError: A merge operand is not a mapping or sequence of mappings.
        """
        # Adapted from yaml/pyyaml#954. PyYAML 6.0.5 fixes plain sequences, but
        # still lets a later source win when it merges an earlier one through an
        # alias (see test_yaml_loader.py). Keep only the last occurrence of each
        # node pair so repeated aliases cannot expand exponentially. The same
        # key node may appear with different values.
        merged: dict[tuple[Node, Node], None] = {}
        index = 0
        while index < len(node.value):
            key, value = node.value[index]
            if key.tag != "tag:yaml.org,2002:merge":
                if key.tag == "tag:yaml.org,2002:value":
                    key.tag = "tag:yaml.org,2002:str"
                index += 1
                continue

            del node.value[index]
            sequence = isinstance(value, SequenceNode)
            sources = list(value.value) if sequence else [value]
            # Validate and flatten in document order, as stock PyYAML does, so
            # the first invalid operand is the one reported.
            for source in sources:
                if not isinstance(source, MappingNode):
                    expected = (
                        "a mapping" if sequence else "a mapping or list of mappings"
                    )
                    raise ConstructorError(
                        "while constructing a mapping",
                        node.start_mark,
                        f"expected {expected} for merging, but found {source.id}",
                        source.start_mark,
                    )
                self.flatten_mapping(source)
            # Later sources go in first so earlier ones replace them. The
            # resulting key order is not the one PyYAML 6.0.3 produced.
            for source in reversed(sources):
                for pair in source.value:
                    merged.pop(pair, None)
                    merged[pair] = None

        if merged:
            node.value = [*merged, *node.value]


def has_anchors_or_tags(text: str) -> bool:
    """Detect YAML properties that can move insertion points or share edits."""
    return any(
        isinstance(token, (AnchorToken, TagToken))
        for token in yaml.scan(text, Loader=_SafeLoader)
    )


def safe_compose(text: str) -> Node | None:
    """Return the document's syntax tree with source marks for surgical edits."""
    return yaml.compose(text, Loader=_SafeLoader)


def safe_load(stream: str | bytes | IO[str] | IO[bytes]) -> Any:
    """Load a single YAML document with safe constructors.

    Args:
        stream: YAML text, bytes, or an open stream.

    Returns:
        Any: The constructed document, or None for an empty stream.
    """
    loader = _SafeLoader(stream)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()
