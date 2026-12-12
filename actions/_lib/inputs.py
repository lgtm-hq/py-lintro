"""Validate workspace inputs before loading any repository code."""

import os
import re
from collections.abc import Mapping
from pathlib import Path

_CREDENTIAL = re.compile(
    r"TOKEN|SECRET|PASSWORD|CREDENTIAL|PRIVATE_KEY|API_?KEY|ACCESS_KEY|"
    r"AUTHORIZATION|SSH_AUTH_SOCK|(^|_)PAT($|_)|^GIT_ASKPASS$|"
    r"^(OPENAI|ANTHROPIC|CURSOR|GEMINI|CLAUDE|CODEX|GITHUB|GH)_.*KEY$",
    re.IGNORECASE,
)


def relative_path(root: Path, value: str) -> Path:
    """Resolve an existing relative path without leaving its root.

    Args:
        root: Trusted directory.
        value: Caller input.

    Returns:
        Resolved path.

    Raises:
        ValueError: For absolute paths or escapes.
    """
    if not value or Path(value).is_absolute():
        raise ValueError("expected a relative path")
    path = (root / value).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("path escapes its root")
    return path


def validate(env: Mapping[str, str]) -> None:
    """Check configuration access and path types.

    Args:
        env: Action environment.

    Raises:
        ValueError: For invalid inputs or visible credentials.
    """
    directory = relative_path(
        Path(env["GITHUB_WORKSPACE"]).resolve(),
        env["CHECK_DIRECTORY"],
    )
    if not directory.is_dir():
        raise ValueError("working-directory must be a directory")
    allow = env["ALLOW_REPO_CONFIG"]
    config = env["CHECK_CONFIG"]
    if allow not in {"true", "false"}:
        raise ValueError("allow-repo-config must be true or false")
    if allow == "false":
        if config:
            raise ValueError("config requires allow-repo-config")
        return
    if any(value and _CREDENTIAL.search(key) for key, value in env.items()):
        raise ValueError("repository config refused with visible credentials")
    if config and not relative_path(directory, config).is_file():
        raise ValueError("config must be a file")


if __name__ == "__main__":
    try:
        validate(os.environ)
    except (OSError, RuntimeError, ValueError):
        raise SystemExit("Invalid action inputs or unsafe repository config") from None
