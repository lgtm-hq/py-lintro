"""A carried round says when the provider was still sent files (#3889).

A round after a base merge can queue no file at all, because every eligible
file carries coverage from earlier rounds, and still send the diff and the
changed files to the provider: the moved-finding check (#3466) re-asks about
an open finding whose file the pull request deleted or renamed. Such a round
may not claim it read no files.

Every test drives a scratch git repository through ``run_review``, persists
the round's state, reloads it and renders the sticky from the reloaded state.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from lintro.ai.providers.response import AIResponse
from lintro.ai.review.enums.delta_reason import DeltaReason
from lintro.ai.review.enums.finding_status import FindingStatus
from lintro.ai.review.models.review_finding import Severity
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.sticky.assembly import render_state_sticky
from tests.unit.ai.review import test_full_round_rename_3413 as harness
from tests.unit.ai.review.scratch_repo_fixtures import (
    commit,
    git,
    lines,
    moved_answer,
)


def _p1() -> dict[str, Any]:
    """The open finding the pull request's later push moves.

    Returns:
        The finding as the provider would return it.
    """
    return {
        **harness._x(file="a.py"),
        "severity": "P1",
        "failure_scenario": "Any caller of the module reads the wrong value.",
    }


def _merged_after(tmp_path: Path, *, change: str) -> tuple[Path, str, ReviewState]:
    """Report a P1, move its file, review that, then merge the base.

    A rename round carries the finding to the new path, which the next round
    queues as an open thread. The renamed case therefore keeps the finding as
    round one recorded it, beside round two's coverage: the new path is
    covered and nothing is queued while the finding still needs the check.

    Args:
        tmp_path: Pytest temp dir.
        change: ``"delete"`` or ``"rename"`` for ``a.py``.

    Returns:
        The repository at the merged head, the new base tip and the state the
        third round starts from.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.py").write_text(lines(300, label="base"))
    (repo / "main_only.py").write_text("x = 1\n")
    base = commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "pr")
    (repo / "a.py").write_text(lines(300, label="case"))
    (repo / "keep.py").write_text(lines(20, label="keep"))
    commit(repo, "first")
    first = harness._round(
        repo=repo,
        base=base,
        prior=None,
        reported=[_p1()],
        force_full=False,
    )
    reported = harness._with_thread(first.state)
    if change == "delete":
        (repo / "a.py").unlink()
    else:
        (repo / "a.py").rename(repo / "b.py")
    commit(repo, change)
    second = harness._round(
        repo=repo,
        base=base,
        prior=reported,
        reported=[],
        force_full=False,
        moved=moved_answer(still_present="unknown"),
    )
    git(repo, "checkout", "-q", "main")
    (repo / "main_only.py").write_text("x = 2\n")
    tip = commit(repo, "main moves")
    git(repo, "checkout", "-q", "pr")
    git(repo, "merge", "-q", "--no-edit", "main")
    if change == "rename":
        return repo, tip, replace(second.state, findings=reported.findings)
    return repo, tip, second.state


def _reloaded_sticky(state: ReviewState) -> str:
    """Persist the state, reload it and render the sticky from the copy.

    Args:
        state: State after a round.

    Returns:
        The sticky rendered from the reloaded state.
    """
    persisted = json.dumps(state.to_artifact_dict())
    return render_state_sticky(
        state=ReviewState.from_artifact_dict(json.loads(persisted)),
        repo="o/r",
        pr_number=1,
    )


@pytest.mark.parametrize("change", ["delete", "rename"])
@pytest.mark.parametrize(
    "answer",
    [
        moved_answer(still_present="false"),
        moved_answer(still_present="unknown"),
        RuntimeError("provider down"),
    ],
    ids=["fixed", "unknown", "provider-error"],
)
def test_a_carried_round_that_re_checks_a_moved_finding_says_files_were_sent(
    tmp_path: Path,
    change: str,
    answer: AIResponse | Exception,
) -> None:
    """The check's read is reported, whatever the provider answered."""
    repo, base, prior = _merged_after(tmp_path, change=change)

    round_ = harness._round(
        repo=repo,
        base=base,
        prior=prior,
        reported=[],
        force_full=False,
        moved=answer,
    )

    metadata = round_.result.metadata
    assert_that(metadata.reviewed_paths).is_empty()
    assert_that(metadata.moved_verification).is_not_none()
    assert_that(metadata.delta_reason).is_equal_to(str(DeltaReason.CARRIED_VERIFIED))
    assert_that(round_.state.runs[-1].coverage.delta_reason).is_equal_to(
        str(DeltaReason.CARRIED_VERIFIED),
    )
    for body in (round_.sticky, _reloaded_sticky(round_.state)):
        assert_that(body).contains("Round 3 re-reviewed no files")
        assert_that(body).contains("sent to the provider only to re-check")
        assert_that(body).does_not_contain("re-read no files")
        assert_that(body).does_not_contain("read the whole diff")
    expected = (
        FindingStatus.RESOLVED
        if isinstance(answer, AIResponse) and '"false"' in answer.content
        else FindingStatus.OPEN
    )
    assert_that(
        [(item.severity, item.status) for item in round_.state.findings],
    ).is_equal_to([(Severity.P1, expected)])


def test_a_carried_round_with_nothing_to_re_check_says_no_files_were_read(
    tmp_path: Path,
) -> None:
    """With the finding's file in place but covered, nothing is sent."""
    repo, base, prior = _merged_after(tmp_path, change="delete")
    settled = replace(prior, findings=())

    round_ = harness._round(
        repo=repo,
        base=base,
        prior=settled,
        reported=[],
        force_full=False,
    )

    assert_that(round_.result.metadata.token_usage["total"]).is_zero()
    assert_that(round_.result.metadata.delta_reason).is_equal_to(
        str(DeltaReason.CARRIED_ONLY),
    )
    assert_that(_reloaded_sticky(round_.state)).contains("Round 3 re-read no files")
