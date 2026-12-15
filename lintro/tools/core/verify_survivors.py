"""Which pre-fix findings the verify fold may drop, and how it marks the rest.

Two rules :mod:`lintro.tools.core.verify_pass` applies once a tool's residual
was measured (#3366):

* A pre-fix finding is superseded only when the verify ``CHECK`` re-examined
  its file. A per-file check re-examined the files it was handed or reported
  on. A project-scoped check (``partitionable=False``) re-examined its whole
  project, unless its result names the units it ran over in
  ``checked_units``: clippy with ``-p`` lints only the packages of the files
  it was handed, so a finding in another package survives.
* A finding the fold keeps outlived this run's fix pass, so it is not
  auto-fixable, whatever its parser assumed. dotenv-linter, black, rustfmt,
  shfmt and ruff's format issues mark every finding fixable by default. The
  exception is a finding whose fix stage was disabled (Ruff lint findings
  under ``lint_fix=False``), named by the fix result's
  ``fix_skipped_issue_types``: nothing tried to fix it, so its flag stands.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.parsers.base_issue import BaseIssue

__all__ = ["left_unmeasured", "not_auto_fixable", "superseded_by_verify"]


def left_unmeasured(
    path: str,
    issue: BaseIssue,
    *,
    verify: ToolResult | None,
) -> bool:
    """Report whether the verify ``CHECK`` could not re-measure a finding.

    Args:
        path: Absolute path of the file the pre-fix finding names.
        issue: The pre-fix finding.
        verify: The answered verify result, or ``None`` when it did not answer.

    Returns:
        True when the check names this file and code as unmeasured, so the
        pre-fix finding stays as remaining beside the check's own findings.
    """
    code = getattr(issue, "code", None)
    return (
        verify is not None
        and bool(path)
        and isinstance(code, str)
        and (path, code) in verify.unmeasured_findings
    )


def superseded_by_verify(
    path: str,
    *,
    verified_paths: set[str],
    project_verify: ToolResult | None,
) -> bool:
    """Report whether the verify ``CHECK`` re-examined a pre-fix finding's file.

    Args:
        path: Absolute path of the file the pre-fix finding names, or an empty
            string when it names none.
        verified_paths: Files the check was handed or reported on.
        project_verify: The answered result of a project-scoped check, or
            ``None`` when the check is per-file or did not answer.

    Returns:
        True when the finding's file was re-examined, so the check's verdict
        replaces the pre-fix finding.
    """
    if path in verified_paths:
        return True
    if project_verify is None:
        return False
    units = project_verify.checked_units
    # A project check that names no units answered over its whole project:
    # rustfmt's ``cargo fmt --all`` rewrites and re-checks every crate.
    return units is None or (bool(path) and units.covers(path))


def not_auto_fixable(issue: BaseIssue, *, mutation: ToolResult) -> BaseIssue:
    """Return an issue that is not marked auto-fixable, if its fix stage ran.

    Args:
        issue: A finding that survived the fix pass.
        mutation: The tool's fix result, naming the issue classes whose fix
            stage was disabled.

    Returns:
        ``issue`` itself when it is not marked fixable or its class's fix stage
        never ran, otherwise a copy with ``fixable`` cleared. The original is
        left alone because the mutation result's detected findings may share
        it.
    """
    if not issue.fixable or type(issue) in mutation.fix_skipped_issue_types:
        return issue
    survivor = copy.copy(issue)
    survivor.fixable = False
    return survivor
