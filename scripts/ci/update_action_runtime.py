"""Generate public action pins from the checked-out release and promoted indexes."""

import json
import os
from pathlib import Path

from actions._lib.runtime import MANIFEST, validate
from scripts.ci.ai_tools_arg_pin import resolve_arg


def main() -> None:
    """Write the runtime only after validating the full set of release pins."""
    dockerfile = Path("docker/ai-tools.Dockerfile").read_text(encoding="utf-8")
    tools = Path("docker/tools.Dockerfile").read_text(encoding="utf-8")
    packages = json.loads(Path("package.json").read_text(encoding="utf-8"))[
        "devDependencies"
    ]
    pins = {
        "schema": 1,
        "uv": resolve_arg(dockerfile_text=tools, name="UV_VERSION"),
        "bun": resolve_arg(dockerfile_text=tools, name="BUN_VERSION"),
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
    }
    validate(pins)
    MANIFEST.write_text(
        json.dumps(pins, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
