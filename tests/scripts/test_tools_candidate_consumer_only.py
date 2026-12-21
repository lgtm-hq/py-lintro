"""Tests for the consumer-only gate on the tools candidate workflow (#3814)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]
_REPOSITORY = "lgtm-hq/py-lintro"
_PR_NUMBER = 3804
_CONSUMER_FILES = ["Dockerfile", "docker/ai-tools.Dockerfile"]


def _load(name: str, path: Path) -> ModuleType:
    """Load a standalone CI helper as a test module."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def promotion_module() -> ModuleType:
    """Load the main-push promotion classifier."""
    return _load(
        "promote_tools_candidate",
        _REPO_ROOT / "scripts/ci/promote-tools-candidate.py",
    )


@pytest.fixture
def resolver_module() -> ModuleType:
    """Load the Renovate PR resolver."""
    return _load(
        "resolve_renovate_pr",
        _REPO_ROOT / "scripts/ci/resolve-renovate-pr.py",
    )


def _fake_gh(
    *,
    files: list[str] | None = None,
    changed_files: object | None = None,
    records: list[object] | None = None,
) -> Any:
    """Build a GitHub API fake serving one PR's own file list.

    Args:
        files: Paths the PR changes against its own base.
        changed_files: ``changed_files`` count GitHub reports for the PR;
            defaults to the number of file records.
        records: Raw file records to serve instead of building one per path
            in *files*.

    Returns:
        A callable standing in for ``gh_json``. Any endpoint other than the
        PR and its file list fails, so a classifier that consulted the pushed
        range would not pass.
    """
    entries: list[object] = (
        [{"filename": name} for name in files or []] if records is None else records
    )
    count = len(entries) if changed_files is None else changed_files

    def fake(*args: str) -> object:
        endpoint = args[0]
        if endpoint == f"repos/{_REPOSITORY}/pulls/{_PR_NUMBER}/files?per_page=100":
            assert_that(args[1:]).is_equal_to(("--paginate", "--slurp"))
            return [entries]
        if endpoint == f"repos/{_REPOSITORY}/pulls/{_PR_NUMBER}":
            return {"number": _PR_NUMBER, "changed_files": count}
        raise AssertionError(f"unexpected GitHub request: {endpoint}")

    return fake


def test_candidate_and_promote_share_one_classifier(
    *,
    promotion_module: ModuleType,
    resolver_module: ModuleType,
) -> None:
    """Both flows use the same objects, so their definitions cannot drift."""
    shared = sys.modules[resolver_module.is_consumer_only.__module__]

    assert_that(shared.__file__).ends_with("scripts/ci/tools_image_paths.py")
    assert_that(promotion_module._is_consumer_only).is_same_as(
        shared.is_consumer_only,
    )
    assert_that(resolver_module.is_consumer_only).is_same_as(shared.is_consumer_only)
    assert_that(promotion_module.CONSUMER_PATHS).is_same_as(shared.CONSUMER_PATHS)
    assert_that(promotion_module.pull_request_files).is_same_as(
        shared.pull_request_files,
    )
    assert_that(resolver_module.pull_request_file_list).is_same_as(
        shared.pull_request_file_list,
    )
    assert_that(shared.CONSUMER_PATHS).is_equal_to(frozenset(_CONSUMER_FILES))
    for script in ("promote-tools-candidate.py", "resolve-renovate-pr.py"):
        source = (_REPO_ROOT / "scripts/ci" / script).read_text(encoding="utf-8")
        assert_that(source).does_not_contain("CONSUMER_PATHS =")
        assert_that(source).does_not_contain("def is_consumer_only(")
        assert_that(source).does_not_contain("def _is_consumer_only(")


@pytest.mark.parametrize(
    "files",
    [
        ["Dockerfile"],
        ["docker/ai-tools.Dockerfile"],
        _CONSUMER_FILES,
        ["Dockerfile", "lintro/_tool_versions.py"],
        ["Dockerfile", "lintro/tools/manifest.src.json"],
        ["lintro/_tool_versions.py"],
        ["Dockerfile", "README.md"],
        ["scripts/utils/install-tools.sh"],
    ],
)
def test_candidate_skip_matches_promotion_skip(
    *,
    promotion_module: ModuleType,
    resolver_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    files: list[str],
) -> None:
    """The candidate build is skipped exactly when promotion would skip."""
    monkeypatch.setattr(resolver_module, "_gh_json", _fake_gh(files=files))
    monkeypatch.setattr(
        promotion_module,
        "_merged_pr",
        lambda **kwargs: {
            "number": _PR_NUMBER,
            "state": "closed",
            "merged_at": "2026-12-01T00:00:00Z",
            "user": {"login": "renovate[bot]"},
            "head": {"ref": "renovate/ai-tools-digest", "sha": "a" * 40},
        },
    )
    monkeypatch.setattr(promotion_module, "_gh_json", _fake_gh(files=files))
    monkeypatch.setattr(
        promotion_module,
        "_candidate_tag_for_pr",
        lambda **kwargs: f"tools-candidate-pr{_PR_NUMBER}-{'a' * 12}",
    )

    action, _ = promotion_module.resolve_main_action(
        repository=_REPOSITORY,
        merge_sha="b" * 40,
        ref=promotion_module.MAIN_REF,
    )
    skipped = resolver_module.is_consumer_only_pr(
        repository=_REPOSITORY,
        pr_number=_PR_NUMBER,
    )

    assert_that(skipped).is_equal_to(action == "skip")
    assert_that(skipped).is_equal_to(set(files) <= set(_CONSUMER_FILES))


def test_rebased_consumer_only_pr_skips_the_candidate(
    *,
    resolver_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A rebase that drags main's tool changes into the range still skips.

    Regression for #3814: after Renovate rebased a digest-only PR, the pushed
    range held ``lintro/_tool_versions.py`` and matched the workflow's paths
    filter. The PR's own diff still touched only the consumer Dockerfiles.
    The fake fails on any request for the pushed range, so the verdict can
    only come from the PR's own file list.
    """
    requests: list[str] = []
    fake = _fake_gh(files=["Dockerfile"])

    def recording(*args: str) -> object:
        requests.append(args[0])
        if "/pulls?" in args[0]:
            return [{"number": _PR_NUMBER}]
        return fake(*args)

    output = tmp_path / "output"
    monkeypatch.setattr(resolver_module, "_gh_json", recording)
    monkeypatch.setenv("GITHUB_REPOSITORY", _REPOSITORY)
    monkeypatch.setenv("GITHUB_REF_NAME", "renovate/ai-tools-digest")
    monkeypatch.setenv("GITHUB_SHA", "1d5503417" + "0" * 31)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert_that(resolver_module.main()).is_equal_to(0)

    lines = output.read_text(encoding="utf-8").splitlines()
    assert_that(lines).contains(f"pr-number={_PR_NUMBER}", "consumer-only=true")
    assert_that(requests).is_length(3)
    for request in requests:
        assert_that(request).does_not_contain("compare")
        assert_that(request).does_not_contain("commits")


@pytest.mark.parametrize(
    "files",
    [
        ["Dockerfile", "lintro/_tool_versions.py"],
        ["Dockerfile", "lintro/tools/manifest.src.json"],
        [],
    ],
)
def test_tool_input_or_empty_pr_builds_a_candidate(
    *,
    resolver_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    files: list[str],
) -> None:
    """A real tool-version PR, or an empty file list, is never skipped."""

    def fake(*args: str) -> object:
        if "/pulls?" in args[0]:
            return [{"number": _PR_NUMBER}]
        return _fake_gh(files=files)(*args)

    output = tmp_path / "output"
    monkeypatch.setattr(resolver_module, "_gh_json", fake)
    monkeypatch.setenv("GITHUB_REPOSITORY", _REPOSITORY)
    monkeypatch.setenv("GITHUB_REF_NAME", "renovate/tool")
    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert_that(resolver_module.main()).is_equal_to(0)
    assert_that(output.read_text(encoding="utf-8").splitlines()).contains(
        "consumer-only=false",
        f"candidate-tag=tools-candidate-pr{_PR_NUMBER}-{'c' * 12}",
    )


@pytest.mark.parametrize(
    "payload",
    [
        RuntimeError("HTTP 502"),
        ValueError("invalid JSON"),
        None,
        {"message": "Server Error"},
        [{"filename": "Dockerfile"}],
        [[{"filename": "Dockerfile"}, {"sha": "abc"}]],
    ],
    ids=["api-error", "bad-json", "empty-body", "error-object", "unpaged", "no-name"],
)
def test_file_lookup_failure_builds_a_candidate(
    *,
    resolver_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    payload: object,
) -> None:
    """A failed or malformed file lookup fails closed to building."""

    def fake(*args: str) -> object:
        if isinstance(payload, Exception):
            raise payload
        return payload

    monkeypatch.setattr(resolver_module, "_gh_json", fake)

    assert_that(
        resolver_module.is_consumer_only_pr(
            repository=_REPOSITORY,
            pr_number=_PR_NUMBER,
        ),
    ).is_false()


@pytest.mark.parametrize("changed_files", [301, 3, 0, "2", True, {}])
def test_truncated_file_list_builds_a_candidate(
    *,
    resolver_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    changed_files: object,
) -> None:
    """A list that disagrees with the PR's file count is not trusted.

    GitHub caps the files endpoint, so a large PR can return a consumer-only
    prefix. The PR's own ``changed_files`` count exposes the truncation.
    """
    monkeypatch.setattr(
        resolver_module,
        "_gh_json",
        _fake_gh(files=_CONSUMER_FILES, changed_files=changed_files),
    )

    assert_that(
        resolver_module.is_consumer_only_pr(
            repository=_REPOSITORY,
            pr_number=_PR_NUMBER,
        ),
    ).is_false()


def _promotion_action(
    *,
    promotion_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    records: list[object],
    author: str,
) -> str:
    """Classify the main push that merges a PR with the given file records.

    Args:
        promotion_module: Loaded promotion classifier.
        monkeypatch: Pytest monkeypatch fixture.
        records: Raw file records GitHub reports for the merged PR.
        author: Login of the PR author.

    Returns:
        The promotion action, or ``"error"`` when promotion refuses to
        classify the push and fails the job.
    """
    monkeypatch.setattr(
        promotion_module,
        "_merged_pr",
        lambda **kwargs: {
            "number": _PR_NUMBER,
            "state": "closed",
            "merged_at": "2026-12-01T00:00:00Z",
            "user": {"login": author},
            "head": {"ref": "renovate/ai-tools-digest", "sha": "a" * 40},
        },
    )
    monkeypatch.setattr(promotion_module, "_gh_json", _fake_gh(records=records))
    monkeypatch.setattr(
        promotion_module,
        "_candidate_tag_for_pr",
        lambda **kwargs: f"tools-candidate-pr{_PR_NUMBER}-{'a' * 12}",
    )
    try:
        action, _ = promotion_module.resolve_main_action(
            repository=_REPOSITORY,
            merge_sha="b" * 40,
            ref=promotion_module.MAIN_REF,
        )
    except RuntimeError:
        return "error"
    return str(action)


_RENAME_INTO_CONSUMER = {
    "status": "renamed",
    "previous_filename": "docker/tools.Dockerfile",
    "filename": "Dockerfile",
}


@pytest.mark.parametrize("author", ["renovate[bot]", "octocat"])
@pytest.mark.parametrize(
    "records",
    [
        [_RENAME_INTO_CONSUMER],
        [{"previous_filename": "docker/tools.Dockerfile", "filename": "Dockerfile"}],
        [{"status": "renamed", "filename": "Dockerfile"}],
        [{"status": "renamed", "previous_filename": None, "filename": "Dockerfile"}],
        [{"status": "renamed", "previous_filename": "", "filename": "Dockerfile"}],
        [{"status": "renamed", "previous_filename": 7, "filename": "Dockerfile"}],
        [{"status": "modified", "previous_filename": None, "filename": "Dockerfile"}],
        [{"filename": "Dockerfile"}, None],
        [{"filename": "Dockerfile"}, 1],
        [{"filename": "Dockerfile"}, "docker/ai-tools.Dockerfile"],
        [{"filename": ""}],
    ],
    ids=[
        "rename-from-tool-input",
        "previous-name-without-status",
        "rename-missing-source",
        "rename-null-source",
        "rename-empty-source",
        "rename-non-string-source",
        "null-source-without-rename",
        "null-entry",
        "int-entry",
        "str-entry",
        "empty-filename",
    ],
)
def test_rename_source_or_malformed_record_never_skips(
    *,
    promotion_module: ModuleType,
    resolver_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    records: list[object],
    author: str,
) -> None:
    """Neither flow skips on a hidden rename source or an unusable record.

    A rename is one record, so ``changed_files`` agrees with the record count
    here in every case. Only the rename's source path, or the rejection of a
    record that cannot be read, keeps the candidate build and the promotion
    from treating the PR as consumer-only.
    """
    monkeypatch.setattr(resolver_module, "_gh_json", _fake_gh(records=records))

    skipped = resolver_module.is_consumer_only_pr(
        repository=_REPOSITORY,
        pr_number=_PR_NUMBER,
    )
    action = _promotion_action(
        promotion_module=promotion_module,
        monkeypatch=monkeypatch,
        records=records,
        author=author,
    )

    assert_that(skipped).is_false()
    assert_that(action).is_not_equal_to("skip")


def test_rename_reports_both_paths_and_counts_once(
    *,
    resolver_module: ModuleType,
) -> None:
    """A rename yields source and destination but stays one file record."""
    listing = resolver_module.pull_request_file_list(
        repository=_REPOSITORY,
        pr_number=_PR_NUMBER,
        gh_json=_fake_gh(records=[_RENAME_INTO_CONSUMER]),
    )

    assert_that(listing.paths).is_equal_to({"Dockerfile", "docker/tools.Dockerfile"})
    assert_that(listing.record_count).is_equal_to(1)


@pytest.mark.parametrize("author", ["renovate[bot]", "octocat"])
def test_rename_between_consumer_paths_still_skips(
    *,
    promotion_module: ModuleType,
    resolver_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    author: str,
) -> None:
    """One rename record whose two paths are both consumer pins is skipped.

    The count check compares file records, not expanded paths, so the second
    path of a rename does not look like a truncated list.
    """
    records: list[object] = [
        {
            "status": "renamed",
            "previous_filename": "docker/ai-tools.Dockerfile",
            "filename": "Dockerfile",
        },
    ]
    monkeypatch.setattr(resolver_module, "_gh_json", _fake_gh(records=records))

    skipped = resolver_module.is_consumer_only_pr(
        repository=_REPOSITORY,
        pr_number=_PR_NUMBER,
    )
    action = _promotion_action(
        promotion_module=promotion_module,
        monkeypatch=monkeypatch,
        records=records,
        author=author,
    )

    assert_that(skipped).is_true()
    assert_that(action).is_equal_to("skip")


@pytest.mark.parametrize("author", ["renovate[bot]", "octocat"])
def test_repeated_destination_filename_never_skips(
    *,
    promotion_module: ModuleType,
    resolver_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    author: str,
) -> None:
    """Neither flow skips when the file list repeats one destination path.

    Two identical consumer records match ``changed_files=2`` by record count
    while a second changed file, possibly a tool input, is missing from the
    response. The repeated destination marks the list as malformed.
    """
    records: list[object] = [{"filename": "Dockerfile"}, {"filename": "Dockerfile"}]
    monkeypatch.setattr(
        resolver_module,
        "_gh_json",
        _fake_gh(records=records, changed_files=2),
    )

    skipped = resolver_module.is_consumer_only_pr(
        repository=_REPOSITORY,
        pr_number=_PR_NUMBER,
    )
    action = _promotion_action(
        promotion_module=promotion_module,
        monkeypatch=monkeypatch,
        records=records,
        author=author,
    )

    assert_that(skipped).is_false()
    assert_that(action).is_not_equal_to("skip")


def test_rename_source_may_repeat_another_destination(
    *,
    resolver_module: ModuleType,
) -> None:
    """A rename source equal to another record's destination is accepted.

    Only destination filenames must be unique. Renaming ``A`` to ``B`` while
    ``C`` is renamed to ``A`` is a well-formed list of two records.
    """
    records: list[object] = [
        {
            "status": "renamed",
            "previous_filename": "Dockerfile",
            "filename": "docker/ai-tools.Dockerfile",
        },
        {
            "status": "renamed",
            "previous_filename": "docker/tools.Dockerfile",
            "filename": "Dockerfile",
        },
    ]

    listing = resolver_module.pull_request_file_list(
        repository=_REPOSITORY,
        pr_number=_PR_NUMBER,
        gh_json=_fake_gh(records=records),
    )

    assert_that(listing.paths).is_equal_to(
        {"Dockerfile", "docker/ai-tools.Dockerfile", "docker/tools.Dockerfile"},
    )
    assert_that(listing.record_count).is_equal_to(2)


def test_pr_detail_lookup_failure_builds_a_candidate(
    *,
    resolver_module: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failing to confirm the file count fails closed to building."""

    def fake(*args: str) -> object:
        if "/files?" in args[0]:
            return [[{"filename": "Dockerfile"}]]
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(resolver_module, "_gh_json", fake)

    assert_that(
        resolver_module.is_consumer_only_pr(
            repository=_REPOSITORY,
            pr_number=_PR_NUMBER,
        ),
    ).is_false()


def test_candidate_workflow_gates_the_build_on_the_classifier() -> None:
    """Only an explicit consumer-only verdict keeps the build from running."""
    path = _REPO_ROOT / ".github/workflows/docker-tools-candidate.yml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]

    resolve = jobs["resolve-pr"]
    assert_that(resolve["outputs"]["consumer-only"]).is_equal_to(
        "${{ steps.resolve.outputs.consumer-only }}",
    )
    assert_that(resolve["permissions"]).is_equal_to(
        {"contents": "read", "pull-requests": "read"},
    )
    resolve_step = next(
        step for step in resolve["steps"] if step.get("id") == "resolve"
    )
    assert_that(resolve_step["run"]).is_equal_to(
        "python3 scripts/ci/resolve-renovate-pr.py",
    )

    gate = jobs["candidate-gate"]
    assert_that(gate["needs"]).is_equal_to("resolve-pr")
    assert_that(gate["permissions"]).is_equal_to({})
    assert_that(gate["if"]).contains("github.actor == 'renovate[bot]'")
    assert_that(gate["if"]).contains("needs.resolve-pr.result == 'success'")
    assert_that(gate["if"]).contains(
        "needs.resolve-pr.outputs['consumer-only'] != 'true'",
    )

    build = jobs["candidate-build"]
    assert_that(build["needs"]).is_equal_to(["resolve-pr", "candidate-gate"])
    assert_that(build["if"]).contains("needs.candidate-gate.result == 'success'")
    # Reusable-workflow callers must not read needs outputs in their condition.
    assert_that(build["if"]).does_not_contain("outputs")

    digest = jobs["push-digest"]
    assert_that(digest["needs"]).contains("candidate-build")
    assert_that(digest["if"]).contains("needs.candidate-build.result == 'success'")
