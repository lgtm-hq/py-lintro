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
    "uv_linux_x86_64_sha256": r"[a-f0-9]{64}",
    "bun_linux_x86_64_sha256": r"[a-f0-9]{64}",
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


def check_locks(
    pins: dict[str, str],
    directory: Path,
    *,
    requirements_file: Path | None = None,
) -> None:
    """Check direct pins and reject unhashed packages before release or use.

    Args:
        pins: Validated runtime.
        directory: Commit-message action directory.
        requirements_file: Staged lock when generating a release proposal.

    Raises:
        ValueError: If either lock disagrees with the runtime.
    """
    expected = {
        key: value for key, value in pins.items() if key.startswith("@commitlint/")
    }
    package = json.loads((directory / "package.json").read_text(encoding="utf-8"))
    # Bun emits JSON with trailing commas after array and object members.
    text = (directory / "bun.lock").read_text(encoding="utf-8")
    lock = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
    if (
        package["dependencies"] != expected
        or lock["workspaces"][""]["dependencies"] != expected
    ):
        raise ValueError("commitlint dependencies disagree with runtime")
    packages = lock["packages"]
    for name, version in expected.items():
        if packages[name][0] != f"{name}@{version}":
            raise ValueError(f"bun.lock resolved a different {name}")
    for entry in packages.values():
        if not re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", entry[-1]):
            raise ValueError("missing Bun integrity hash")
    lock_path = requirements_file or directory / "requirements.txt"
    requirements = lock_path.read_text(encoding="utf-8")
    versions = {}
    for line in requirements.replace("\\\n", "").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not re.fullmatch(
            r"[\w.-]+==[\w.+-]+(?:\s+--hash=sha256:[a-f0-9]{64})+",
            line,
        ):
            raise ValueError("expected an exact hashed Python requirement")
        name, version = line.split()[0].split("==")
        versions[name] = version
    if versions.get("lintro") != pins["lintro"]:
        raise ValueError("lintro requirement disagrees with runtime")


def main() -> None:
    """Print a pin or exit with a usage error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("key", choices=[*_PATTERNS, "check-locks"])
    args = parser.parse_args()
    try:
        pins = validate(json.loads(MANIFEST.read_text(encoding="utf-8")))
        if args.key == "check-locks":
            check_locks(pins, MANIFEST.parent / "commit-message")
            return
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        parser.error(f"{MANIFEST}: {error}")
    print(pins[args.key])


if __name__ == "__main__":
    main()
