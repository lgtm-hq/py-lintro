"""Prepare fixtures and verify the check action's pull request job.

The fixtures are written outside the py-lintro checkout, so they stand in for a
consumer repository: no py-lintro configuration applies to them.
"""

import json
import os
import sys
from pathlib import Path
from typing import Any

FIXTURES = {
    "clean/a.py": "x = 1\n",
    "dirty/a.py": 'import os\nx = {  "a":1 }\n',
    "broken/a.py": "x = 1\n",
    "broken/ruff.toml": 'line-length = "wide"\n',
    "comment.md": "<!-- lintro-check:default -->\nself-test\n",
}
VERDICTS = ("pass", "findings", "usage-error", "no-verdict")
CODES = {verdict: str(code) for code, verdict in enumerate(VERDICTS)}


def prepare(root: Path) -> None:
    """Write the fixture trees.

    Args:
        root: New directory.
    """
    for name, content in FIXTURES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def tree(root: Path) -> dict[str, str]:
    """Read every file below a directory.

    Args:
        root: Directory to read.

    Returns:
        Relative names and contents.
    """
    return {
        path.relative_to(root).as_posix(): path.read_bytes().decode("utf-8", "replace")
        for path in root.rglob("*")
        if path.is_file()
    }


def verify(steps: dict[str, dict[str, Any]], mode: str, root: Path) -> None:
    """Compare every step, whose id names its expected verdict.

    Args:
        steps: The ``steps`` context.
        mode: ``check`` or ``format``.
        root: Fixture directory.

    Raises:
        SystemExit: If a step or, in format mode, the tree is not as expected.
    """
    for verdict, code in CODES.items():
        outputs = steps[verdict]["outputs"]
        expected = {
            "outcome": "success" if verdict == "pass" else "failure",
            "verdict": verdict,
            "exit-code": code,
            "comment-status": "forbidden",
        }
        actual = {
            "outcome": steps[verdict]["outcome"],
            **{name: outputs.get(name, "") for name in list(expected)[1:]},
        }
        if actual != expected:
            raise SystemExit(f"Expected {expected}, got {actual}")
        body = Path(outputs["comment-body-path"]).read_text(encoding="utf-8")
        if not body.startswith(f"<!-- lintro-{mode}:default -->\n"):
            raise SystemExit("The comment body has the wrong marker")
    if mode == "format" and tree(root) != FIXTURES:
        raise SystemExit("Format mode changed the tree")


def verify_poster(steps: dict[str, dict[str, Any]]) -> None:
    """Check that GitHub refused a read-only token and that this stayed green.

    Args:
        steps: The ``steps`` context.

    Raises:
        SystemExit: If the posting step ended in any other way.
    """
    actual = (
        steps["forbidden"]["outcome"],
        steps["forbidden"]["outputs"].get("comment-status"),
    )
    if actual != ("success", "forbidden"):
        raise SystemExit(f"Expected a green forbidden, got {actual}")


if __name__ == "__main__":
    target = Path("fixtures")
    if sys.argv[1:] == ["prepare"]:
        prepare(target)
    elif sys.argv[1:] == ["verify"]:
        verify(json.loads(os.environ["STEPS"]), os.environ["MODE"], target)
    elif sys.argv[1:] == ["verify-poster"]:
        verify_poster(json.loads(os.environ["STEPS"]))
    else:
        raise SystemExit("Unknown self-test command")
