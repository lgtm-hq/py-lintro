"""Read the pull request from the event file the runner wrote."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def pull_request(env: Mapping[str, str]) -> dict[str, Any]:
    """Return the pull request that triggered this workflow.

    Args:
        env: Step environment.

    Returns:
        Its event data, never job data, or an empty dict without one.
    """
    try:
        event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        pull = event["pull_request"]
    except (KeyError, OSError, TypeError, ValueError):
        return {}
    return pull if isinstance(pull, dict) else {}
