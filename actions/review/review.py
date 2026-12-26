"""Prepare and run ``lintro review`` for the public review action (#3663).

The composite action runs this file with ``/usr/bin/python3 -I -S`` from
``/bin/bash``, so neither the interpreter nor a startup hook is resolved from
the workspace. One subcommand per step. Standard library only: the refusals
must work before anything is installed.

``preflight``
    Validate every input, then verify the pull request (number, base
    repository and expected head) with the read token before anything else
    can produce a notice. Then refuse an unsupported platform, runtime or
    lane, an absent or competing provider credential, an endpoint that
    disagrees with the lane, an event whose workflow definition the pull
    request controls, a workspace that is not empty or checked out at
    ``github.workflow_sha``, and a fork.
``install``
    Resolve ``uv``, ``npm``, ``node``, ``gh`` and ``git`` to files outside the
    workspace, then install the pinned ``lintro[ai]`` and the lane's pinned
    agent CLI into ``RUNNER_TEMP`` with an installer ``HOME`` and no
    credential, and require the installed lintro to offer ``--result-file``
    and ``--expect-head-sha``.
``run``
    Verify the pull request again before the credential is bound, then run
    ``lintro review --expect-head-sha`` from an empty directory outside the
    workspace with a fresh review ``HOME`` that is always removed, an
    allowlisted environment and a deadline. On the deadline or a
    cancellation the whole process tree is stopped, including agent CLIs in
    sessions of their own.

``runtime: source`` (py-lintro's own dogfood review, #3883) is accepted only
when this action is itself the ``github.workflow_sha`` checkout. ``install``
then syncs that commit's ``uv.lock`` instead of the released pin, the caller
installs the agent CLI, and ``run`` starts that commit's
``scripts/ci/run-ai-review.sh``, which owns lane fallback, resumed state, the
lint-report wait and the lane verdicts.

A full or path review requested by comment follows the pull request head
(ruling 9 on #2795): every attempt is still bound to one head, and a head that
moves under it gets a new attempt bound to the new one.

Every subcommand records its outcome in ``state.json`` in the work directory
and exits 0; the final ``notice.py report`` step owns the verdict. A
subcommand that crashes leaves the state file unchanged, which the report
step reads as "this step did not finish".
"""

from __future__ import annotations

import argparse
import base64
import binascii
import contextlib
import ctypes
import importlib.util
import json
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess  # nosec B404 - runs uv, npm, ps and lintro with shell=False
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from types import ModuleType
from typing import IO, Any, Final
from urllib.parse import urlsplit

if tuple(map(int, platform.python_version_tuple()[:2])) < (3, 10):
    sys.exit("The review action needs Python 3.10 or later at /usr/bin/python3.")

__all__ = ["main"]

HERE: Final[Path] = Path(__file__).resolve().parent
NOTICE: Final[Path] = HERE / "notice.py"
RUNTIME_READER: Final[Path] = HERE.parent / "_lib" / "runtime.py"
PROVENANCE: Final[Path] = HERE.parent / "_lib" / "provenance.py"
LANES_MANIFEST: Final[Path] = (
    HERE.parents[1] / "scripts" / "ci" / "ai_review_lanes.json"
)
LANES_RESOLVER: Final[Path] = (
    HERE.parents[1] / "scripts" / "ci" / "resolve_review_lanes.py"
)

#: The first lintro release whose ``review`` command has ``--result-file``.
#: ``install`` also requires ``--expect-head-sha`` in the installed CLI.
MIN_LINTRO: Final[tuple[int, int, int]] = (0, 190, 0)
REQUIRED_FLAGS: Final[tuple[str, ...]] = ("--result-file", "--expect-head-sha")

#: Every variable a provider credential may arrive in. One that is set and
#: is not the declared lane's ``credential_secret`` is a competing credential.
#: A test holds this list to the lanes manifest and to action.yml, whose
#: non-credential steps blank each of these names.
CREDENTIAL_VARIABLES: Final[tuple[str, ...]] = (
    "CLAUDE_CODE_OAUTH_TOKEN",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_API_KEY",
    "ZAI_AUTH_TOKEN",
    "KIMI_API_KEY",
    "CODEX_AUTH_JSON",
    "CODEX_API_KEY",
    "OPENAI_API_KEY",
    "CURSOR_API_KEY",
)

#: Variables that route a provider call. Set to anything but the lane's own
#: value, each one is an endpoint that disagrees with the lane.
ROUTING_VARIABLES: Final[tuple[str, ...]] = (
    "ANTHROPIC_BASE_URL",
    "OPENAI_BASE_URL",
    "LINTRO_AI_API_BASE_URL",
)

#: Switches that send the claude CLI to another cloud. Truthy is a refusal.
CLOUD_SWITCHES: Final[tuple[str, ...]] = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)

#: Events whose workflow definition comes from the default or base branch,
#: never the pull request. On ``pull_request`` the workflow file is read from
#: the synthetic merge commit, so ``github.workflow_sha`` is pull request
#: code. ``workflow_dispatch`` is excluded: it runs the workflow file of any
#: branch or tag the dispatcher selects.
TRUSTED_EVENTS: Final[frozenset[str]] = frozenset(
    {"pull_request_target", "issue_comment", "workflow_run"},
)

#: npm package per provider, the executable it installs, and its pin key.
AGENT_CLIS: Final[dict[str, tuple[str, str, str]]] = {
    "anthropic": ("@anthropic-ai/claude-code", "claude", "claude"),
    "openai": ("@openai/codex", "codex", "codex"),
}

#: Executables the installers and lintro run from ``PATH``. Each must
#: resolve, through any symlink, to a file outside the workspace.
REQUIRED_TOOLS: Final[tuple[str, ...]] = ("uv", "npm", "node", "gh", "git")

#: Environment names the subprocesses inherit from the runner.
INHERITED: Final[tuple[str, ...]] = (
    "LANG",
    "LC_ALL",
    "TZ",
    "CI",
    "GITHUB_ACTIONS",
    "GITHUB_RUN_ID",
    "GITHUB_RUN_ATTEMPT",
    "GITHUB_REPOSITORY",
    "GITHUB_SERVER_URL",
    "GITHUB_API_URL",
    "GITHUB_GRAPHQL_URL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
)

#: The switches and CLI behaviour every review runs with, in both runtimes.
AGENT_SETTINGS: Final[dict[str, str]] = {
    "LINTRO_AI_ENABLED": "1",
    "LINTRO_CLI_BARE": "never",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_AUTOUPDATER": "1",
}

#: Variables the ``source`` runtime's wrapper reads from the caller's step, on
#: top of the chain's credentials. Nothing else of the step env reaches it.
SOURCE_PASSTHROUGH: Final[tuple[str, ...]] = (
    "LINTRO_REVIEW_CHAIN",
    "LINTRO_REVIEW_LANES",
    "REVIEW_REQUEST_MODE",
    "REVIEW_REQUEST_PATHS",
    "REVIEW_REQUESTER",
    "ACTIONS_RUNTIME_TOKEN",
    "ACTIONS_RESULTS_URL",
    "GITHUB_STEP_SUMMARY",
    "GITHUB_EVENT_NAME",
    "GITHUB_EVENT_PATH",
    "GITHUB_REF",
    "GITHUB_WORKSPACE",
)
SOURCE_WRAPPER: Final[str] = "scripts/ci/run-ai-review.sh"

_REPO_RE: Final = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_PR_RE: Final = re.compile(r"[1-9][0-9]{0,9}")
_SHA_RE: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_LANE_RE: Final = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_MODEL_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}")
_BUDGET_RE: Final = re.compile(r"uncapped|[0-9]{1,6}(\.[0-9]{1,4})?")
_LOGIN_RE: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?")
_PATH_RE: Final = re.compile(r"[A-Za-z0-9._/-]{1,200}")
_REF_RE: Final = re.compile(r"refs/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+")
_MAX_PATHS: Final = 20
_MAX_TIMEOUT_MINUTES: Final = 300
#: Entries the workspace scan reads before calling the layout unverifiable.
WORKSPACE_ENTRY_BUDGET: Final = 200_000
#: Bytes read from one piece of git metadata, and from ``packed-refs``.
_METADATA_LIMIT: Final = 4096
_PACKED_REFS_LIMIT: Final = 8 * 1024 * 1024
_KILL_GRACE_SECONDS: Final = 30
#: Total time a cancelled review gets to stop. The runner kills the step about
#: 10 s after the first signal, and cleanup has to fit inside that.
_CANCEL_GRACE_SECONDS: Final = 5.0
#: Part of it kept for the rest of the tree when the leader is told first.
_CANCEL_TREE_SECONDS: Final = 1.0
#: New heads a requested review follows before it is reported as overtaken.
_MAX_RETARGETS: Final = 2
_POLL_SECONDS: Final = 0.5
#: Scale of the ``timeout-minutes`` input.
SECONDS_PER_MINUTE: Final = 60
_PS: Final = "/bin/ps"
_PR_SET_CHILD_SUBREAPER: Final = 36
_SUBREAPER: dict[str, bool] = {"on": False}
_FORK: dict[str, bool] = {"fork": False}


class RefusalError(Exception):
    """The review may not run; the code becomes the ``reason`` output."""

    def __init__(self, code: str, message: str, *, notify: bool = True) -> None:
        """Record a refusal.

        Args:
            code: Stable reason code.
            message: Safe explanation naming no secret value.
            notify: Whether the target is valid enough to receive a notice.
        """
        super().__init__(message)
        self.code = code
        self.message = message
        self.notify = notify


class RuntimeRejectedError(RefusalError):
    """The pinned lintro is unusable: a bad manifest or below the floor."""

    def __init__(self, version: str, message: str) -> None:
        """Record the rejected pin.

        Args:
            version: Pinned version, empty when the manifest is invalid.
            message: Safe explanation.
        """
        super().__init__("unsupported_runtime", message)
        self.version = version


@dataclass(slots=True, kw_only=True)
class State:
    """What the steps so far established, shared through ``state.json``."""

    nonce: str
    phase: str = "preflight"
    outcome: str = "started"
    reason: str = ""
    message: str = ""
    notify: bool = False
    lane: str = ""
    credential_secret: str = ""
    returncode: int | None = None
    timeout_minutes: int = 0
    cleanup_error: bool = False
    runtime: str = "release"
    #: ``full`` or ``paths`` for a review requested by comment, else empty.
    request: str = ""
    #: The head the latest attempt is bound to.
    head_sha: str = ""
    chain_credentials: list[str] = field(default_factory=list)
    lintro_version: str = ""
    lintro_source: str = ""
    action_ref: str = ""
    pins: dict[str, str] = field(default_factory=dict)
    row: dict[str, Any] = field(default_factory=dict)

    def refuse(self, refusal: RefusalError) -> None:
        """Record a refusal, keeping notification off until verified.

        Args:
            refusal: The refusal.
        """
        no_credential = {"no_credential", "credential_invalid"}
        self.outcome = "no-credential" if refusal.code in no_credential else "refused"
        self.reason = refusal.code
        self.message = refusal.message
        self.notify = self.notify and refusal.notify
        print(f"::error title=lintro review refused::{refusal.message}")


@dataclass(frozen=True, slots=True, kw_only=True)
class Inputs:
    """Validated action inputs."""

    repository: str
    pr_number: int
    head_sha: str
    attempt_id: str
    lane: str
    model: str
    mode: str
    paths: tuple[str, ...]
    blocking: bool
    comment: bool
    max_cost_usd: str
    pr_budget_usd: str
    notice_author: str
    timeout_minutes: int
    read_token: str
    post_token: str
    runtime: str = "release"


def work_dir(env: Mapping[str, str]) -> Path:
    """Return the per-job work directory under ``RUNNER_TEMP``.

    Args:
        env: Step environment.

    Returns:
        The directory; it is created by ``preflight``.

    Raises:
        RefusalError: When ``RUNNER_TEMP`` is unset or relative.
    """
    temp = env.get("RUNNER_TEMP", "")
    if not temp or not Path(temp).is_absolute():
        raise RefusalError(
            "unsupported_runtime",
            "RUNNER_TEMP must be an absolute path.",
        )
    return Path(temp) / "lintro-review-action"


def _flag(env: Mapping[str, str], name: str) -> bool:
    value = env.get(name, "").strip().lower()
    if value not in {"true", "false"}:
        raise RefusalError("invalid_input", f"{name} must be true or false.")
    return value == "true"


def _target(env: Mapping[str, str]) -> tuple[str, int, str, str]:
    """Validate the pull request target's syntax before anything else.

    Args:
        env: Step environment.

    Returns:
        Repository, pull request number, expected head SHA and attempt ID.

    Raises:
        RefusalError: When the target is missing or foreign.
    """
    repository = env.get("INPUT_REPOSITORY", "").strip()
    number = env.get("INPUT_PR_NUMBER", "").strip()
    head = env.get("INPUT_EXPECTED_HEAD_SHA", "").strip()
    if not (_REPO_RE.fullmatch(repository) and _PR_RE.fullmatch(number)):
        raise RefusalError(
            "target_missing",
            "repository and pr-number must name one pull request.",
        )
    if not _SHA_RE.fullmatch(head):
        raise RefusalError(
            "target_missing",
            "expected-head-sha must be a full lowercase commit SHA.",
        )
    if repository.lower() != env.get("GITHUB_REPOSITORY", "").lower():
        raise RefusalError(
            "target_mismatch",
            "repository must be the repository this workflow runs in.",
        )
    attempt = (env.get("GITHUB_RUN_ID", ""), env.get("GITHUB_RUN_ATTEMPT", ""))
    if not all(part.isdecimal() for part in attempt):
        raise RefusalError(
            "unsupported_runtime",
            "GITHUB_RUN_ID and GITHUB_RUN_ATTEMPT must be set by the runner.",
        )
    return repository, int(number), head, ":".join(attempt)


def _paths(mode: str, raw: str) -> tuple[str, ...]:
    paths = tuple(line.strip() for line in raw.splitlines() if line.strip())
    if mode not in {"delta", "full", "paths"}:
        raise RefusalError("invalid_input", "mode must be delta, full or paths.")
    if (mode == "paths") != bool(paths):
        raise RefusalError(
            "invalid_input",
            "paths is required for, and only for, mode paths.",
        )
    if len(paths) > _MAX_PATHS:
        raise RefusalError(
            "invalid_input",
            f"paths takes at most {_MAX_PATHS} prefixes.",
        )
    for path in paths:
        if (
            not _PATH_RE.fullmatch(path)
            or path.startswith(("/", "-"))
            or ".." in path.split("/")
        ):
            raise RefusalError(
                "invalid_input",
                "each path is a relative prefix of letters, digits, . _ / -"
                " without `..`.",
            )
    return paths


def _optional(env: Mapping[str, str], name: str, pattern: re.Pattern[str]) -> str:
    value = env.get(name, "").strip()
    if value and not pattern.fullmatch(value):
        raise RefusalError("invalid_input", f"{name} has an invalid value.")
    return value


def read_inputs(env: Mapping[str, str]) -> Inputs:
    """Validate every input; nothing here may notify before verification.

    Args:
        env: Step environment carrying ``INPUT_*`` values.

    Returns:
        The validated inputs.

    Raises:
        RefusalError: On the first invalid input.
    """
    repository, number, head, attempt_id = _target(env)
    lane = env.get("INPUT_LANE", "").strip()
    if not _LANE_RE.fullmatch(lane):
        raise RefusalError("invalid_input", "lane must name a declared review lane.")
    mode = env.get("INPUT_MODE", "delta").strip() or "delta"
    timeout = env.get("INPUT_TIMEOUT_MINUTES", "").strip()
    if not timeout.isdecimal() or not 1 <= int(timeout) <= _MAX_TIMEOUT_MINUTES:
        raise RefusalError(
            "invalid_input",
            f"timeout-minutes must be 1 to {_MAX_TIMEOUT_MINUTES}.",
        )
    comment = _flag(env, "INPUT_COMMENT")
    post_token = env.get("INPUT_POST_TOKEN", "")
    if comment and not post_token:
        raise RefusalError(
            "invalid_input",
            "post-token is required when comment is true.",
        )
    read_token = env.get("INPUT_READ_TOKEN", "")
    if not read_token:
        raise RefusalError("invalid_input", "read-token is required.")
    runtime = env.get("INPUT_RUNTIME", "").strip() or "release"
    if runtime not in {"release", "source"}:
        raise RefusalError("invalid_input", "runtime must be release or source.")
    # The source wrapper always posts, and reads an on-request mode and paths
    # from REVIEW_REQUEST_*, so the inputs that would compete stay unset.
    if runtime == "source" and not (comment and mode == "delta"):
        raise RefusalError(
            "invalid_input",
            "runtime source needs comment true and leaves mode and paths unset.",
        )
    return Inputs(
        runtime=runtime,
        repository=repository,
        pr_number=number,
        head_sha=head,
        attempt_id=attempt_id,
        lane=lane,
        model=_optional(env, "INPUT_MODEL", _MODEL_RE),
        mode=mode,
        paths=_paths(mode, env.get("INPUT_PATHS", "")),
        blocking=_flag(env, "INPUT_BLOCKING"),
        comment=comment,
        max_cost_usd=_optional(env, "INPUT_MAX_COST_USD", _BUDGET_RE),
        pr_budget_usd=_optional(env, "INPUT_PR_BUDGET_USD", _BUDGET_RE),
        notice_author=_optional(env, "INPUT_NOTICE_AUTHOR", _LOGIN_RE),
        timeout_minutes=int(timeout),
        read_token=read_token,
        post_token=post_token,
    )


def _load(path: Path, name: str) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RefusalError("unsupported_runtime", f"cannot load {path.name}.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _notice_target(inputs: Inputs) -> Any:
    notice = _load(NOTICE, "lintro_action_notice")
    return notice.Target(
        repository=inputs.repository,
        pr_number=inputs.pr_number,
        head_sha=inputs.head_sha,
        attempt_id=inputs.attempt_id,
    )


def _pull_check(env: Mapping[str, str], inputs: Inputs) -> Any:
    """Verify the pull request with the read token, through ``notice.py``.

    The report step and the finalizer use the same verifier, so all three
    agree on what "the expected pull request" means.

    Args:
        env: Step environment.
        inputs: Validated inputs.

    Returns:
        The check: ``match`` or ``moved``, with the live head. Whether that
        head lives in a fork is checked by :func:`check_fork`.

    Raises:
        RefusalError: Without notification, when the pull request is not
            the target or cannot be verified.
    """
    notice = _load(NOTICE, "lintro_action_notice")
    try:
        api = notice.GitHub(env=env, token=inputs.read_token)
    except ValueError as error:
        raise RefusalError("unsupported_runtime", str(error), notify=False) from error
    check = notice.verify_pull(api, _notice_target(inputs))
    if check.state == "foreign":
        raise RefusalError(
            "target_mismatch",
            f"#{inputs.pr_number} is not a pull request of {inputs.repository}.",
            notify=False,
        )
    if check.state not in {"match", "moved"}:
        raise RefusalError(
            "target_unreadable",
            f"pull request #{inputs.pr_number} could not be verified.",
            notify=False,
        )
    _FORK["fork"] = bool(check.fork)
    return check


def verify(env: Mapping[str, str], inputs: Inputs) -> bool:
    """Return whether the pull request head is still the expected one.

    Args:
        env: Step environment.
        inputs: Validated inputs.

    Returns:
        True when the head is still the expected SHA, False when it moved.
    """
    return bool(_pull_check(env, inputs).state == "match")


def follow_head(env: Mapping[str, str], inputs: Inputs) -> Inputs:
    """Bind a requested review to the head as it is now (ruling 9 on #2795).

    Args:
        env: Step environment.
        inputs: Validated inputs.

    Returns:
        The inputs, bound to the live head.
    """
    check = _pull_check(env, inputs)
    if check.state == "match":
        return inputs
    print(f"The head moved; the requested review follows it to {check.head_sha}.")
    return replace(inputs, head_sha=check.head_sha)


def requested_mode(env: Mapping[str, str], inputs: Inputs) -> str:
    """Return the requested scope a head move must not drop.

    A ``delta`` request is not one: the push run of the new head is a delta.

    Args:
        env: Step environment.
        inputs: Validated inputs.

    Returns:
        ``full``, ``paths`` or empty.
    """
    notice = _load(NOTICE, "lintro_action_notice")
    mode = env.get("REVIEW_REQUEST_MODE", "")
    requested = inputs.runtime == "source" and mode in notice.REQUEST_MODES
    return mode if requested else ""


def require_head(env: Mapping[str, str], inputs: Inputs) -> None:
    """Refuse, without a notice, unless the head is still the expected one.

    Args:
        env: Step environment.
        inputs: Validated inputs.

    Raises:
        RefusalError: When the head moved or the target is not verified.
    """
    if not verify(env, inputs):
        raise RefusalError(
            "target_mismatch",
            "the pull request head is no longer expected-head-sha; a newer"
            " run reviews the new head.",
            notify=False,
        )


def check_fork() -> None:
    """Refuse a verified fork pull request while a credential is in scope.

    Raises:
        RefusalError: For a fork or a deleted head repository.
    """
    if _FORK["fork"]:
        raise RefusalError(
            "fork_pr",
            "the pull request comes from a fork (or a deleted repository);"
            " a provider credential is never used for it.",
        )


def runtime_pins() -> dict[str, str]:
    """Read the runtime manifest and require a lintro with ``--result-file``.

    Returns:
        Validated pins.

    Raises:
        RuntimeRejectedError: When the manifest is invalid or pins an older lintro.
    """
    reader = _load(RUNTIME_READER, "lintro_action_runtime")
    manifest = Path(reader.MANIFEST)
    try:
        pins: dict[str, str] = reader.validate(
            json.loads(manifest.read_text(encoding="utf-8")),
        )
    except (OSError, ValueError) as error:
        raise RuntimeRejectedError("", f"runtime.json: {error}") from error
    version = tuple(int(part) for part in pins["lintro"].split("."))
    if version < MIN_LINTRO:
        floor = ".".join(map(str, MIN_LINTRO))
        raise RuntimeRejectedError(
            pins["lintro"],
            f"runtime.json pins lintro {pins['lintro']}, which has no"
            f" --result-file; this action needs lintro {floor} or later.",
        )
    return pins


def record_provenance(
    env: Mapping[str, str],
    state: State,
    source: str,
    *,
    version: str,
    probe: Path | None = None,
) -> None:
    """Write the summary line now and keep the facts for the report step.

    Args:
        env: Step environment.
        state: Current state.
        source: Name of a ``provenance.Source`` member.
        version: Pinned version, empty when nothing pins one.
        probe: File with the installed lintro's ``--version`` output, if it ran.
    """
    provenance = _load(PROVENANCE, "lintro_action_provenance")
    member = provenance.Source[source]
    state.lintro_source = member.value
    state.lintro_version = provenance.summarize(
        {**env, "PROVENANCE_REF": state.action_ref},
        member,
        version=version,
        observed=provenance.probed_version(probe) if probe else "",
    )


def lane_row(lane: str, model: str, *, pinned_cli: bool = True) -> dict[str, Any]:
    """Resolve the declared lane with the same validator the dogfood uses.

    Args:
        lane: Declared lane id.
        model: Optional model overlay.
        pinned_cli: Whether this action installs the lane's agent CLI; a
            caller that installs its own may use any declared CLI lane.

    Returns:
        The validated row, with the overlay applied.

    Raises:
        RefusalError: For an unknown lane or a lane this action cannot run yet.
    """
    resolver = _load(LANES_RESOLVER, "lintro_action_lanes")
    try:
        resolved = resolver.resolve_chain(
            resolver.load_manifest(LANES_MANIFEST),
            selector=lane,
            model=model or None,
        )
    except (resolver.LaneError, SystemExit) as error:
        raise RefusalError("unsupported_lane", f"lane {lane!r}: {error}") from error
    row: dict[str, Any] = dict(resolved.active)
    if pinned_cli and (row["transport"] != "cli" or row["provider"] not in AGENT_CLIS):
        raise RefusalError(
            "unsupported_lane",
            f"lane {lane!r} needs the {row['provider']} agent CLI, which the"
            " runtime manifest cannot pin with a checksum yet.",
        )
    return row


def check_platform(env: Mapping[str, str]) -> None:
    """Accept Linux runners on x64 and arm64 only.

    Args:
        env: Step environment.

    Raises:
        RefusalError: On any other runner.
    """
    runner = (env.get("RUNNER_OS", ""), env.get("RUNNER_ARCH", ""))
    if runner[0] != "Linux" or runner[1] not in {"X64", "ARM64"}:
        raise RefusalError(
            "unsupported_runtime",
            f"runner {runner[0] or '?'}/{runner[1] or '?'} is not supported;"
            " use a Linux X64 or ARM64 runner.",
        )


def check_credentials(
    env: Mapping[str, str],
    row: Mapping[str, Any],
    fallbacks: tuple[str, ...] = (),
) -> str:
    """Require the lane's credential, by name, and nothing competing.

    Args:
        env: Step environment.
        row: Resolved lane row.
        fallbacks: Credential names of a declared chain's other lanes.

    Returns:
        The variable that carries the credential.

    Raises:
        RefusalError: When it is absent or another credential is in scope.
    """
    wanted = str(row["credential_secret"])
    present = sorted(name for name in CREDENTIAL_VARIABLES if env.get(name))
    competing = [name for name in present if name not in {wanted, *fallbacks}]
    if competing:
        raise RefusalError(
            "competing_credential",
            f"lane credential is {wanted}, but {', '.join(competing)} is also"
            " set; pass only the declared lane's credential.",
        )
    if wanted not in present:
        raise RefusalError(
            "no_credential",
            f"{wanted} is not set in the step environment.",
        )
    return wanted


def _same_endpoint(value: str, endpoint: str) -> bool:
    left, right = urlsplit(value.strip()), urlsplit(endpoint)
    return (left.scheme, left.netloc.lower(), left.path.rstrip("/")) == (
        right.scheme,
        right.netloc.lower(),
        right.path.rstrip("/"),
    )


def chain_credentials(env: Mapping[str, str], lane: str) -> list[str]:
    """Return the credential names of the declared chain the wrapper walks.

    Args:
        env: Step environment; ``LINTRO_REVIEW_CHAIN`` is the lane job's list.
        lane: The active lane, which must lead the chain.

    Returns:
        One credential variable per chain entry, resolved from the manifest.

    Raises:
        RefusalError: When the chain is missing, malformed or names another
            first lane.
    """
    try:
        chain = json.loads(env.get("LINTRO_REVIEW_CHAIN", ""))
    except ValueError:
        chain = None
    if (
        not isinstance(chain, list)
        or chain[:1] != [lane]
        or not all(isinstance(item, str) and _LANE_RE.fullmatch(item) for item in chain)
    ):
        raise RefusalError(
            "invalid_input",
            "runtime source needs LINTRO_REVIEW_CHAIN: a JSON list led by lane.",
        )
    return [
        str(lane_row(item, "", pinned_cli=False)["credential_secret"]) for item in chain
    ]


def source_root(env: Mapping[str, str]) -> Path:
    """Return this action's repository, only as the trusted checkout.

    The ``source`` runtime runs code from the tree the action came from, so
    that tree must be a checkout of ``github.workflow_sha`` in the workspace
    (``uses: ./actions/review``). A downloaded action has no ``.git`` and is
    refused.

    Args:
        env: Step environment.

    Returns:
        The repository root.

    Raises:
        RefusalError: For any other origin of the action.
    """
    root = HERE.parents[1]
    trusted = env.get("GITHUB_WORKFLOW_SHA", "")
    if (
        not root.is_relative_to(_workspace(env))
        or not _SHA_RE.fullmatch(trusted)
        or read_head(root / ".git") != trusted
    ):
        raise RefusalError(
            "unsupported_runtime",
            "runtime source needs `uses: ./actions/review` from a checkout of"
            " github.workflow_sha.",
        )
    return root


def check_endpoint(env: Mapping[str, str], row: Mapping[str, Any]) -> None:
    """Refuse anything in scope that would send the call somewhere else.

    Args:
        env: Step environment.
        row: Resolved lane row.

    Raises:
        RefusalError: On a disagreeing base URL, provider or cloud switch.
    """
    endpoint = str(row["endpoint"])
    for name in ROUTING_VARIABLES:
        value = env.get(name, "")
        if value and not _same_endpoint(value, endpoint):
            raise RefusalError(
                "endpoint_mismatch",
                f"{name} disagrees with the lane endpoint {endpoint}.",
            )
    provider = env.get("LINTRO_AI_PROVIDER", "")
    if provider and provider != row["provider"]:
        raise RefusalError(
            "endpoint_mismatch",
            f"LINTRO_AI_PROVIDER={provider} disagrees with the lane provider.",
        )
    for name in CLOUD_SWITCHES:
        if env.get(name, "").strip().lower() not in {"", "0", "false"}:
            raise RefusalError(
                "endpoint_mismatch",
                f"{name} routes the agent CLI away from {endpoint}.",
            )


def check_event(env: Mapping[str, str]) -> None:
    """Require an event whose workflow file is not pull request code.

    Args:
        env: Step environment.

    Raises:
        RefusalError: On ``pull_request``, ``workflow_dispatch`` and every
            other event not listed.
    """
    event = env.get("GITHUB_EVENT_NAME", "")
    if event not in TRUSTED_EVENTS:
        raise RefusalError(
            "untrusted_event",
            f"event {event or '?'} can take its workflow from code the pull"
            " request or the dispatcher controls; run the credentialed review"
            f" on {', '.join(sorted(TRUSTED_EVENTS))}.",
        )


def _read_small(path: Path, limit: int = _METADATA_LIMIT) -> str | None:
    """Read one bounded piece of git metadata, never through a symlink.

    Args:
        path: Metadata file.
        limit: Largest size accepted.

    Returns:
        The text, or None when it is a symlink, missing, too large or binary.
    """
    if path.is_symlink() or not path.is_file():
        return None
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        return None
    if len(data) > limit:
        return None
    try:
        return data.decode("ascii")
    except UnicodeDecodeError:
        return None


def _gitdir(dotgit: Path) -> Path | None:
    if dotgit.is_symlink():
        return None
    if dotgit.is_dir():
        return dotgit
    text = (_read_small(dotgit) or "").strip()
    if not text.startswith("gitdir: "):
        return None
    target = (dotgit.parent / text.removeprefix("gitdir: ")).resolve()
    return target if target.is_dir() and (target / "HEAD").is_file() else None


def _common_dir(gitdir: Path) -> Path | None:
    if not (gitdir / "commondir").exists():
        return gitdir
    relative = (_read_small(gitdir / "commondir") or "").strip()
    common = (gitdir / relative).resolve() if relative else None
    return common if common is not None and common.is_dir() else None


def read_head(dotgit: Path) -> str | None:
    """Resolve ``HEAD`` by reading bounded files; nothing is run or followed.

    Args:
        dotgit: A ``.git`` directory or ``gitdir:`` file.

    Returns:
        The commit SHA, or None when it cannot be determined safely.
    """
    gitdir = _gitdir(dotgit)
    common = _common_dir(gitdir) if gitdir is not None else None
    head = (_read_small(gitdir / "HEAD") or "").strip() if gitdir else ""
    if common is None or not head:
        return None
    if _SHA_RE.fullmatch(head):
        return head
    ref = head.removeprefix("ref: ")
    if ref == head or not _REF_RE.fullmatch(ref) or ".." in ref.split("/"):
        return None
    loose = common / ref
    if loose.exists() or loose.is_symlink():
        value = (_read_small(loose) or "").strip()
        return value if _SHA_RE.fullmatch(value) else None
    packed = _read_small(common / "packed-refs", _PACKED_REFS_LIMIT) or ""
    for line in packed.splitlines():
        parts = line.split(" ")
        if parts[-1] == ref and _SHA_RE.fullmatch(parts[0]):
            return parts[0]
    return None


def find_checkouts(workspace: Path) -> list[Path]:
    """List every ``.git`` entry in the workspace, refusing what it cannot see.

    The whole tree is walked, ``node_modules`` included; symlinked
    directories are refused rather than followed or skipped, and so are
    unreadable directories and a tree too large to scan.

    Args:
        workspace: ``GITHUB_WORKSPACE``.

    Returns:
        Every ``.git`` directory or file.

    Raises:
        RefusalError: When part of the workspace cannot be verified.
    """
    found: list[Path] = []
    errors: list[OSError] = []
    seen = 0
    walk = os.walk(workspace, onerror=errors.append, followlinks=False)
    for root, dirs, files in walk:
        if errors:
            break
        seen += len(dirs) + len(files)
        if seen > WORKSPACE_ENTRY_BUDGET:
            raise RefusalError(
                "workspace_checkout",
                f"the workspace has more than {WORKSPACE_ENTRY_BUDGET} entries;"
                " keep it empty or a plain checkout of github.workflow_sha.",
            )
        for name in list(dirs):
            path = Path(root) / name
            if path.is_symlink():
                where = path.relative_to(workspace).as_posix()
                raise RefusalError(
                    "workspace_checkout",
                    f"./{where} is a symlinked directory this action cannot" " verify.",
                )
            if name == ".git":
                found.append(path)
                dirs.remove(name)
        found.extend(Path(root) / name for name in files if name == ".git")
    if errors:
        raise RefusalError(
            "workspace_checkout",
            f"the workspace could not be scanned ({type(errors[0]).__name__});"
            " with a provider credential in scope it must be verifiable.",
        )
    return sorted(found)


def check_workspace(env: Mapping[str, str]) -> None:
    """Accept only an empty workspace or one checked out at workflow_sha.

    A ``pull_request`` checkout is the synthetic merge commit: it is neither
    the head SHA nor ``github.workflow_sha``, and it contains pull request
    code, so comparing against the head alone would let it through. A
    matching HEAD cannot attest the working files, which is why the review
    itself never reads the workspace.

    Args:
        env: Step environment.

    Raises:
        RefusalError: For any other checkout, or one whose HEAD cannot be read.
    """
    workspace = env.get("GITHUB_WORKSPACE", "")
    trusted = env.get("GITHUB_WORKFLOW_SHA", "")
    if not workspace or not Path(workspace).is_absolute():
        raise RefusalError("unsupported_runtime", "GITHUB_WORKSPACE must be set.")
    root = Path(workspace).resolve()
    for dotgit in find_checkouts(root):
        head = read_head(dotgit)
        where = dotgit.parent.relative_to(root).as_posix()
        if head is None:
            raise RefusalError(
                "workspace_checkout",
                f"the checkout at ./{where} has a HEAD this action cannot read.",
            )
        if not _SHA_RE.fullmatch(trusted) or head != trusted:
            raise RefusalError(
                "workspace_checkout",
                f"the checkout at ./{where} is at {head[:12]}, not"
                f" github.workflow_sha {trusted[:12] or '?'}; with a provider"
                " credential in scope the workspace must be empty or at"
                " github.workflow_sha.",
            )
    if work_dir(env).resolve().is_relative_to(root):
        raise RefusalError(
            "unsupported_runtime",
            "RUNNER_TEMP is inside the workspace.",
        )


def write_state(path: Path, state: State) -> None:
    """Replace the state file in one rename.

    Args:
        path: Work directory.
        state: Current state.
    """
    temporary = path / "state.json.tmp"
    temporary.write_text(json.dumps(asdict(state)), encoding="utf-8")
    temporary.replace(path / "state.json")


def read_state(path: Path, nonce: str) -> State | None:
    """Load this invocation's state, ignoring any other invocation's.

    Args:
        path: Work directory.
        nonce: The value preflight printed for this invocation.

    Returns:
        The state, or None when it is missing or belongs elsewhere.
    """
    try:
        data = json.loads((path / "state.json").read_text(encoding="utf-8"))
        state = State(**data)
    except (OSError, ValueError, TypeError):
        return None
    if not nonce or not secrets.compare_digest(state.nonce, nonce):
        return None
    return state


def write_outputs(env: Mapping[str, str], values: Mapping[str, str]) -> None:
    """Append single-line step outputs.

    Args:
        env: Step environment.
        values: Output names and values.
    """
    target = env.get("GITHUB_OUTPUT")
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    if target:
        with Path(target).open("a", encoding="utf-8") as handle:
            handle.write(lines)
    else:
        sys.stdout.write(lines)


def _checks(env: Mapping[str, str], inputs: Inputs, state: State) -> None:
    check_platform(env)
    state.pins = runtime_pins()
    state.runtime = inputs.runtime
    source = inputs.runtime == "source"
    state.row = lane_row(inputs.lane, inputs.model, pinned_cli=not source)
    state.lane = inputs.lane
    state.credential_secret = str(state.row["credential_secret"])
    if source:
        state.chain_credentials = chain_credentials(env, inputs.lane)
    check_credentials(env, state.row, tuple(state.chain_credentials))
    check_endpoint(env, state.row)
    check_event(env)
    check_workspace(env)
    if source:
        source_root(env)
    check_fork()


def preflight(env: Mapping[str, str]) -> int:
    """Verify the target, then refuse an unsafe setup, before any install.

    Args:
        env: Step environment.

    Returns:
        Always 0; the outcome is in the state file and the ``ok`` output.
    """
    directory = work_dir(env)
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(mode=0o700, parents=True)
    # Read in the first step: a later nested action can change the context.
    state = State(
        nonce=secrets.token_hex(16),
        action_ref=env.get("PROVENANCE_REF", ""),
    )
    write_outputs(
        env,
        {"nonce": state.nonce, "result-path": str(directory / "result.json")},
    )
    try:
        inputs = read_inputs(env)
        state.timeout_minutes = inputs.timeout_minutes
        state.request = requested_mode(env, inputs)
        if state.request:
            inputs = follow_head(env, inputs)
        else:
            require_head(env, inputs)
        state.head_sha = inputs.head_sha
        # From here on the target is verified, so a refusal may notify.
        state.notify = inputs.comment
        _checks(env, inputs, state)
    except RefusalError as refusal:
        state.refuse(refusal)
        if isinstance(refusal, RuntimeRejectedError):
            record_provenance(env, state, "REJECTED", version=refusal.version)
        write_state(directory, state)
        write_outputs(env, {"ok": "false"})
        return 0
    state.outcome = "ok"
    write_state(directory, state)
    print(f"Preflight passed: lane {state.lane}, lintro {state.pins['lintro']}.")
    write_outputs(env, {"ok": "true", "uv-version": state.pins["uv"]})
    return 0


def _workspace(env: Mapping[str, str]) -> Path:
    return Path(env.get("GITHUB_WORKSPACE") or "/nonexistent").resolve()


def workspace_free_path(env: Mapping[str, str]) -> str:
    """Return ``PATH`` without entries that resolve into the workspace.

    Args:
        env: Step environment.

    Returns:
        The filtered search path; relative entries are dropped too.
    """
    workspace = _workspace(env)
    kept: list[str] = []
    for entry in env.get("PATH", "").split(os.pathsep):
        if not entry or not Path(entry).is_absolute():
            continue
        if Path(entry).resolve().is_relative_to(workspace):
            print(f"Dropping workspace entry {entry} from PATH.")
            continue
        kept.append(entry)
    return os.pathsep.join(kept)


def trusted_tools(env: Mapping[str, str], search: str) -> dict[str, Path]:
    """Resolve each required tool to a real file outside the workspace.

    A directory outside the workspace can still hold a symlink back into
    it, so the resolved file is checked, not only the ``PATH`` entry.

    Args:
        env: Step environment.
        search: The filtered ``PATH``.

    Returns:
        Tool name to resolved path.

    Raises:
        RefusalError: When a tool is missing or resolves into the workspace.
    """
    workspace = _workspace(env)
    tools: dict[str, Path] = {}
    for tool in REQUIRED_TOOLS:
        found = shutil.which(tool, path=search)
        if found is None:
            raise RefusalError(
                "install_failed",
                f"{tool} is not on PATH outside the workspace.",
            )
        real = Path(found).resolve()
        if real.is_relative_to(workspace):
            raise RefusalError(
                "workspace_tool",
                f"{tool} at {found} resolves into the workspace.",
            )
        tools[tool] = real
    return tools


def base_env(env: Mapping[str, str], home: Path, front: list[Path]) -> dict[str, str]:
    """Build an allowlisted environment for a subprocess.

    Args:
        env: Step environment.
        home: The ``HOME`` this subprocess gets.
        front: Directories searched before the filtered ``PATH``.

    Returns:
        Environment with no credential and no caller configuration.
    """
    child = {name: env[name] for name in INHERITED if env.get(name)}
    child["HOME"] = str(home)
    child["TMPDIR"] = str(home / "tmp")
    child["PATH"] = os.pathsep.join(
        [*(str(path) for path in front), workspace_free_path(env)],
    )
    return child


def spawn(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    stdout: IO[bytes] | None = None,
    session: bool = False,
    label: str = "",
) -> subprocess.Popen[bytes]:
    """Start one child; the only process launch in this file.

    The argument vector is never logged: it is built from inputs, and a log
    line is no place to decide which of them is safe to print. Callers pass
    a fixed label instead.

    Args:
        argv: Program, resolved by the caller, and arguments.
        cwd: Working directory under the work directory.
        env: Allowlisted environment.
        stdout: Where standard output goes; inherited when None.
        session: Start a new session, so the deadline can stop its tree.
        label: Fixed description to log; nothing is logged when empty.

    Returns:
        The running process.
    """
    if label:
        print(f"Running {label}.", flush=True)
    return subprocess.Popen(  # nosec B603 - fixed argv built here, shell=False
        argv,
        cwd=cwd,
        env=env,
        stdout=stdout,
        start_new_session=session,
    )


def _run_checked(
    command: list[str],
    *,
    label: str,
    cwd: Path,
    env: dict[str, str],
    output: Path | None = None,
) -> None:
    try:
        if output is None:
            returncode = spawn(command, cwd=cwd, env=env, label=label).wait()
        else:
            with output.open("wb") as handle:
                returncode = spawn(
                    command,
                    cwd=cwd,
                    env=env,
                    stdout=handle,
                    label=label,
                ).wait()
    except OSError as error:
        msg = f"{label} could not start ({type(error).__name__})."
        raise RefusalError("install_failed", msg) from error
    if returncode != 0:
        msg = f"{label} exited {returncode}."
        raise RefusalError("install_failed", msg)


def _fresh(path: Path) -> Path:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(mode=0o700, parents=True)
    (path / "tmp").mkdir(mode=0o700)
    return path


def _sync_source(
    directory: Path,
    root: Path,
    child: dict[str, str],
    uv: Path,
) -> None:
    """Sync the trusted checkout's locked environment outside the workspace.

    Args:
        directory: Work directory.
        root: The ``github.workflow_sha`` checkout.
        child: Allowlisted installer environment.
        uv: Trusted ``uv``.
    """
    _run_checked(
        [str(uv), "sync", "--frozen", "--extra", "ai", "--project", str(root)],
        label="uv sync",
        cwd=directory / "install",
        env={**child, "UV_PROJECT_ENVIRONMENT": str(directory / "venv")},
    )


def _probe_version(
    env: Mapping[str, str],
    directory: Path,
    state: State,
    lintro: Path,
    child: dict[str, str],
    *,
    source: str,
    version: str = "",
) -> None:
    """Smoke-test the installed lintro and record which one it is.

    Args:
        env: Step environment, for the provenance record.
        directory: Work directory.
        state: Current state.
        lintro: The installed executable.
        child: Allowlisted installer environment.
        source: Name of a ``provenance.Source`` member.
        version: Pinned version, empty when nothing pins one.
    """
    version_text = directory / "lintro-version.txt"
    probe: Path | None = None
    try:
        _run_checked(
            [str(lintro), "--version"],
            label="lintro --version",
            cwd=directory / "install",
            env=child,
            output=version_text,
        )
        probe = version_text
    finally:
        # Lintro is installed: no later failure may report it as not run.
        record_provenance(env, state, source, version=version, probe=probe)
        write_state(directory, state)


def _install_tools(
    env: Mapping[str, str],
    directory: Path,
    state: State,
    child: dict[str, str],
    tools: dict[str, Path],
) -> None:
    """Install, smoke-test and capability-check both pinned tools.

    Args:
        env: Step environment, for the provenance record.
        directory: Work directory.
        state: Current state, with pins and lane row.
        child: Allowlisted installer environment.
        tools: Trusted tool paths.
    """
    installer_cwd = directory / "install"
    installer_cwd.mkdir(mode=0o700, exist_ok=True)
    (installer_cwd / "npmrc").write_text("", encoding="utf-8")
    if state.runtime == "source":
        _sync_source(directory, source_root(child), child, tools["uv"])
        lintro = directory / "venv" / "bin" / "lintro"
        # The checkout's own lintro: the manifest pins nothing it must match.
        _probe_version(env, directory, state, lintro, child, source="CHECKOUT")
        _check_flags(directory, lintro, state, child)
        return
    package, binary, pin_key = AGENT_CLIS[str(state.row["provider"])]
    _run_checked(
        [
            str(tools["uv"]),
            "tool",
            "install",
            "--no-config",
            "--python",
            ">=3.11",
            f"lintro[ai]=={state.pins['lintro']}",
        ],
        label="uv",
        cwd=installer_cwd,
        env=child,
    )
    _probe_version(
        env,
        directory,
        state,
        directory / "bin" / "lintro",
        child,
        source="MANIFEST",
        version=state.pins["lintro"],
    )
    _run_checked(
        [
            str(tools["npm"]),
            "install",
            "--prefix",
            str(directory / "cli"),
            "--no-fund",
            "--no-audit",
            "--no-save",
            "--no-package-lock",
            f"{package}@{state.pins[pin_key]}",
        ],
        label="npm",
        cwd=installer_cwd,
        env=child,
    )
    _run_checked(
        [str(cli_binary(directory, binary)), "--version"],
        label="agent CLI --version",
        cwd=installer_cwd,
        env=child,
    )
    _check_flags(directory, directory / "bin" / "lintro", state, child)


def _check_flags(
    directory: Path,
    lintro: Path,
    state: State,
    child: dict[str, str],
) -> None:
    """Require the flags the action uses from the installed lintro.

    Args:
        directory: Work directory.
        lintro: The installed executable.
        state: Current state, with pins.
        child: Allowlisted installer environment.

    Raises:
        RefusalError: When lintro lacks a needed flag.
    """
    installer_cwd = directory / "install"
    help_text = directory / "review-help.txt"
    _run_checked(
        [str(lintro), "review", "--help"],
        label="lintro review --help",
        cwd=installer_cwd,
        env=child,
        output=help_text,
    )
    offered = help_text.read_text(encoding="utf-8", errors="replace")
    missing = [flag for flag in REQUIRED_FLAGS if flag not in offered]
    if missing:
        raise RefusalError(
            "install_failed",
            f"lintro {state.pins['lintro']} has no {', '.join(missing)}.",
        )


def install(env: Mapping[str, str]) -> int:
    """Install pinned lintro[ai] and the lane's agent CLI, credential-free.

    Args:
        env: Step environment.

    Returns:
        Always 0; the outcome is in the state file and the ``ok`` output.
    """
    directory = work_dir(env)
    state = read_state(directory, env.get("PREFLIGHT_NONCE", ""))
    if state is None or state.outcome != "ok":
        write_outputs(env, {"ok": "false"})
        return 0
    state.phase = "install"
    write_state(directory, state)
    home = _fresh(directory / "install-home")
    child = base_env(env, home, [directory / "bin"])
    child.update(
        UV_TOOL_DIR=str(directory / "tools"),
        UV_TOOL_BIN_DIR=str(directory / "bin"),
        UV_CACHE_DIR=str(directory / "cache" / "uv"),
        UV_PYTHON_INSTALL_DIR=str(directory / "python"),
        NPM_CONFIG_USERCONFIG=str(directory / "install" / "npmrc"),
        NPM_CONFIG_CACHE=str(directory / "cache" / "npm"),
    )
    if state.runtime == "source":
        # source_root() reads these to re-verify the checkout.
        child.update(
            GITHUB_WORKSPACE=env.get("GITHUB_WORKSPACE", ""),
            GITHUB_WORKFLOW_SHA=env.get("GITHUB_WORKFLOW_SHA", ""),
        )
    try:
        tools = trusted_tools(env, child["PATH"])
        _install_tools(env, directory, state, child, tools)
    except RefusalError as refusal:
        if refusal.code == "install_failed":
            state.outcome = "install-failed"
            state.reason = refusal.code
            state.message = refusal.message
            print(f"::error title=lintro review install failed::{refusal.message}")
        else:
            state.refuse(refusal)
        write_state(directory, state)
        write_outputs(env, {"ok": "false"})
        return 0
    state.outcome = "installed"
    write_state(directory, state)
    write_outputs(env, {"ok": "true"})
    return 0


def cli_binary(directory: Path, binary: str) -> Path:
    """Return the agent CLI the install step put under the work directory.

    Args:
        directory: Work directory.
        binary: Executable name.

    Returns:
        Its path.
    """
    return directory / "cli" / "node_modules" / ".bin" / binary


def review_argv(directory: Path, inputs: Inputs, row: Mapping[str, Any]) -> list[str]:
    """Build the ``lintro review`` command line.

    Args:
        directory: Work directory.
        inputs: Validated inputs.
        row: Resolved lane row.

    Returns:
        The argument vector.
    """
    argv = [
        str(directory / "bin" / "lintro"),
        "review",
        "--pr",
        str(inputs.pr_number),
        "--repo",
        inputs.repository,
        "--expect-head-sha",
        inputs.head_sha,
        "--result-file",
        str(directory / "result.json"),
        "--output",
        "json",
        "--provider",
        str(row["provider"]),
        "--transport",
        "cli",
        "--model",
        str(row["model"]),
    ]
    if inputs.comment:
        argv.append("--post")
    if inputs.mode == "full":
        argv.append("--full")
    for path in inputs.paths:
        argv.extend(["--path", path])
    if inputs.max_cost_usd:
        argv.extend(["--max-cost-usd", inputs.max_cost_usd])
    return argv


def _bind_credential(
    env: Mapping[str, str],
    child: dict[str, str],
    row: Mapping[str, Any],
    home: Path,
) -> None:
    value = env.get(str(row["credential_secret"]), "")
    if row["credential_form"] == "env":
        child[str(row["credential_env"])] = value
        return
    try:
        session = json.loads(base64.b64decode(value, validate=True))
    except (binascii.Error, ValueError) as error:
        raise RefusalError(
            "credential_invalid",
            f"{row['credential_secret']} is not a base64 JSON session.",
        ) from error
    if not isinstance(session, dict):
        raise RefusalError(
            "credential_invalid",
            f"{row['credential_secret']} is not a base64 JSON session.",
        )
    target = home / str(row["credential_file"]).removeprefix("$HOME/")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(session, handle)


def review_env(
    env: Mapping[str, str],
    inputs: Inputs,
    row: Mapping[str, Any],
    directory: Path,
    home: Path,
) -> dict[str, str]:
    """Build the review subprocess environment from an allowlist.

    Args:
        env: Step environment.
        inputs: Validated inputs.
        row: Resolved lane row.
        directory: Work directory.
        home: The fresh review ``HOME``, which receives a file-form session.

    Returns:
        The environment: one credential, the lane's routing, two tokens.
    """
    binary = AGENT_CLIS[str(row["provider"])][1]
    child = base_env(
        env,
        home,
        [directory / "bin", cli_binary(directory, binary).parent],
    )
    _bind_credential(env, child, row, home)
    if not row["first_party"] and row["base_url_env"]:
        child[str(row["base_url_env"])] = str(row["endpoint"])
    child.update(AGENT_SETTINGS, GH_TOKEN=inputs.read_token)
    if inputs.comment:
        child["GITHUB_TOKEN"] = inputs.post_token
    if inputs.notice_author:
        child["LINTRO_NOTICE_AUTHOR"] = inputs.notice_author
    if inputs.pr_budget_usd:
        child["LINTRO_AI_REVIEW_PR_BUDGET_USD"] = inputs.pr_budget_usd
    return child


def source_env(
    env: Mapping[str, str],
    inputs: Inputs,
    state: State,
    directory: Path,
    home: Path,
) -> dict[str, str]:
    """Build the ``source`` runtime wrapper's environment from an allowlist.

    The wrapper binds one chain credential per attempt, so it receives them
    under their secret names, and nothing else it does not read.

    Args:
        env: Step environment.
        inputs: Validated inputs.
        state: Current state, with the chain's credential names.
        directory: Work directory.
        home: The fresh review ``HOME``.

    Returns:
        The environment.
    """
    child = base_env(env, home, [directory / "venv" / "bin"])
    for name in (*SOURCE_PASSTHROUGH, *state.chain_credentials):
        if env.get(name):
            child[name] = env[name]
    child.update(
        AGENT_SETTINGS,
        GH_TOKEN=inputs.read_token,
        GITHUB_TOKEN=inputs.post_token,
        PR_NUMBER=str(inputs.pr_number),
        LINTRO_REVIEW_RESULT_FILE=str(directory / "result.json"),
        LINTRO_REVIEW_HEAD_SHA=inputs.head_sha,
        UV_PROJECT_ENVIRONMENT=str(directory / "venv"),
        UV_CACHE_DIR=str(directory / "cache" / "uv"),
        UV_NO_SYNC="1",
        UV_FROZEN="1",
    )
    if inputs.notice_author:
        child["LINTRO_NOTICE_AUTHOR"] = inputs.notice_author
    if inputs.max_cost_usd:
        child["LINTRO_AI_MAX_COST_USD"] = inputs.max_cost_usd
    if inputs.pr_budget_usd:
        child["LINTRO_AI_REVIEW_PR_BUDGET_USD"] = inputs.pr_budget_usd
    return child


def _process_table(directory: Path) -> dict[int, tuple[int, int]]:
    """Read every process's parent and group from ``ps``.

    Args:
        directory: Work directory, for the listing file.

    Returns:
        pid to ``(ppid, pgid)``; empty when ``ps`` is unavailable.
    """
    listing = directory / "ps.txt"
    try:
        with listing.open("wb") as handle:
            spawn(
                [_PS, "-A", "-o", "pid=", "-o", "ppid=", "-o", "pgid="],
                cwd=directory,
                env={"PATH": "/usr/bin:/bin"},
                stdout=handle,
            ).wait()
        rows = listing.read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return {}
    table: dict[int, tuple[int, int]] = {}
    for row in rows:
        parts = row.split()
        if len(parts) == len(("pid", "ppid", "pgid")) and all(
            part.isdecimal() for part in parts
        ):
            table[int(parts[0])] = (int(parts[1]), int(parts[2]))
    return table


def process_tree(directory: Path, roots: set[int]) -> dict[int, int]:
    """Return *roots* and all their descendants, with each one's group.

    Args:
        directory: Work directory.
        roots: Process IDs whose trees are wanted.

    Returns:
        pid to pgid for every living member.
    """
    table = _process_table(directory)
    tree = {pid: table[pid][1] for pid in roots if pid in table}
    frontier = set(tree)
    while frontier:
        frontier = {
            pid
            for pid, (parent, _) in table.items()
            if parent in frontier and pid not in tree
        }
        tree.update({pid: table[pid][1] for pid in frontier})
    return tree


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _reap() -> None:
    """Collect exited children this process adopted as a subreaper."""
    if not _SUBREAPER["on"]:
        return
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def _signal_tree(tree: Mapping[int, int], number: int) -> None:
    own = {os.getpid(), os.getpgid(0)}
    for pgid in set(tree.values()) - own:
        try:
            os.killpg(pgid, number)
        except (ProcessLookupError, PermissionError):
            continue
    for pid in set(tree) - own:
        try:
            os.kill(pid, number)
        except (ProcessLookupError, PermissionError):
            continue


def _await(
    done: Callable[[], bool],
    grace: float,
    cancelled: list[float],
    budget: float,
) -> None:
    """Wait for *done*, for at most *grace*, or less once cancelled.

    Args:
        done: Whether there is nothing left to wait for.
        grace: Seconds to wait when nobody cancels.
        cancelled: When each cancellation signal arrived; may grow meanwhile.
        budget: Seconds after the first signal at which the wait ends.
    """
    deadline = time.monotonic() + grace
    while not done():
        if cancelled:
            deadline = min(deadline, cancelled[0] + budget)
        if time.monotonic() >= deadline:
            return
        time.sleep(0.05)


def stop_tree(
    process: subprocess.Popen[bytes],
    directory: Path,
    grace: float | None = None,
    *,
    leader_first: bool = False,
    cancelled: list[float] | None = None,
) -> None:
    """Stop the review and every descendant, whatever session it is in.

    The tree is read while the leader still lives, because an orphan's
    parent link is lost once the leader exits. Everything gets TERM; whatever
    is still alive after the grace period gets KILL, by process and by group,
    even when the leader has already exited. A cancellation, before or during
    the wait, cuts the whole stop to ``_CANCEL_GRACE_SECONDS``.

    Args:
        process: The review process.
        directory: Work directory.
        grace: Seconds between TERM and KILL.
        leader_first: TERM only the leader first and let it shut its children
            down. The source wrapper forwards TERM to lintro but not to the
            agent CLI, so that lintro can still persist the partial round.
        cancelled: When each cancellation signal arrived.
    """
    wait = _KILL_GRACE_SECONDS if grace is None else grace
    signals = [] if cancelled is None else cancelled
    tree = process_tree(directory, {process.pid})
    tree.setdefault(process.pid, process.pid)

    def leader_gone() -> bool:
        return process.poll() is not None

    def tree_gone() -> bool:
        if not leader_gone():
            return False
        _reap()
        return not any(_alive(pid) for pid in tree if pid != process.pid)

    if leader_first:
        process.terminate()
        budget = _CANCEL_GRACE_SECONDS - _CANCEL_TREE_SECONDS
        _await(leader_gone, wait, signals, budget)
    _signal_tree(tree, signal.SIGTERM)
    _await(tree_gone, wait, signals, _CANCEL_GRACE_SECONDS)
    survivors = {pid: pgid for pid, pgid in tree.items() if _alive(pid)}
    if _SUBREAPER["on"]:
        survivors.update(process_tree(directory, {os.getpid()}))
        survivors.pop(os.getpid(), None)
    if survivors:
        _signal_tree(survivors, signal.SIGKILL)
    if process.poll() is None:
        process.kill()
    process.wait()
    _reap()


def supervise(
    process: subprocess.Popen[bytes],
    directory: Path,
    seconds: float,
    *,
    leader_first: bool = False,
) -> str:
    """Wait for the review under a deadline, honouring cancellation.

    Args:
        process: The review process, leader of its own session.
        directory: Work directory.
        seconds: Deadline.
        leader_first: Passed to :func:`stop_tree`.

    Returns:
        ``finished``, ``timeout`` or ``cancelled``.
    """
    cancelled: list[float] = []
    previous = {
        sig: signal.signal(sig, lambda *_: cancelled.append(time.monotonic()))
        for sig in (signal.SIGTERM, signal.SIGINT)
    }
    deadline = time.monotonic() + seconds
    try:
        while True:
            try:
                process.wait(timeout=_POLL_SECONDS)
            except subprocess.TimeoutExpired:
                if cancelled or time.monotonic() >= deadline:
                    stop_tree(
                        process,
                        directory,
                        leader_first=leader_first,
                        cancelled=cancelled,
                    )
                    return "cancelled" if cancelled else "timeout"
                continue
            if _SUBREAPER["on"]:
                # Orphaned agent CLIs were re-parented to this step.
                stray = process_tree(directory, {os.getpid()})
                stray.pop(os.getpid(), None)
                _signal_tree(stray, signal.SIGKILL)
                _reap()
            # A signal seen in this same tick must not start another attempt.
            return "cancelled" if cancelled else "finished"
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def become_subreaper() -> bool:
    """Adopt orphaned descendants on Linux, so none escapes supervision.

    Returns:
        Whether the kernel accepted it.
    """
    if platform.system() != "Linux":
        return False
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        accepted = libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False
    _SUBREAPER["on"] = bool(accepted)
    return bool(accepted)


def remove_home(home: Path, state: State) -> None:
    """Remove the review ``HOME`` and say so loudly if it stays.

    Args:
        home: The fresh review home.
        state: Current state, which records a failed removal.
    """
    problem = ""
    try:
        shutil.rmtree(home)
    except FileNotFoundError:
        problem = ""
    except OSError as error:
        problem = type(error).__name__
    if home.exists():
        problem = problem or "still present"
    if problem:
        state.cleanup_error = True
        print(f"::error title=lintro review::Could not remove {home} ({problem}).")


def _launch(
    state: State,
    directory: Path,
    inputs: Inputs,
    child: dict[str, str],
    workspace: Path,
    seconds: float,
) -> None:
    source = state.runtime == "source"
    if source:
        # The wrapper runs from the trusted checkout, as it needs its git
        # repository; preflight verified that checkout is github.workflow_sha.
        cwd = HERE.parents[1]
        argv = ["/bin/bash", "--noprofile", "--norc", str(cwd / SOURCE_WRAPPER)]
    else:
        cwd = _fresh(directory / "cwd")
        shutil.rmtree(cwd / "tmp")
        argv = review_argv(directory, inputs, state.row)
        starts_inside = cwd.resolve().is_relative_to(workspace) or Path(
            argv[0],
        ).resolve().is_relative_to(workspace)
        if starts_inside:
            raise RefusalError(
                "unsupported_runtime",
                "the review would start inside the workspace.",
            )
    print(f"Running lintro review from {cwd} (deadline {inputs.timeout_minutes} min).")
    # The wrapper's log and annotations stream straight to the job log.
    output = (
        contextlib.nullcontext() if source else (directory / "review.json").open("wb")
    )
    with output as stdout:
        try:
            process = spawn(
                argv,
                cwd=cwd,
                env=child,
                stdout=stdout,
                session=True,
                label="lintro review",
            )
        except OSError as error:
            state.outcome = "spawn-failed"
            state.message = f"lintro could not start ({type(error).__name__})."
            print(f"::error title=lintro review::{state.message}")
            return
        outcome = supervise(
            process,
            directory,
            seconds,
            leader_first=source,
        )
    state.returncode = process.returncode
    state.outcome = outcome
    if outcome != "finished":
        state.reason = "cli_timeout" if outcome == "timeout" else "cli_cancelled"
        state.message = f"lintro review stopped ({outcome})."
        print(f"::error title=lintro review stopped::{state.message}")


def _overtaken_head(env: Mapping[str, str], inputs: Inputs, directory: Path) -> str:
    """Return the new head when a head move cost the attempt its delivery.

    Args:
        env: Step environment.
        inputs: The attempt's inputs.
        directory: Work directory.

    Returns:
        The live head, or empty when the review was delivered, the head is
        unchanged or the pull request cannot be read.
    """
    notice = _load(NOTICE, "lintro_action_notice")
    record, _ = notice.read_result(directory / "result.json", _notice_target(inputs))
    if notice.delivered(record):
        return ""
    try:
        check = _pull_check(env, inputs)
    except RefusalError:
        return ""
    return str(check.head_sha) if check.state == "moved" else ""


def _review(
    env: Mapping[str, str],
    inputs: Inputs,
    state: State,
    directory: Path,
) -> None:
    """Run the review, again for each new head a requested review must follow.

    All attempts share one deadline, and each gets its own credential home.

    Args:
        env: Step environment.
        inputs: Inputs bound to the head of the first attempt.
        state: Current state.
        directory: Work directory.
    """
    deadline = time.monotonic() + inputs.timeout_minutes * SECONDS_PER_MINUTE
    retargets = _MAX_RETARGETS if state.request else 0
    for attempt in range(retargets + 1):
        # The latest read decides as the first did: a head repository that
        # is now missing or foreign is a fork, and the credential stays out.
        check_fork()
        state.head_sha = inputs.head_sha
        write_state(directory, state)
        (directory / "result.json").unlink(missing_ok=True)
        home = _fresh(directory / f"review-home-{secrets.token_hex(8)}")
        try:
            child = (
                source_env(env, inputs, state, directory, home)
                if state.runtime == "source"
                else review_env(env, inputs, state.row, directory, home)
            )
            _launch(
                state,
                directory,
                inputs,
                child,
                _workspace(env),
                deadline - time.monotonic(),
            )
        finally:
            remove_home(home, state)
        if attempt == retargets or state.outcome != "finished":
            return
        head = _overtaken_head(env, inputs, directory)
        if not head or deadline - time.monotonic() < SECONDS_PER_MINUTE:
            return
        print(f"The head moved during the review; reviewing {head} instead.")
        inputs = replace(inputs, head_sha=head)


def run(env: Mapping[str, str]) -> int:
    """Verify, bind the credential into a fresh HOME, run, always clean up.

    Args:
        env: Step environment.

    Returns:
        Always 0; the outcome is in the state file and the result file.
    """
    directory = work_dir(env)
    state = read_state(directory, env.get("PREFLIGHT_NONCE", ""))
    if state is None or state.outcome != "installed":
        return 0
    state.phase = "run"
    write_state(directory, state)
    try:
        inputs = read_inputs(env)
        if state.request:
            inputs = follow_head(env, inputs)
        elif not verify(env, inputs):
            print("The pull request head moved; the newer run owns the review.")
            state.outcome = "superseded"
            return 0
        _review(env, inputs, state, directory)
    except RefusalError as refusal:
        state.refuse(refusal)
    finally:
        write_state(directory, state)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Dispatch one action step.

    Args:
        argv: Command line, defaulting to ``sys.argv[1:]``.

    Returns:
        Exit status for the step.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=("preflight", "install", "run"))
    step = parser.parse_args(argv).step
    env = dict(os.environ)
    try:
        if step == "run":
            become_subreaper()
        handler = {"preflight": preflight, "install": install, "run": run}[step]
        return handler(env)
    except RefusalError as refusal:
        print(f"::error title=lintro review {step}::{refusal.message}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
