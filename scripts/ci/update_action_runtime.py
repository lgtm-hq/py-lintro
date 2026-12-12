"""Generate public action pins from the checked-out release and promoted indexes."""

import hashlib
import json
import os
import shutil
from pathlib import Path

from actions._lib.runtime import MANIFEST, check_locks, validate
from scripts.ci.ai_tools_arg_pin import resolve_arg


def archive_hash(version: str, archive: str, checksums: str) -> str:
    """Verify one archive against its own release's checksum file.

    Args:
        version: Directory staged by generate-action-runtime.sh.
        archive: Exact release artifact basename.
        checksums: Vendor checksum file in the same directory.

    Returns:
        Verified SHA-256 digest.

    Raises:
        ValueError: If the published checksum is absent, ambiguous or incorrect.
    """
    folder = Path(os.environ["ACTION_RUNTIME_ASSETS"]) / version
    lines = (folder / checksums).read_text(encoding="utf-8").splitlines()
    with (folder / archive).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    matches = [line.split() for line in lines if line.split()[1:] == [archive]]
    if matches != [[digest, archive]]:
        raise ValueError(f"checksum mismatch for {archive}")
    return digest


def main() -> None:
    """Write the runtime only after validating the full set of release pins."""
    dockerfile = Path("docker/ai-tools.Dockerfile").read_text(encoding="utf-8")
    tools = Path("docker/tools.Dockerfile").read_text(encoding="utf-8")
    packages = json.loads(Path("package.json").read_text(encoding="utf-8"))[
        "devDependencies"
    ]
    uv = resolve_arg(dockerfile_text=tools, name="UV_VERSION", exact=True)
    bun = resolve_arg(dockerfile_text=tools, name="BUN_VERSION", exact=True)
    archive = "uv-x86_64-unknown-linux-gnu.tar.gz"
    pins = {
        "schema": 1,
        "uv": uv,
        "bun": bun,
        "lintro": os.environ["GITHUB_REF_NAME"].removeprefix("v").split("+")[0],
        "app_digest": os.environ["FULL_DIGEST"],
        "ai_digest": os.environ["AI_DIGEST"],
        "claude": resolve_arg(
            dockerfile_text=dockerfile,
            name="CLAUDE_CODE_VERSION",
        ),
        "codex": resolve_arg(dockerfile_text=dockerfile, name="CODEX_VERSION"),
        "cursor": resolve_arg(
            dockerfile_text=dockerfile,
            name="CURSOR_AGENT_VERSION",
        ),
        "@commitlint/cli": packages["@commitlint/cli"],
        "@commitlint/config-conventional": packages["@commitlint/config-conventional"],
        "uv_linux_x86_64_sha256": archive_hash(uv, archive, archive + ".sha256"),
        "bun_linux_x86_64_sha256": archive_hash(
            bun,
            "bun-linux-x64.zip",
            "SHASUMS256.txt",
        ),
    }
    action = MANIFEST.parent / "commit-message"
    staged = Path(os.environ["ACTION_RUNTIME_ASSETS"]) / "requirements.txt"
    check_locks(validate(pins), action, requirements_file=staged)
    shutil.copyfile(staged, action / "requirements.txt")
    MANIFEST.write_text(
        json.dumps(pins, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
