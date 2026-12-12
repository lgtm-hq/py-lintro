"""Read one immutable action runtime pin with python3 -I."""

import argparse
import json
import re
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[1] / "runtime.json"
_VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"
_DIGEST = r"sha256:[0-9a-f]{64}"
_PATTERNS = {
    "uv": _VERSION,
    "bun": _VERSION,
    "lintro": _VERSION,
    "app_digest": _DIGEST,
    "ai_digest": _DIGEST,
    "claude": _VERSION,
    "codex": _VERSION,
    "cursor": r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[0-9a-f]{7}",
    "@commitlint/cli": _VERSION,
    "@commitlint/config-conventional": _VERSION,
}


def validate(pins: object) -> dict[str, str]:
    """Check every pin before returning any of them.

    Args:
        pins: Decoded runtime manifest.

    Returns:
        Exact runtime pins.

    Raises:
        ValueError: If the manifest shape or a pin is invalid.
    """
    if not isinstance(pins, dict):
        raise ValueError("expected a JSON object")
    if type(pins.get("schema")) is not int or pins["schema"] != 1:
        raise ValueError("unsupported runtime schema")
    for key, pattern in _PATTERNS.items():
        value = pins.get(key)
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError(f"missing or invalid pin for {key}")
    if extra := pins.keys() - _PATTERNS.keys() - {"schema"}:
        raise ValueError(f"unknown runtime entries: {sorted(extra)}")
    return {key: pins[key] for key in _PATTERNS}


def main() -> None:
    """Print a pin or exit with a usage error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("key", choices=_PATTERNS)
    args = parser.parse_args()
    try:
        pins = validate(json.loads(MANIFEST.read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        parser.error(f"{MANIFEST}: {error}")
    print(pins[args.key])


if __name__ == "__main__":
    main()
