"""Classification of every pytest plugin option (#3676).

Most pytest options say how lintro runs the suite (which reports, how many
workers, when a run fails) and are read from ``tools.pytest``. Three groups
are kept out of ``.lintro-config.yaml`` because a checked-in value would do
the wrong thing. This module holds plain data only; ``definition.py``
turns it into ``OptionSpec`` values, so no new import edge into
``lintro.plugins`` is needed:

* the one-shot inspection modes, which replace the test run with a listing
  and would make every ``lintro test`` exit 0 without running a test;
* options lintro accepts but never passes to pytest;
* ``timeout``, which bounds the whole run and, without ``test_timeout``, also
  sets pytest-timeout's per-test deadline.
"""

from __future__ import annotations

#: Options read from ``tools.pytest``.
PYTEST_RUN_OPTIONS: tuple[str, ...] = (
    "verbose",
    "maxfail",
    "tb",
    "no_header",
    "disable_warnings",
    "json_report",
    "junitxml",
    "auto_junitxml",
    "html_report",
    "slow_test_threshold",
    "total_time_warning",
    "workers",
    "parallel_preset",
    "coverage_threshold",
    "coverage_html",
    "coverage_xml",
    "coverage_report",
    "coverage_term_missing",
    "detect_flaky",
    "flaky_min_runs",
    "flaky_failure_rate",
    "show_progress",
    "reruns",
    "reruns_delay",
    "timeout_method",
    "test_timeout",
)

#: One-shot inspection modes and the ``lintro test`` flag that requests each.
PYTEST_INSPECTION_FLAGS: dict[str, str] = {
    "collect_only": "--collect-only",
    "list_plugins": "--list-plugins",
    "check_plugins": "--check-plugins",
    "list_fixtures": "--fixtures",
    "fixture_info": "--fixture-info",
    "list_markers": "--markers",
    "parametrize_help": "--parametrize-help",
}

#: Options lintro accepts but whose value never reaches pytest's command line.
PYTEST_UNWIRED_OPTIONS: tuple[str, ...] = (
    "capture",
    "markers",
    "keywords",
    "exitfirst",
    "last_failed",
)


#: Why each remaining option is not read from ``tools.pytest``, and what to
#: use instead.
PYTEST_CLI_ONLY_REASONS: dict[str, str] = {
    **{
        key: f"a one-shot mode that replaces the test run; use lintro test {flag}"
        for key, flag in PYTEST_INSPECTION_FLAGS.items()
    },
    **dict.fromkeys(
        PYTEST_UNWIRED_OPTIONS,
        "lintro's pytest command never passes this option to pytest",
    ),
    "required_plugins": "read only by lintro test --check-plugins",
    "timeout": (
        "also the per-test deadline by default; pass --tool-options pytest:timeout=N"
    ),
}
