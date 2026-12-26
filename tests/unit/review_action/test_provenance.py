"""What the review action records about the lintro it used (#3757)."""

from __future__ import annotations

import pytest
from assertpy import assert_that

from tests.unit.review_action.harness import (
    FakeGitHub,
    Sandbox,
    default_inputs,
    run_action,
)


@pytest.mark.parametrize(
    ("pin", "system", "source", "version", "line"),
    [
        (
            "0.190.0",
            "Linux",
            "action manifest",
            "0.190.0",
            "Lintro 0.190.0 · action manifest (`actions-v2.0.0`)\n",
        ),
        (
            "0.191.0",
            "Linux",
            "action manifest",
            "0.190.0",
            "**warning:** runtime.json pins lintro 0.191.0\n",
        ),
        ("0.188.2", "Linux", "rejected", "0.188.2", "Lintro 0.188.2 · rejected\n"),
        ("0.190.0", "macOS", "not run (skipped)", "", "Lintro · not run (skipped)\n"),
    ],
)
def test_review_provenance(
    box: Sandbox,
    api: FakeGitHub,
    pin: str,
    system: str,
    source: str,
    version: str,
    line: str,
) -> None:
    """The summary and outputs name the installed, rejected or missing lintro."""
    box.set_lintro_pin(pin)
    box.env["RUNNER_OS"] = system
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"lintro-source": source},
        {"lintro-version": version},
    )
    assert_that(run.summary).contains(line)
    assert_that(run.summary.count(source)).is_equal_to(1)
    for notice in api.notices():
        assert_that(notice["body"]).does_not_contain("action manifest")


@pytest.mark.parametrize(
    "failure",
    [{"npm": "fail"}, {"version": "fail"}],
    ids=["agent-cli-install", "version-probe"],
)
def test_provenance_survives_a_later_install_failure(
    box: Sandbox,
    api: FakeGitHub,
    failure: dict[str, str],
) -> None:
    """Once lintro is installed, a failing later step cannot report it as skipped."""
    box.scenario.update(failure)
    box.write_scenario()
    run = run_action(box, default_inputs(api))
    assert_that(run.outputs).contains_entry(
        {"reason": "install_failed"},
        {"lintro-source": "action manifest"},
        {"lintro-version": "0.190.0"},
    )
    assert_that(run.summary).contains(
        "Lintro 0.190.0 · action manifest (`actions-v2.0.0`)\n",
    )
    assert_that(run.summary).does_not_contain("not run (skipped)")
    assert_that(run.summary.count("action manifest")).is_equal_to(1)
