"""Invocation-local evidence for the optional review result file."""

from __future__ import annotations

import json
import os
import re
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from uuid import uuid4

from lintro import __version__
from lintro.ai.paths import atomic_write_bytes
from lintro.ai.review.cost_cap import is_cost_cap_stop
from lintro.ai.review.error_contract import build_error_contract
from lintro.ai.review.models.review_result import ReviewResult
from lintro.ai.review.pr_budget import PR_BUDGET_REASON_PREFIX


def _attempt_id() -> str:
    """Identify a workflow attempt or a standalone invocation."""
    run = os.getenv("GITHUB_RUN_ID", "")
    attempt = os.getenv("GITHUB_RUN_ATTEMPT", "")
    if run.isdecimal() and attempt.isdecimal():
        return f"{run}:{attempt}"
    return uuid4().hex


def _now() -> str:
    """Return a UTC timestamp."""
    return datetime.now(UTC).isoformat()


@dataclass(slots=True, kw_only=True)
class ReviewAttempt:
    """Schema v1. Only controlled codes and descriptions enter the file."""

    repository: str | None
    pull_request: int | None
    posting: str
    schema: int = 1
    attempt_id: str = field(default_factory=_attempt_id)
    lintro_version: str = __version__
    started_at: str = field(default_factory=_now)
    finished_at: str | None = None
    head_sha: str | None = None
    status: str = "started"
    reason: str = "started"
    reason_text: str = "Review started."
    exit_code: int | None = None
    comment_kind: str | None = None
    comment_id: int | None = None
    comment_url: str | None = None
    posting_error: str | None = None
    notice_author: str | None = None
    notice_lookup: str | None = None

    def post_failed(self, *, error: Exception) -> None:
        """Record a publication exception without leaking its contents.

        Args:
            error: Exception raised by the poster.
        """
        uncertain = isinstance(error, HTTPError) and 500 <= error.code < 600
        self.posting = "unknown" if uncertain else "failed"
        self.posting_error = f"Publication raised {type(error).__name__}."

    def write(self, *, path: Path) -> None:
        """Replace the record in one rename.

        Args:
            path: Destination in an existing directory.
        """
        atomic_write_bytes(
            path=path,
            data=json.dumps(asdict(self)).encode(),
            mode=0o644,
        )

    def finish(self, *, code: int) -> None:
        """Finalize a normal command exit.

        Args:
            code: Unmodified CLI exit code.
        """
        self.finished_at = _now()
        self.exit_code = code
        # Uncommitted reviews identify their head as WORKTREE.
        if not re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", self.head_sha or ""):
            self.head_sha = None
        if self.status == "started":
            self.status = "no-review"
            self.reason = "command_error" if code else "no_review_requested"
            self.reason_text = "The command ended without a diff review."

    def failure(self, *, error: Exception, provider: str) -> None:
        """Use the stdout taxonomy without copying provider or command text.

        Args:
            error: Review failure.
            provider: Provider label used for classification.
        """
        detail = build_error_contract(error=error, provider=provider)["error"]
        self.reason = detail["code"] or detail["kind"]
        if is_cost_cap_stop(exc=error):
            self.reason = "budget"
        if self.reason in {"diff-too-large", "gh-diff-size-refused", "budget"}:
            self.skip(reason=self.reason)
        else:
            self.status = "no-review"
            self.reason_text = f"Review failed ({self.reason})."

    def skip(self, *, reason: str) -> None:
        """Record a short circuit.

        Args:
            reason: Stable skip code.
        """
        self.status = "skipped"
        self.reason = reason
        self.reason_text = f"Review skipped ({reason})."

    def reviewed(self, *, result: ReviewResult) -> None:
        """Distinguish a budget skip from a partially completed round.

        Args:
            result: Completed review envelope.
        """
        metadata = result.metadata
        self.head_sha = metadata.head_ref or self.head_sha
        if result.reviewed_nothing:
            self.status = "no-review"
            self.reason = "nothing_reviewed"
            self.reason_text = "No files were reviewed."
        elif (
            metadata.stopped_reason.startswith((PR_BUDGET_REASON_PREFIX, "cost cap"))
            and not metadata.chunks_reviewed
            and not metadata.files_reviewed
        ):
            self.skip(reason="budget")
        else:
            self.status = "reviewed"
            self.reason = "partial" if metadata.partial else "completed"
            self.reason_text = (
                "Review partially completed."
                if metadata.partial
                else "Review completed."
            )

    def publication(
        self,
        *,
        kind: str,
        comment_id: int | None,
        comment_url: str | None,
        status: int | None,
    ) -> None:
        """Record only a primary comment write, never a lookup or archive.

        Args:
            kind: Comment kind.
            comment_id: Acknowledged comment id, if available.
            comment_url: Browser URL from the comment response.
            status: HTTP result, absent for uncertain delivery.
        """
        self.comment_kind = kind
        if comment_id is not None:
            self.posting = "confirmed"
            self.comment_id = comment_id
            self.comment_url = comment_url
            self.posting_error = None
        elif status is not None and 400 <= status < 500:
            self.posting = "failed"
            self.posting_error = f"GitHub rejected the comment (HTTP {status})."
        else:
            self.posting = "unknown"
            self.posting_error = (
                f"GitHub delivery uncertain (HTTP {status})."
                if status
                else "GitHub did not return a usable acknowledgement."
            )


current_attempt: ContextVar[ReviewAttempt | None] = ContextVar(
    "review_attempt",
    default=None,
)
