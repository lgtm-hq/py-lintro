"""Prepare and run ``lintro review`` for the public review action (#3663).

The composite action runs this file with ``python3 -I``, one subcommand per
step. Standard library only: the refusals must work before anything is
installed.

``preflight``
    Validate every input and refuse an unsafe setup before anything is
    installed: an invalid or foreign pull request target, an unsupported
    platform, runtime or lane, an absent or competing provider credential, an
    endpoint that disagrees with the lane, an event whose workflow definition
    comes from the pull request, a workspace checkout that is not
    ``github.workflow_sha``, and a fork or moved pull request.
``install``
    Install the pinned ``lintro[ai]`` with uv and the lane's pinned agent CLI
    with npm into a tool directory under ``RUNNER_TEMP``, with every provider
    credential removed from the installers' environment.
``run``
    Run ``lintro review`` from an empty directory outside the workspace, with
    an isolated ``HOME``, an allowlisted environment and a deadline shorter
    than the job's, so the final step still has time to post a notice.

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
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import subprocess  # nosec B404 - runs uv, npm and lintro with shell=False
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import ModuleType
from typing import IO, Any, Final
from urllib.parse import urlsplit

__all__ = ["main"]

HERE: Final[Path] = Path(__file__).resolve().parent
RUNTIME_READER: Final[Path] = HERE.parent / "_lib" / "runtime.py"
LANES_MANIFEST: Final[Path] = (
    HERE.parents[1] / "scripts" / "ci" / "ai_review_lanes.json"
)
LANES_RESOLVER: Final[Path] = (
    HERE.parents[1] / "scripts" / "ci" / "resolve_review_lanes.py"
)

#: The first lintro release whose ``review`` command has ``--result-file``.
MIN_LINTRO: Final[tuple[int, int, int]] = (0, 190, 0)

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

#: Events whose workflow definition comes from a protected branch, never the
#: pull request. On ``pull_request`` the workflow file is read from the
#: synthetic merge commit, so ``github.workflow_sha`` is pull request code.
TRUSTED_EVENTS: Final[frozenset[str]] = frozenset(
    {"pull_request_target", "issue_comment", "workflow_dispatch", "workflow_run"},
)

#: npm package per provider, with the runtime manifest key of its pin.
AGENT_CLIS: Final[dict[str, tuple[str, str, str]]] = {
    "anthropic": ("@anthropic-ai/claude-code", "claude", "claude"),
    "openai": ("@openai/codex", "codex", "codex"),
}

#: Environment names the review subprocess inherits from the runner.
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

_REPO_RE: Final = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_PR_RE: Final = re.compile(r"[1-9][0-9]{0,9}")
_SHA_RE: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_LANE_RE: Final = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_MODEL_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}")
_BUDGET_RE: Final = re.compile(r"uncapped|[0-9]{1,6}(\.[0-9]{1,4})?")
_LOGIN_RE: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?")
_PATH_RE: Final = re.compile(r"[A-Za-z0-9._/-]{1,200}")
_MAX_PATHS: Final = 20
_MAX_TIMEOUT_MINUTES: Final = 300
_WORKSPACE_DEPTH: Final = 3
_KILL_GRACE_SECONDS: Final = 30
#: Scale of the ``timeout-minutes`` input.
SECONDS_PER_MINUTE: Final = 60
_HTTP_OK: Final = 200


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
    pins: dict[str, str] = field(default_factory=dict)
    row: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class Inputs:
    """Validated action inputs."""

    repository: str
    pr_number: int
    head_sha: str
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


def _target(env: Mapping[str, str]) -> tuple[str, int, str]:
    """Validate the pull request target before anything else.

    Args:
        env: Step environment.

    Returns:
        Repository, pull request number and expected head SHA.

    Raises:
        RefusalError: Without notification, when the target is missing or foreign.
    """
    repository = env.get("INPUT_REPOSITORY", "").strip()
    number = env.get("INPUT_PR_NUMBER", "").strip()
    head = env.get("INPUT_EXPECTED_HEAD_SHA", "").strip()
    if not (_REPO_RE.fullmatch(repository) and _PR_RE.fullmatch(number)):
        raise RefusalError(
            "target_missing",
            "repository and pr-number must name one pull request.",
            notify=False,
        )
    if not _SHA_RE.fullmatch(head):
        raise RefusalError(
            "target_missing",
            "expected-head-sha must be a full lowercase commit SHA.",
            notify=False,
        )
    if repository.lower() != env.get("GITHUB_REPOSITORY", "").lower():
        raise RefusalError(
            "target_mismatch",
            "repository must be the repository this workflow runs in.",
            notify=False,
        )
    attempt = (env.get("GITHUB_RUN_ID", ""), env.get("GITHUB_RUN_ATTEMPT", ""))
    if not all(part.isdecimal() for part in attempt):
        raise RefusalError(
            "unsupported_runtime",
            "GITHUB_RUN_ID and GITHUB_RUN_ATTEMPT must be set by the runner.",
            notify=False,
        )
    return repository, int(number), head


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
    """Validate every input; the target first, so a refusal knows where to post.

    Args:
        env: Step environment carrying ``INPUT_*`` values.

    Returns:
        The validated inputs.

    Raises:
        RefusalError: On the first invalid input.
    """
    repository, number, head = _target(env)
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
    return Inputs(
        repository=repository,
        pr_number=number,
        head_sha=head,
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
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RefusalError("unsupported_runtime", f"cannot load {path.name}.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def runtime_pins() -> dict[str, str]:
    """Read the runtime manifest and require a lintro with ``--result-file``.

    Returns:
        Validated pins.

    Raises:
        RefusalError: When the manifest is invalid or pins an older lintro.
    """
    reader = _load(RUNTIME_READER, "lintro_action_runtime")
    manifest = Path(reader.MANIFEST)
    try:
        pins: dict[str, str] = reader.validate(
            json.loads(manifest.read_text(encoding="utf-8")),
        )
    except (OSError, ValueError) as error:
        raise RefusalError("unsupported_runtime", f"runtime.json: {error}") from error
    version = tuple(int(part) for part in pins["lintro"].split("."))
    if version < MIN_LINTRO:
        floor = ".".join(map(str, MIN_LINTRO))
        raise RefusalError(
            "unsupported_runtime",
            f"runtime.json pins lintro {pins['lintro']}, which has no"
            f" --result-file; this action needs lintro {floor} or later.",
        )
    return pins


def lane_row(lane: str, model: str) -> dict[str, Any]:
    """Resolve the declared lane with the same validator the dogfood uses.

    Args:
        lane: Declared lane id.
        model: Optional model overlay.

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
    if row["transport"] != "cli" or row["provider"] not in AGENT_CLIS:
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


def check_credentials(env: Mapping[str, str], row: Mapping[str, Any]) -> str:
    """Require exactly the lane's credential, by name, and nothing competing.

    Args:
        env: Step environment.
        row: Resolved lane row.

    Returns:
        The variable that carries the credential.

    Raises:
        RefusalError: When it is absent or another credential is in scope.
    """
    wanted = str(row["credential_secret"])
    present = sorted(name for name in CREDENTIAL_VARIABLES if env.get(name))
    competing = [name for name in present if name != wanted]
    if competing:
        raise RefusalError(
            "competing_credential",
            f"lane credential is {wanted}, but {', '.join(competing)} is also"
            " set; pass only the declared lane's credential.",
        )
    if not present:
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
        RefusalError: On ``pull_request`` and every other event not listed.
    """
    event = env.get("GITHUB_EVENT_NAME", "")
    if event not in TRUSTED_EVENTS:
        raise RefusalError(
            "untrusted_event",
            f"event {event or '?'} takes its workflow from code the pull"
            " request controls; run the credentialed review on"
            f" {', '.join(sorted(TRUSTED_EVENTS))}.",
        )


def _gitdir(dotgit: Path) -> Path | None:
    if dotgit.is_symlink():
        return None
    if dotgit.is_dir():
        return dotgit
    try:
        text = dotgit.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not text.startswith("gitdir: "):
        return None
    target = (dotgit.parent / text.removeprefix("gitdir: ")).resolve()
    return target if target.is_dir() else None


def read_head(dotgit: Path) -> str | None:
    """Resolve ``HEAD`` by reading files; nothing in the checkout is run.

    Args:
        dotgit: A ``.git`` directory or ``gitdir:`` file.

    Returns:
        The commit SHA, or None when it cannot be determined.
    """
    gitdir = _gitdir(dotgit)
    if gitdir is None:
        return None
    try:
        head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        common = gitdir
        if (gitdir / "commondir").is_file():
            relative = (gitdir / "commondir").read_text(encoding="utf-8").strip()
            common = (gitdir / relative).resolve()
        if _SHA_RE.fullmatch(head):
            return head
        ref = head.removeprefix("ref: ")
        if ref == head or not re.fullmatch(r"refs/[A-Za-z0-9._/-]+", ref):
            return None
        loose = common / ref
        if loose.is_file():
            value = loose.read_text(encoding="utf-8").strip()
            return value if _SHA_RE.fullmatch(value) else None
        packed = common / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                parts = line.split(" ")
                if parts[-1] == ref and _SHA_RE.fullmatch(parts[0]):
                    return parts[0]
    except (OSError, UnicodeDecodeError):
        return None
    return None


def find_checkouts(workspace: Path) -> list[Path]:
    """List ``.git`` entries near the top of the workspace, without symlinks.

    Args:
        workspace: ``GITHUB_WORKSPACE``.

    Returns:
        Every ``.git`` directory or file within three levels.
    """
    found: list[Path] = []
    pending = [(workspace, 0)]
    while pending:
        directory, depth = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            if entry.name == ".git":
                found.append(Path(entry.path))
            elif (
                depth < _WORKSPACE_DEPTH
                and entry.is_dir(follow_symlinks=False)
                and entry.name != "node_modules"
            ):
                pending.append((Path(entry.path), depth + 1))
    return sorted(found)


def check_workspace(env: Mapping[str, str]) -> None:
    """Accept only an empty workspace or one checked out at workflow_sha.

    A ``pull_request`` checkout is the synthetic merge commit: it is neither
    the head SHA nor ``github.workflow_sha``, and it contains pull request
    code, so comparing against the head alone would let it through.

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


def fetch_pull(env: Mapping[str, str], inputs: Inputs) -> dict[str, Any]:
    """Read the pull request's metadata with the read token.

    The request goes through the finalizer's client in ``notice.py``, so
    both scripts share one API base check (https, or http on loopback).

    Args:
        env: Step environment.
        inputs: Validated inputs.

    Returns:
        The decoded pull request object.

    Raises:
        RefusalError: When it cannot be read.
    """
    client = _load(HERE / "notice.py", "lintro_action_notice")
    try:
        api = client.GitHub(env=env, token=inputs.read_token)
    except ValueError as error:
        raise RefusalError("unsupported_runtime", str(error)) from error
    url = f"{api.api}/repos/{inputs.repository}/pulls/{inputs.pr_number}"
    status, data = api.call("GET", url)
    if status != _HTTP_OK or not isinstance(data, dict):
        raise RefusalError(
            "target_unreadable",
            f"pull request #{inputs.pr_number} could not be read (HTTP {status}).",
            notify=False,
        )
    return data


def _full_name(pull: Mapping[str, Any], side: str) -> str:
    part = pull.get(side)
    repo = part.get("repo") if isinstance(part, dict) else None
    name = repo.get("full_name") if isinstance(repo, dict) else None
    return name.lower() if isinstance(name, str) else ""


def check_pull(pull: Mapping[str, Any], inputs: Inputs) -> None:
    """Refuse a foreign, fork or moved pull request.

    Args:
        pull: Pull request metadata.
        inputs: Validated inputs.

    Raises:
        RefusalError: When the pull request is not the expected target.
    """
    repository = inputs.repository.lower()
    if _full_name(pull, "base") != repository:
        raise RefusalError(
            "target_mismatch",
            "the pull request does not belong to repository.",
            notify=False,
        )
    if _full_name(pull, "head") != repository:
        raise RefusalError(
            "fork_pr",
            "the pull request comes from a fork (or a deleted repository);"
            " a provider credential is never used for it.",
        )
    head = pull.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    if sha != inputs.head_sha:
        raise RefusalError(
            "target_mismatch",
            "the pull request head is no longer expected-head-sha; a newer"
            " run reviews the new head.",
            notify=False,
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
    state.row = lane_row(inputs.lane, inputs.model)
    state.lane = inputs.lane
    state.credential_secret = str(state.row["credential_secret"])
    check_credentials(env, state.row)
    check_endpoint(env, state.row)
    check_event(env)
    check_workspace(env)
    check_pull(fetch_pull(env, inputs), inputs)


def preflight(env: Mapping[str, str]) -> int:
    """Refuse an unsafe or invalid setup before anything is installed.

    Args:
        env: Step environment.

    Returns:
        Always 0; the outcome is in the state file and the ``ok`` output.
    """
    directory = work_dir(env)
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(mode=0o700, parents=True)
    state = State(nonce=secrets.token_hex(16))
    write_outputs(
        env,
        {"nonce": state.nonce, "result-path": str(directory / "result.json")},
    )
    try:
        inputs = read_inputs(env)
        state.notify = inputs.comment
        state.timeout_minutes = inputs.timeout_minutes
        _checks(env, inputs, state)
    except RefusalError as refusal:
        state.outcome = (
            "no-credential" if refusal.code == "no_credential" else "refused"
        )
        state.reason = refusal.code
        state.message = refusal.message
        state.notify = state.notify and refusal.notify
        write_state(directory, state)
        print(f"::error title=lintro review refused::{refusal.message}")
        write_outputs(env, {"ok": "false"})
        return 0
    state.outcome = "ok"
    write_state(directory, state)
    print(f"Preflight passed: lane {state.lane}, lintro {state.pins['lintro']}.")
    write_outputs(env, {"ok": "true", "uv-version": state.pins["uv"]})
    return 0


def workspace_free_path(env: Mapping[str, str]) -> str:
    """Return ``PATH`` without entries inside the workspace or relative ones.

    Args:
        env: Step environment.

    Returns:
        The filtered search path.
    """
    workspace = Path(env.get("GITHUB_WORKSPACE") or "/nonexistent").resolve()
    kept: list[str] = []
    for entry in env.get("PATH", "").split(os.pathsep):
        if not entry or not Path(entry).is_absolute():
            continue
        if Path(entry).resolve().is_relative_to(workspace):
            print(f"Dropping workspace entry {entry} from PATH.")
            continue
        kept.append(entry)
    return os.pathsep.join(kept)


def base_env(env: Mapping[str, str], home: Path, front: list[Path]) -> dict[str, str]:
    """Build an allowlisted environment for a subprocess.

    Args:
        env: Step environment.
        home: Isolated home directory.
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
) -> subprocess.Popen[bytes]:
    """Start one child; the only process launch in this file.

    Args:
        argv: Absolute or ``PATH``-resolved program and arguments.
        cwd: Working directory under the work directory.
        env: Allowlisted environment.
        stdout: Where standard output goes; inherited when None.
        session: Start a new session, so a deadline can stop its whole tree.

    Returns:
        The running process.
    """
    print(f"$ {' '.join(argv)}", flush=True)
    return subprocess.Popen(  # nosec B603 - fixed argv built here, shell=False
        argv,
        cwd=cwd,
        env=env,
        stdout=stdout,
        start_new_session=session,
    )


def _run_checked(command: list[str], *, cwd: Path, env: dict[str, str]) -> None:
    returncode = spawn(command, cwd=cwd, env=env).wait()
    if returncode != 0:
        msg = f"{Path(command[0]).name} exited {returncode}."
        raise RefusalError("install_failed", msg)


def _isolated_dirs(directory: Path) -> tuple[Path, Path]:
    home = directory / "home"
    cwd = directory / "cwd"
    for path in (home, home / "tmp", cwd):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return home, cwd


def _install_tools(
    directory: Path,
    state: State,
    child: dict[str, str],
    installer_cwd: Path,
) -> None:
    """Install and smoke-test both pinned tools.

    Args:
        directory: Work directory.
        state: Current state, with pins and lane row.
        child: Allowlisted installer environment.
        installer_cwd: Empty directory the installers run from.

    Raises:
        RefusalError: When a tool is missing or an installer fails.
    """
    package, binary, pin_key = AGENT_CLIS[str(state.row["provider"])]
    for tool in ("uv", "npm", "gh"):
        if shutil.which(tool, path=child["PATH"]) is None:
            msg = f"{tool} is not on PATH outside the workspace."
            raise RefusalError("install_failed", msg)
    _run_checked(
        [
            "uv",
            "tool",
            "install",
            "--no-config",
            "--python",
            ">=3.11",
            f"lintro[ai]=={state.pins['lintro']}",
        ],
        cwd=installer_cwd,
        env=child,
    )
    _run_checked(
        [
            "npm",
            "install",
            "--prefix",
            str(directory / "cli"),
            "--no-fund",
            "--no-audit",
            "--no-save",
            "--no-package-lock",
            f"{package}@{state.pins[pin_key]}",
        ],
        cwd=installer_cwd,
        env=child,
    )
    for executable in (directory / "bin" / "lintro", cli_binary(directory, binary)):
        _run_checked([str(executable), "--version"], cwd=installer_cwd, env=child)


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
    home, _ = _isolated_dirs(directory)
    installer_cwd = directory / "install"
    installer_cwd.mkdir(mode=0o700, exist_ok=True)
    child = base_env(env, home, [directory / "bin"])
    child.update(
        UV_TOOL_DIR=str(directory / "tools"),
        UV_TOOL_BIN_DIR=str(directory / "bin"),
        UV_CACHE_DIR=str(directory / "cache" / "uv"),
        UV_PYTHON_INSTALL_DIR=str(directory / "python"),
        NPM_CONFIG_USERCONFIG=str(installer_cwd / "npmrc"),
        NPM_CONFIG_CACHE=str(directory / "cache" / "npm"),
    )
    (installer_cwd / "npmrc").write_text("", encoding="utf-8")
    try:
        _install_tools(directory, state, child, installer_cwd)
    except RefusalError as refusal:
        state.outcome = "install-failed"
        state.reason = refusal.code
        state.message = refusal.message
        write_state(directory, state)
        print(f"::error title=lintro review install failed::{refusal.message}")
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
) -> dict[str, str]:
    """Build the review subprocess environment from an allowlist.

    Args:
        env: Step environment.
        inputs: Validated inputs.
        row: Resolved lane row.
        directory: Work directory.

    Returns:
        The environment: one credential, the lane's routing, two tokens.
    """
    home, _ = _isolated_dirs(directory)
    binary = AGENT_CLIS[str(row["provider"])][1]
    child = base_env(
        env,
        home,
        [directory / "bin", cli_binary(directory, binary).parent],
    )
    _bind_credential(env, child, row, home)
    if not row["first_party"] and row["base_url_env"]:
        child[str(row["base_url_env"])] = str(row["endpoint"])
    child.update(
        LINTRO_AI_ENABLED="1",
        LINTRO_CLI_BARE="never",
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        DISABLE_AUTOUPDATER="1",
        GH_TOKEN=inputs.read_token,
    )
    if inputs.comment:
        child["GITHUB_TOKEN"] = inputs.post_token
    if inputs.notice_author:
        child["LINTRO_NOTICE_AUTHOR"] = inputs.notice_author
    if inputs.pr_budget_usd:
        child["LINTRO_AI_REVIEW_PR_BUDGET_USD"] = inputs.pr_budget_usd
    return child


def _stop(process: subprocess.Popen[bytes]) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=_KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            continue
        return


def _forward(process: subprocess.Popen[bytes], number: int) -> None:
    """Pass a cancellation signal on to the review's process group.

    Args:
        process: The review process.
        number: Signal received by this step.
    """
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, number)


def run(env: Mapping[str, str]) -> int:
    """Run the review from an isolated directory with a deadline.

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
        child = review_env(env, inputs, state.row, directory)
    except RefusalError as refusal:
        state.outcome = (
            "no-credential" if refusal.code == "credential_invalid" else "refused"
        )
        state.reason = refusal.code
        state.message = refusal.message
        write_state(directory, state)
        print(f"::error title=lintro review refused::{refusal.message}")
        return 0
    _, cwd = _isolated_dirs(directory)
    argv = review_argv(directory, inputs, state.row)
    workspace = Path(env.get("GITHUB_WORKSPACE", "/nonexistent")).resolve()
    if cwd.resolve().is_relative_to(workspace) or Path(
        argv[0],
    ).resolve().is_relative_to(workspace):
        state.outcome = "refused"
        state.reason = "unsupported_runtime"
        state.message = "the review would start inside the workspace."
        write_state(directory, state)
        return 0
    print(f"Running lintro review from {cwd} (deadline {inputs.timeout_minutes} min).")
    with (directory / "review.json").open("wb") as stdout:
        process = spawn(argv, cwd=cwd, env=child, stdout=stdout, session=True)
        # The review runs in its own session so the deadline can stop the
        # agent CLI too; a cancelled job's signal is forwarded to it.
        previous = {
            sig: signal.signal(sig, lambda number, _: _forward(process, number))
            for sig in (signal.SIGTERM, signal.SIGINT)
        }
        try:
            state.returncode = process.wait(
                timeout=inputs.timeout_minutes * SECONDS_PER_MINUTE,
            )
            state.outcome = "finished"
        except subprocess.TimeoutExpired:
            _stop(process)
            state.outcome = "timeout"
            state.reason = "cli_timeout"
            state.message = (
                f"lintro review did not finish within {inputs.timeout_minutes}"
                " minutes."
            )
            print(f"::error title=lintro review timed out::{state.message}")
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            # The isolated HOME may hold a file-form session; never leave it.
            shutil.rmtree(directory / "home", ignore_errors=True)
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
        handler = {"preflight": preflight, "install": install, "run": run}[step]
        return handler(env)
    except RefusalError as refusal:
        print(f"::error title=lintro review {step}::{refusal.message}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
