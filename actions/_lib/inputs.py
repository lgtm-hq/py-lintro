"""Validate workspace inputs before loading any repository code."""

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

_CREDENTIAL = re.compile(
    r"TOKEN(?:_|$)|SECRET(?:_|$)|PASSWORD|CREDENTIAL|PRIVATE_KEY|API_?KEY|ACCESS_KEY|"
    r"AUTHORIZATION|SSH_AUTH_SOCK|(^|_)PAT($|_)|^GIT_ASKPASS$|"
    r"^(OPENAI|ANTHROPIC|CURSOR|GEMINI|CLAUDE|CODEX|GITHUB|GH)_.*KEY$",
    re.IGNORECASE,
)


def is_credential(name: str) -> bool:
    """Tell whether an environment variable name looks like a credential.

    Args:
        name: Variable name.

    Returns:
        Whether it must not reach repository code.
    """
    return _CREDENTIAL.search(name) is not None


def relative_path(root: Path, value: str) -> Path:
    """Resolve an existing relative path without leaving its root.

    Args:
        root: Trusted directory.
        value: Caller input.

    Returns:
        Resolved path.

    Raises:
        ValueError: For absolute paths, escapes or line breaks.
    """
    if not value or Path(value).is_absolute():
        raise ValueError("expected a relative path")
    path = (root / value).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("path escapes its root")
    # Shell command substitution drops trailing newlines, naming another path,
    # including when dirname yields a parent whose name ends in one.
    if any(char in text for text in (value, str(path)) for char in "\r\n"):
        raise ValueError("path contains a newline")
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
    if any(value and is_credential(key) for key, value in env.items()):
        raise ValueError("repository config refused with visible credentials")
    if config and not relative_path(directory, config).is_file():
        raise ValueError("config must be a file")


def git_credentials(data: bytes) -> bool:
    """Inspect NUL-separated Git config without printing secrets.

    Args:
        data: Output of git config --show-scope --null --list.

    Returns:
        Whether settings expose credentials or a custom SSH or askpass command.
    """
    fields = data.split(b"\0")
    if fields.pop() or len(fields) % 2:
        return True
    pairs = iter(fields)
    for scope, entry in zip(pairs, pairs, strict=True):
        key, _, value = entry.partition(b"\n")
        key = key.lower()
        if key.endswith(b".extraheader") or key in {
            b"core.askpass",
            b"core.sshcommand",
        }:
            return True
        # url.<base>.insteadOf and pushInsteadOf carry the credential in the key.
        if key.startswith(b"url.") and re.search(rb"://[^/]*@", key):
            return True
        if key.startswith(b"credential."):
            if (
                scope in {b"global", b"system"}
                and key == b"credential.helper"
                and re.fullmatch(rb"[\w./-]*", value)
            ):
                continue
            return True
        if (
            key.startswith(b"remote.")
            and key.endswith((b".url", b".pushurl"))
            and re.search(rb"://[^/]*@", value)
        ):
            return True
    return False


if __name__ == "__main__":
    if sys.argv[1:] == ["--git"]:
        raise SystemExit(int(git_credentials(sys.stdin.buffer.read())))
    try:
        validate(os.environ)
    except (OSError, RuntimeError, ValueError):
        raise SystemExit(2) from None
