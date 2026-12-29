"""Exercise file-group packing at the review budget boundary (#3903)."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from assertpy import assert_that

from lintro.ai.config import AIConfig
from lintro.ai.enums import AITransport
from lintro.ai.providers.capabilities import ProviderCapabilities
from lintro.ai.review.chunker.packing import pack_review_groups
from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.exceptions import ReviewContextError
from lintro.ai.review.models.changed_file import ChangedFile
from lintro.ai.review.models.coverage_record import CoverageRecord
from lintro.ai.review.models.review_chunk import ReviewChunk
from lintro.ai.review.models.review_context import ReviewContext
from lintro.ai.review.models.review_state import ReviewState
from lintro.ai.review.models.run_identity import RunIdentity
from lintro.ai.review.models.run_record import RunRecord
from lintro.ai.review.models.skipped_file import SkippedFile
from lintro.ai.review.repo_context import RepoContextSource, build_repo_context
from lintro.ai.review.run_execution import chunk_run_plan
from lintro.ai.review.run_planning import ReviewRunPlan, plan_run
from lintro.ai.review.session import ChunkRunPlan, ReviewSessionOptions
from lintro.ai.review.timings import ReviewTimingRecorder
from lintro.ai.token_budget import estimate_tokens
from tests.unit.ai.conftest import MockAIProvider
from tests.unit.ai.review.review_fixtures import make_review_context

_TARGET = 1000


def _context(offset: int) -> ReviewContext:
    """Vary the final edit while keeping twelve independent paths fixed."""
    paths = [f"part-{i:02}/value-{i}.py" for i in range(12)]
    sections = [
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -1 +1 @@\n-value = {i}\n+value = {i+1}  # " + "x" * 185 + "\n"
        for i, path in enumerate(paths)
    ]
    text = "".join(sections).rstrip("\n")
    return make_review_context(
        unified_diff=text.ljust(4 * (_TARGET + offset) - 1, "x") + "\n",
        changed_files=[
            ChangedFile(path=path, status="modified", additions=1, deletions=1)
            for path in paths
        ],
    )


def _plans(
    context: ReviewContext,
    *,
    transport: AITransport = AITransport.API,
    prior: ReviewState | None = None,
    force: bool = False,
    allowance: int = 0,
) -> tuple[ReviewRunPlan, ChunkRunPlan]:
    """Build the real logical plan and provider inputs without a live call."""
    options = ReviewSessionOptions(
        provider=MockAIProvider(),
        ai_config=AIConfig(
            transport=transport,
            review_chunk_diff_tokens=_TARGET,
            review_context_tokens=allowance,
            max_parallel_calls=1,
            cli_max_diff_bytes=10000,
        ),
        checklist_items=[],
        checklist_text="",
        classifications=[],
        prior_state=prior,
        force_semantic_chunking=force,
    )
    plan = plan_run(context=context, options=options, timings=ReviewTimingRecorder())
    return plan, chunk_run_plan(
        context=context,
        options=options,
        plan=plan,
        interrupt=asyncio.Event(),
    )


def _requests(
    context: ReviewContext,
    transport: AITransport = AITransport.API,
) -> list[ReviewChunk]:
    """Collect all requests as if the first review ran to completion."""
    plan, inputs = _plans(context, transport=transport)
    return list(pack_review_groups(groups=plan.chunks, plan=inputs))


@pytest.mark.parametrize("transport", [AITransport.API, AITransport.CLI])
@pytest.mark.parametrize(
    ("offset", "expected"),
    [(-1, 1), (0, 1), (1, 2)],
    ids=["below", "at", "above"],
)
def test_one_more_token_keeps_small_groups_together(
    transport: AITransport,
    offset: int,
    expected: int,
) -> None:
    """One edit should require one additional request, with no gaps or repeats."""
    context = _context(offset)
    assert_that(estimate_tokens(context.unified_diff)).is_equal_to(_TARGET + offset)
    requests = _requests(context, transport)
    assert_that(requests).is_length(expected)
    assert_that("".join(chunk.diff for chunk in requests)).is_equal_to(
        context.unified_diff,
    )
    assert_that([path for chunk in requests for path in chunk.files]).is_equal_to(
        [f.path for f in context.changed_files],
    )
    for chunk in requests:
        assert_that(estimate_tokens(chunk.diff)).is_less_than_or_equal_to(_TARGET)
    assert_that(_requests(context, transport)).is_equal_to(requests)


def test_resume_does_not_invalidate_unrelated_batch_members() -> None:
    """Neighbors in a request do not become dependencies on the next push."""
    context = _context(1)
    plan, _ = _plans(context)
    provider = MockAIProvider()
    prior = ReviewState(
        runs=(
            RunRecord(
                identity=RunIdentity(
                    round=1,
                    model=provider.model_name,
                    provider=provider.name,
                    model_verification="verified",
                ),
            ),
        ),
        coverage=tuple(
            CoverageRecord(path=p, patch_hash=h) for p, h in plan.resume.hashes.items()
        ),
    )
    changed = replace(
        context,
        unified_diff=context.unified_diff.replace("+value = 1  #", "+value = 9  #", 1),
    )
    resumed, _ = _plans(changed, prior=prior)
    assert_that(resumed.resume.queue).contains_only(context.changed_files[0].path)
    assert_that(resumed.chunks).is_length(1)
    assert_that(resumed.chunks[0].files).contains_only(context.changed_files[0].path)


@pytest.mark.parametrize("cut", [False, True], ids=["whole", "truncated"])
def test_large_hunk_stays_isolated(cut: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a file that exceeds the hard limit can lose content."""
    monkeypatch.setattr(
        "lintro.ai.review.run_planning.calculate_available_diff_tokens",
        lambda **kw: 2000,
    )
    context = _context(1)
    bigger = replace(
        context,
        unified_diff=context.unified_diff.replace(
            "+value = 1  #",
            "+value = 1  #" + "a" * (9000 if cut else 5000),
            1,
        ),
    )
    first, *others = _requests(bigger)
    assert_that(first.files).is_equal_to([context.changed_files[0].path])
    assert_that(first.truncated).is_equal_to(cut)
    assert_that(bigger.unified_diff).starts_with(first.diff)
    assert_that("".join(chunk.diff for chunk in others)).is_equal_to(
        context.unified_diff[context.unified_diff.index("diff --git", 1) :],
    )
    if not cut:
        assert_that(first.diff + "".join(chunk.diff for chunk in others)).is_equal_to(
            bigger.unified_diff,
        )


def test_cli_checks_whole_diff_byte_limit_before_packing() -> None:
    """Packing cannot bypass the CLI byte limit, even with multi-byte input."""
    context = _context(1)
    wide = replace(context, unified_diff=context.unified_diff.replace("x", "🌱"))
    with pytest.raises(ReviewContextError, match="byte ceiling"):
        _requests(wide, AITransport.CLI)
    assert_that(_requests(wide)).is_length(2)


def test_mixed_files_keep_renames_deletions_and_source_pairs() -> None:
    """Keep the rename and source pair without reintroducing a standalone deletion."""
    context = _context(1)
    extra = [
        ChangedFile(
            path="docs/new.md",
            previous_path="docs/old.md",
            status="renamed",
            additions=0,
            deletions=0,
        ),
        ChangedFile(path="ci/old.yml", status="deleted", additions=0, deletions=1),
        ChangedFile(path="src/items.py", status="modified", additions=1, deletions=1),
        ChangedFile(
            path="tests/test_items.py",
            status="modified",
            additions=1,
            deletions=1,
        ),
    ]
    sections = [
        "diff --git a/docs/old.md b/docs/new.md\nsimilarity index 100%\nrename from docs/old.md\nrename to docs/new.md\n",
        "diff --git a/ci/old.yml b/ci/old.yml\ndeleted file mode 100644\n--- a/ci/old.yml\n+++ /dev/null\n@@ -1 +0,0 @@\n-name: old\n",
        *[
            f"diff --git a/{f.path} b/{f.path}\n--- a/{f.path}\n+++ b/{f.path}\n@@ -1 +1 @@\n-old = 0\n+new = {i}\n"
            for i, f in enumerate(extra[2:])
        ],
    ]
    mixed = replace(
        context,
        unified_diff="".join(sections) + context.unified_diff,
        changed_files=[*extra, *context.changed_files],
    )
    plan, _ = _plans(mixed)
    requests = _requests(mixed)
    files = [path for chunk in requests for path in chunk.files]
    removed = extra[1]
    expected = sorted(f.path for f in mixed.changed_files if f != removed)
    assert_that(sorted(files)).is_equal_to(expected)
    assert_that(plan.resume.eligible).does_not_contain(removed.path)
    source = next(chunk for chunk in requests if extra[2].path in chunk.files)
    assert_that(source.files).contains(extra[3].path)
    combined = "".join(chunk.diff for chunk in requests)
    assert_that(combined).does_not_contain(sections[1])
    for section in [sections[0], *sections[2:]]:
        assert_that(combined.count(section)).is_equal_to(1)
    assert_that(combined).is_equal_to(
        "".join(chunk.diff for chunk in plan.chunks),
    )


def test_deferred_deletion_stays_owed() -> None:
    """An unread deletion over the outer limit still prevents full coverage."""
    removed = ChangedFile(
        path="ci/deferred.yml",
        status="deleted",
        additions=0,
        deletions=1,
    )
    skip = SkippedFile(path=removed.path, reason=FileSkipReason.DIFF_BUDGET)
    context = replace(_context(1), deferred_files=(removed,), skipped_files=[skip])
    plan, _ = _plans(context)
    assert_that(plan.resume.eligible).contains(removed.path)
    assert_that([p for c in plan.chunks for p in c.files]).does_not_contain(
        removed.path,
    )


@pytest.mark.parametrize("transport", [AITransport.API, AITransport.CLI])
def test_sampled_groups_share_a_request(
    transport: AITransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A repeated edit in each directory must not mean a call per directory."""
    monkeypatch.setattr(
        MockAIProvider,
        "capabilities",
        ProviderCapabilities(supports_sessions=True),
    )
    paths = [f"d{i}/f{j}.py" for i in range(6) for j in range(6)]
    sections = [
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -1 +1 @@\n-old = 1\n+new = {path[1]}\n"
        for path in paths
    ]
    text = "".join(sections)
    trailer = "diff --git a/notes.md b/notes.md\n--- a/notes.md\n+++ b/notes.md\n@@ -1 +1 @@\n-old\n+"
    context = make_review_context(
        changed_files=[
            ChangedFile(path=p, status="modified", additions=1, deletions=1)
            for p in [*paths, "notes.md"]
        ],
        unified_diff=(text + trailer).ljust(4 * _TARGET - 1, "x") + "\n",
    )
    assert_that(estimate_tokens(context.unified_diff)).is_equal_to(_TARGET)
    at_limit, _ = _plans(context, transport=transport)
    assert_that(at_limit.chunks).is_length(1)
    assert_that(at_limit.use_durable_session).is_true()
    above = replace(context, unified_diff=context.unified_diff[:-1] + "xxxx\n")
    plan, _ = _plans(above, transport=transport)
    requests = _requests(above, transport)
    assert_that(plan.use_one_shot).is_true()
    assert_that(plan.use_durable_session).is_false()
    assert_that({s.reason for s in plan.chunk_skips}).is_equal_to(
        {FileSkipReason.REPETITIVE_DIFF},
    )
    assert_that(plan.chunk_skips).is_length(18)
    assert_that(requests).is_length(1)
    assert_that(requests[0].diff).is_equal_to(
        "".join(c.diff for c in plan.chunks),
    )
    assert_that(requests[0].metadata_note).is_equal_to(
        " ".join(
            dict.fromkeys(c.metadata_note for c in plan.chunks if c.metadata_note),
        ),
    )


def test_all_groups_keep_their_context() -> None:
    """Compare every group to what the same file would see in isolation."""
    context = _context(1)
    plan, inputs = _plans(context, allowance=1200)
    content = {
        file.path: f"value = {i+1}\nlimit = {i}\n" + "# padding\n" * 100
        for i, file in enumerate(context.changed_files)
    }
    source = RepoContextSource(reader=content.get)

    def evidence(chunk: ReviewChunk) -> set[tuple[str, str]]:
        """Return the redacted context entries a request will carry."""
        section = build_repo_context(
            chunk=chunk,
            context=context,
            source=source,
            budget_tokens=inputs.context_budget,
        )
        assert_that(section.tokens).is_less_than_or_equal_to(inputs.context_budget)
        return {(f.path, f.text) for f in section.files}

    original = {group.files[0]: evidence(group) for group in plan.chunks}
    requests = list(
        pack_review_groups(
            groups=plan.chunks,
            plan=replace(inputs, repo_context=source),
        ),
    )
    assert_that(len(requests)).is_between(2, 11)
    for batch in requests:
        actual = evidence(batch)
        for path in batch.files:
            assert_that(original[path]).is_not_empty()
            assert_that(original[path].issubset(actual)).is_true()


def test_importers_do_not_force_one_request_per_group() -> None:
    """A missing neighbour should only prevent combinations that lose its context."""
    paths = [f"a{i:02}/core{i}.py" for i in range(10)]
    readers = [f"b{i:02}/use{i}.py" for i in range(10)]
    files = [*paths, *readers]
    content = {p: f"VALUE = {i}\n" for i, p in enumerate(paths)}
    content.update({p: f"import a{i:02}.core{i}\n" for i, p in enumerate(readers)})
    context = make_review_context(
        changed_files=[
            ChangedFile(path=p, status="modified", additions=1, deletions=1)
            for p in files
        ],
        unified_diff="".join(
            f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n"
            f"@@ -1 +1 @@\n-old = {i}\n+new = {i}  # " + "x" * 100 + "\n"
            for i, p in enumerate(files)
        ),
    )
    plan, inputs = _plans(context, allowance=6000)
    assert_that(plan.chunks).is_length(20)
    source = RepoContextSource(reader=content.get)
    requests = list(
        pack_review_groups(
            groups=plan.chunks,
            plan=replace(inputs, repo_context=source),
        ),
    )
    assert_that([p for r in requests for p in r.files]).is_equal_to(files)
    assert_that(len(requests)).is_less_than(10)
