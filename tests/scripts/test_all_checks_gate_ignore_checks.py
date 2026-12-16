"""Keep the main gate from waiting on tag-publish approvals (#3787).

The release tag points at the merged main commit, so the tag-push publisher
shares that SHA with the main-push gate. Its protected ``pypi`` and ``npm``
jobs wait for a human, and without ``ignore-checks`` the gate waited with
them until its 180-minute timeout.

The pinned lgtm-ci gate (``scripts/ci/actions/all-checks-gate.sh``) applies
``ignore-checks`` with jq ``test($pat)``: an unanchored Oniguruma regex
search over workflow-run names, check-run names and commit-status contexts.
``re.search`` has the same semantics for the pattern used here.
"""

import re
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from assertpy import assert_that

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
GATE = WORKFLOWS / "all-checks-gate.yml"
PUBLISHER = WORKFLOWS / "publish-pypi-on-tag.yml"

# Names the gate must skip: the tag publisher's workflow run (it stays
# in_progress while a job waits) and its two approval-gated jobs as they
# appear as check runs on the commit (observed on v0.176.0 and v0.190.0).
APPROVAL_NAMES = (
    "Publish - PyPI Production",
    "Upload to PyPI",
    "Publish to npm / Publish npm package set / Publish npm package set",
)


def _load(path: Path) -> dict[str, Any]:
    """Parse one workflow file."""
    return cast("dict[str, Any]", yaml.safe_load(path.read_text(encoding="utf-8")))


def _ignore_pattern() -> str:
    """Return the gate's ignore-checks regex; empty means nothing is ignored."""
    job = _load(GATE)["jobs"]["gate"]
    return str((job.get("with") or {}).get("ignore-checks", ""))


def _ignored(name: str) -> bool:
    """Mirror the reusable gate's ``($pat != "") and test($pat)``."""
    pattern = _ignore_pattern()
    return pattern != "" and re.search(pattern, name) is not None


def _tag_triggered() -> list[Path]:
    """Return every workflow that runs on a tag push."""
    found = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        events = _load(path).get("on")
        push = events.get("push") if isinstance(events, dict) else None
        if isinstance(push, dict) and ("tags" in push or "tags-ignore" in push):
            found.append(path)
    return found


def _ordinary_check_names() -> set[str]:
    """Collect workflow and job display names outside the tag publisher."""
    names: set[str] = set()
    for path in WORKFLOWS.glob("*.y*ml"):
        if path == PUBLISHER:
            continue
        workflow = _load(path)
        names.add(str(workflow.get("name", path.name)))
        for key, job in (workflow.get("jobs") or {}).items():
            names.add(str(job.get("name", key)))
    return names


@pytest.mark.parametrize("name", APPROVAL_NAMES)
def test_gate_ignores_tag_publish_approvals(name: str) -> None:
    """A waiting release approval must not hold the main gate open."""
    assert_that(_ignored(name)).described_as(name).is_true()


def test_approval_names_match_the_publisher() -> None:
    """The ignored names are the publisher's real workflow and job names."""
    publisher = _load(PUBLISHER)
    jobs = publisher["jobs"]
    assert_that(publisher["name"]).is_equal_to(APPROVAL_NAMES[0])
    assert_that(jobs["pypi-upload"]["name"]).is_equal_to(APPROVAL_NAMES[1])
    assert_that(jobs["pypi-upload"]["environment"]).is_equal_to("pypi")
    callee = _load(WORKFLOWS / "publish-npm.yml")["jobs"]["publish"]
    assert_that(callee["with"]["environment"]).is_equal_to("npm")
    assert_that(APPROVAL_NAMES[2]).starts_with(
        f"{jobs['npm-publish']['name']} / {callee['name']} / ",
    )


def test_every_tag_triggered_workflow_is_ignored() -> None:
    """A new tag publisher with an approval would re-open the deadlock."""
    tagged = _tag_triggered()
    assert_that(tagged).is_not_empty()
    for path in tagged:
        name = _load(path)["name"]
        assert_that(_ignored(name)).described_as(path.name).is_true()


def test_gate_still_judges_ordinary_checks() -> None:
    """The pattern is anchored: no CI workflow or job name is skipped."""
    names = _ordinary_check_names() | {"CI - Tests", "CI - Docker"}
    assert_that(names).contains("CI - Tests", "CI - Docker")
    skipped = sorted(name for name in names if _ignored(name))
    assert_that(skipped).is_empty()
    for near_miss in (
        "Publish - PyPI Production (dry run)",
        "Upload to PyPI test",
        "Publish to npm / Verify and stage npm package set",
        "Publish - npm",
    ):
        assert_that(_ignored(near_miss)).described_as(near_miss).is_false()
