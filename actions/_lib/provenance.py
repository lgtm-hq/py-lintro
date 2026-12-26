"""Record which Lintro an action ran, in the job summary and outputs (#3757).

Standard library only. Only validated values and fixed text are written, and a
failed write never changes a verdict.
"""

from __future__ import annotations

import contextlib
import os
import re
import sys
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Final

#: No leading zeros, and at most six digits in each component.
_PART: Final = r"(?:0|[1-9][0-9]{0,5})"
_VERSION: Final = re.compile(rf"{_PART}\.{_PART}\.{_PART}")
#: Longest prefix of captured ``--version`` output that is read.
_PROBE_CHARS: Final = 64 * 1024
_DIGEST: Final = re.compile(r"sha256:[0-9a-f]{64}")
_REF: Final = re.compile(r"[A-Za-z0-9._/-]{1,100}")
#: The image runs ``python -m lintro``, which names itself that way.
_OBSERVED: Final = re.compile(
    rf"^(?:python[0-9.]* -m )?lintro(?:, version)? ({_VERSION.pattern})\s*$",
    re.MULTILINE,
)


class Source(Enum):
    """Where the Lintro of a run came from. The set is closed."""

    MANIFEST = "action manifest"
    #: Reserved: no published action accepts a version override yet.
    OVERRIDE = "caller override"
    BARE = "preprovisioned (bare)"
    #: ``actions/review`` with ``runtime: source``.
    CHECKOUT = "source checkout"
    SKIPPED = "not run (skipped)"
    REJECTED = "rejected"


def _valid(pattern: re.Pattern[str], value: str) -> str:
    return value if pattern.fullmatch(value) else ""


def _append(env: Mapping[str, str], name: str, text: str) -> None:
    target = env.get(name)
    if target:
        with (
            contextlib.suppress(OSError),
            Path(target).open(
                "a",
                encoding="utf-8",
            ) as stream,
        ):
            stream.write(text)


def observed_version(output: str) -> str:
    """Read the version from ``lintro --version`` output.

    Args:
        output: Untrusted captured output.

    Returns:
        The version, or an empty string when the output names none.
    """
    match = _OBSERVED.search(output)
    return match.group(1) if match else ""


def probed_version(path: Path) -> str:
    """Read the version from a file of ``lintro --version`` output.

    A file, not an argument: oversized output would not fit in ``argv``.

    Args:
        path: Captured, untrusted output.

    Returns:
        The version, or an empty string when the file is missing or names none.
    """
    output = ""
    with (
        contextlib.suppress(OSError),
        path.open(encoding="utf-8", errors="replace") as stream,
    ):
        output = stream.read(_PROBE_CHARS)
    return observed_version(output)


def summarize(
    env: Mapping[str, str],
    source: Source,
    *,
    version: str = "",
    digest: str = "",
    observed: str = "",
) -> str:
    """Write one provenance line to the job summary.

    Args:
        env: Step environment; ``PROVENANCE_REF`` is the action's own ref.
        source: Where the runtime came from.
        version: Version the action expected, if it pins one.
        digest: Pinned image digest, for image runs.
        observed: Version the runtime itself reported.

    Returns:
        The effective version: the observed one, else the expected one.
    """
    pinned = _valid(_VERSION, version)
    effective = _valid(_VERSION, observed) or pinned
    parts = ["Lintro", source.value]
    if source is not Source.SKIPPED:
        parts[0] = f"Lintro {effective or '(version unknown)'}"
    ref = _valid(_REF, env.get("PROVENANCE_REF", ""))
    if source is Source.MANIFEST and ref:
        parts[1] += f" (`{ref}`)"
    if _valid(_DIGEST, digest):
        parts.append(digest)
    if pinned and effective != pinned:
        warning = f"runtime.json pins lintro {pinned}"
        parts.append(f"**warning:** {warning}")
        print(f"::warning title=Lintro version mismatch::{warning}, not {effective}.")
    _append(env, "GITHUB_STEP_SUMMARY", " · ".join(parts) + "\n\n")
    return effective


def export(
    env: Mapping[str, str],
    source: Source,
    version: str = "",
    digest: str = "",
) -> None:
    """Write the provenance step outputs.

    Args:
        env: Step environment.
        source: Where the runtime came from.
        version: Effective version; dropped unless it is one.
        digest: Pinned image digest; ``lintro-digest`` is set only for a valid one.
    """
    lines = [
        f"lintro-version={_valid(_VERSION, version)}",
        f"lintro-source={source.value}",
    ]
    if _valid(_DIGEST, digest):
        lines.append(f"lintro-digest={digest}")
    _append(env, "GITHUB_OUTPUT", "".join(f"{line}\n" for line in lines))


class Recorder:
    """Write summary and outputs together, and remember that it happened."""

    def __init__(self, env: Mapping[str, str]) -> None:
        """Keep the step environment.

        Args:
            env: Step environment.
        """
        self.env = env
        self.done = False

    def __call__(
        self,
        source: Source,
        *,
        version: str = "",
        digest: str = "",
        observed: str = "",
    ) -> None:
        """Record the run's provenance.

        Args:
            source: Where the runtime came from.
            version: Version the action expected, if it pins one.
            digest: Pinned image digest, for image runs.
            observed: Version the runtime itself reported.
        """
        effective = summarize(
            self.env,
            source,
            version=version,
            digest=digest,
            observed=observed,
        )
        export(self.env, source, effective, digest)
        self.done = True


def main(argv: list[str], env: Mapping[str, str]) -> int:
    """Record provenance for a shell step.

    Args:
        argv: Source name, then optionally the pinned version and a file holding
            the output of ``lintro --version``.
        env: Step environment.

    Returns:
        Always 0.
    """
    version, probe = [*argv[1:], "", ""][:2]
    Recorder(env)(
        Source[argv[0].upper()],
        version=version,
        observed=probed_version(Path(probe)) if probe else "",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], os.environ))
