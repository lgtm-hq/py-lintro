"""Serialize and deserialize install lock files for reproducible tool installs."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lintro.parsers.base_parser import extract_optional_str


@dataclass
class InstallLockEntry:
    """Resolved tool entry for a lock file."""

    name: str
    version: str
    install_hint: str = ""
    status: str = "to_install"


@dataclass
class InstallLock:
    """Lock file describing a resolved install plan."""

    schema_version: int = 1
    created_at: str = field(
        default_factory=lambda: datetime.now(tz=UTC).isoformat(),
    )
    profile: str | None = None
    detected_languages: list[str] = field(default_factory=list)
    tools: list[InstallLockEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert to a JSON-serializable dict."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InstallLock:
        """Parse lock data from a dict."""
        raw_tools = data.get("tools", [])
        tools: list[InstallLockEntry] = []
        if isinstance(raw_tools, list):
            for entry in raw_tools:
                if not isinstance(entry, dict):
                    continue
                name = entry.get("name")
                if isinstance(name, str) and name:
                    tools.append(
                        InstallLockEntry(
                            name=name,
                            version=extract_optional_str(entry, "version"),
                            install_hint=extract_optional_str(entry, "install_hint"),
                            status=extract_optional_str(entry, "status", "to_install"),
                        ),
                    )
        langs = data.get("detected_languages", [])
        return cls(
            schema_version=int(data.get("schema_version", 1)),
            created_at=extract_optional_str(data, "created_at"),
            profile=data.get("profile"),
            detected_languages=(
                [str(x) for x in langs] if isinstance(langs, list) else []
            ),
            tools=tools,
        )


def write_install_lock(path: Path, lock: InstallLock) -> None:
    """Write lock file as JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix in {".yaml", ".yml"}:
        try:
            import yaml
        except ImportError:
            raise ImportError(
                f"PyYAML is required to write {path}. "
                f"Install it with 'pip install pyyaml' or use a .json path instead.",
            ) from None
        path.write_text(yaml.safe_dump(lock.to_dict()), encoding="utf-8")
    else:
        out = path if path.suffix == ".json" else path.with_suffix(".json")
        out.write_text(json.dumps(lock.to_dict(), indent=2) + "\n", encoding="utf-8")


def read_install_lock(path: Path) -> InstallLock:
    """Read lock file from JSON or YAML."""
    text = path.read_text(encoding="utf-8")
    if path.suffix in {".yaml", ".yml"}:
        try:
            from lintro.utils.yaml_loader import safe_load
        except ImportError as exc:
            raise ValueError(
                "PyYAML required to read YAML lock files; use .json instead",
            ) from exc
        data = safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Install lock root must be an object")
    return InstallLock.from_dict(data)
