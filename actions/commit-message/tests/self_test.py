"""Prepare and verify the PR-only commit message jobs."""

import os
import sys
from pathlib import Path


def check_step() -> None:
    """Check the raw outcome even when the caller uses continue-on-error.

    Raises:
        SystemExit: If the outcome or outputs disagree.
    """
    actual = f"{os.environ['VERDICT']}/{os.environ['CODE']}"
    expected = os.environ["EXPECTED"]
    outcome = os.environ["OUTCOME"]
    required = "success" if expected == "pass/0" else "failure"
    if actual != expected or outcome != required:
        raise SystemExit(f"Expected {expected} ({required}), got {actual} ({outcome})")


def check_jobs() -> None:
    """Accept only successful checks or a deliberate skip of both jobs.

    Raises:
        SystemExit: If any required job failed to complete.
    """
    decision = os.environ["RUN_CHECKS"]
    if os.environ["CHANGES"] != "success" or decision not in {"true", "false"}:
        raise SystemExit("Path classification failed")
    required = "skipped" if decision == "false" else "success"
    if os.environ["MATRIX"] != required or os.environ["TITLE"] != required:
        raise SystemExit(f"Expected both action jobs to report {required}")


if __name__ == "__main__":
    if sys.argv[1] == "result":
        check_jobs()
    elif sys.argv[1] == "prepare":
        Path("empty").mkdir()
    elif sys.argv[1] == "step":
        check_step()
    else:
        raise SystemExit("Unknown self-test command")
