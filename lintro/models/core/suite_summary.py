"""One format for what a test runner reports (#3997)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SuiteSummary:
    """Test counts as the runner reported them.

    The format is the same for every test runner. A parser only fills it in: it
    never turns one outcome into another, and the counts never decide whether
    the run passed. That is the runner's exit status.

    Attributes:
        passed: Tests that passed.
        failed: Tests that failed.
        error: Tests that broke outside the test itself, such as in setup.
        skipped: Tests that were skipped.
        xfailed: Tests that were expected to fail and did.
        xpassed: Tests that were expected to fail but passed.
        other: Any other outcome, under the runner's own name.
        duration: Duration of the run in seconds.
    """

    passed: int = 0
    failed: int = 0
    error: int = 0
    skipped: int = 0
    xfailed: int = 0
    xpassed: int = 0
    other: dict[str, int] = field(default_factory=dict)
    duration: float = 0.0
