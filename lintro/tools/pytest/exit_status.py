"""pytest's exit status in words."""

from __future__ import annotations

#: pytest's documented exit statuses (``pytest.ExitCode``), in its own words.
_MEANINGS: dict[int, str] = {
    1: "tests failed",
    2: "interrupted",
    3: "internal error",
    4: "usage error",
    5: "no tests collected",
    6: "maximum number of warnings exceeded",
}


def describe_exit_status(return_code: int, has_failed_tests: bool) -> str:
    """Say in words why pytest did not succeed.

    pytest also exits 1 when a plugin such as pytest-cov rejects the run, so
    that status is only called a test failure when a test failed.

    Args:
        return_code: Exit status of the pytest process.
        has_failed_tests: Whether any test was reported as failed or errored.

    Returns:
        ``pytest exited <status> (<meaning>)``, or an empty string on success.
    """
    if return_code == 0:
        return ""
    meaning = _MEANINGS.get(return_code, "unknown status")
    if return_code == 1 and not has_failed_tests:
        meaning = "no test was reported as failed"
    return f"pytest exited {return_code} ({meaning})"
