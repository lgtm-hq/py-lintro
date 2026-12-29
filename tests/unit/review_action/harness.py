"""Run ``actions/review`` end to end against fakes, with no secret and no network.

The pieces:

- :class:`FakeGitHub`, a loopback REST and GraphQL server holding one pull
  request and its comments, which records every request and the token used;
- fake ``uv``, ``npm`` and ``gh`` executables, where ``uv tool install``
  writes a fake ``lintro`` that plays one scenario (review, crash, hang,
  post its own notice...) and records the argv, cwd and environment it got;
- :func:`run_action`, a small runner that executes ``action.yml``'s steps the
  way the runner does: ``if`` conditions, ``${{ }}`` substitution in ``env``
  and ``with``, a fresh ``GITHUB_OUTPUT`` per step, and ``uses`` steps
  skipped because the fake ``uv`` is already on ``PATH``.

The action is copied into a temporary "action repository" first, as the runner
downloads it, so a test can change its runtime manifest.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess  # nosec B404 - runs the action's own step scripts
import sys
import textwrap
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
ACTION_DIR = REPO_ROOT / "actions" / "review"
REPOSITORY = "octo-org/widget"
POSTER = "lintro-review[bot]"
STICKY = "<!-- lintro-ai-review -->"
MARKER = "<!-- lintro-ai-review-failure-notice -->"
SYSTEM_PYTHON = "/usr/bin/python3"
_EXPRESSION = re.compile(r"\$\{\{\s*([^}]+?)\s*\}\}")


def sha(seed: str) -> str:
    """Return a deterministic 40-hex commit id.

    Args:
        seed: Any text.

    Returns:
        A fake SHA.
    """
    return (seed.encode().hex() * 40)[:40]


def token(kind: str) -> str:
    """Build a token-shaped value at runtime.

    Args:
        kind: Prefix naming what the token stands for.

    Returns:
        A random value that never appears in the repository.
    """
    return f"{kind}-{secrets.token_hex(12)}"


@dataclass
class Request:
    """One request the fake API received."""

    method: str
    path: str
    token: str
    body: Any


@dataclass
class FakeGitHub:
    """State behind the loopback API."""

    head_sha: str
    head_repo: str | None = REPOSITORY
    base_repo: str = REPOSITORY
    viewer: str | None = "lintro-review"
    reject_posts: int | None = None
    reject_deletes: int | None = None
    reject_patches: int | None = None
    #: Status of every GraphQL reply; a token without access can get 403.
    graphql_status: int = 200
    #: Send every rejection as GitHub does when the rate limit is used up.
    rate_limited: bool = False
    #: Pull reads answered before the head moves to ``moved_sha``.
    move_after: int | None = None
    moved_sha: str = ""
    #: After ``move_after``, every further read sees yet another head.
    keeps_moving: bool = False
    #: Overrides for the pull request reply: status, or a null head SHA.
    pull_status: int = 200
    null_head: bool = False
    #: Answer pull reads with a redirect to ``/capture`` instead.
    redirect_pulls: bool = False
    pull_reads: int = 0
    #: Pull reads answered before the head repository disappears.
    fork_after: int | None = None
    #: Pull reads answered before every further read fails with 502.
    fail_after: int | None = None
    #: A body the posting account "writes" right after the next notice POST,
    #: as a concurrent newer attempt would.
    inject_after_post: str | None = None
    comments: list[dict[str, Any]] = field(default_factory=list)
    requests: list[Request] = field(default_factory=list)
    next_id: int = 1000
    url: str = ""

    def add_comment(self, body: str, login: str = POSTER) -> int:
        """Seed a comment.

        Args:
            body: Comment text.
            login: Author login.

        Returns:
            The comment id.
        """
        self.next_id += 1
        self.comments.append(
            {
                "id": self.next_id,
                "body": body,
                "user": {"login": login},
                "html_url": f"https://github.com/{REPOSITORY}/pull/7#issuecomment-{self.next_id}",
            },
        )
        return self.next_id

    def notices(self) -> list[dict[str, Any]]:
        """Return the failure notices on the pull request.

        Returns:
            Comments whose first line is the marker.
        """
        return [c for c in self.comments if c["body"].split("\n", 1)[0] == MARKER]

    def writes(self) -> list[Request]:
        """Return every request that changed something.

        Returns:
            POST, PATCH and DELETE requests outside GraphQL.
        """
        return [
            r
            for r in self.requests
            if r.method in {"POST", "PATCH", "DELETE"} and r.path != "/graphql"
        ]


class _Handler(BaseHTTPRequestHandler):
    """Loopback REST and GraphQL endpoints over one :class:`FakeGitHub`."""

    state: FakeGitHub
    lock: threading.Lock

    def log_message(self, *_: object) -> None:
        return

    def _reply(self, status: int, payload: Any = None) -> None:
        data = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if self.state.rate_limited:
            self.send_header("x-ratelimit-remaining", "0")
        self.end_headers()
        self.wfile.write(data)

    def _record(self) -> tuple[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = json.loads(raw) if raw else None
        path = self.path.split("?", 1)[0]
        auth = self.headers.get("Authorization", "")
        with self.lock:
            self.state.requests.append(
                Request(self.command, path, auth.removeprefix("Bearer "), body),
            )
        return path, body

    def _pull(self) -> None:
        with self.lock:
            self.state.pull_reads += 1
            if (
                self.state.move_after is not None
                and self.state.pull_reads > self.state.move_after
            ):
                self.state.head_sha = (
                    sha(f"move-{self.state.pull_reads}")
                    if self.state.keeps_moving
                    else self.state.moved_sha
                )
            reads = self.state.pull_reads
            if self.state.fork_after is not None and reads > self.state.fork_after:
                self.state.head_repo = None
        failing = self.state.fail_after is not None
        if failing and reads > (self.state.fail_after or 0):
            self._reply(502, {"message": "unavailable"})
            return
        if self.state.redirect_pulls:
            self.send_response(302)
            self.send_header("Location", f"{self.state.url}/capture")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        head_repo = (
            {"full_name": self.state.head_repo} if self.state.head_repo else None
        )
        head_sha = None if self.state.null_head else self.state.head_sha
        self._reply(
            self.state.pull_status,
            {
                "number": 7,
                "head": {"sha": head_sha, "repo": head_repo},
                "base": {"repo": {"full_name": self.state.base_repo}},
            },
        )

    def do_GET(self) -> None:
        path, _ = self._record()
        if path == f"/repos/{REPOSITORY}/pulls/7":
            self._pull()
        elif re.fullmatch(rf"/repos/{REPOSITORY}/issues/comments/\d+", path):
            wanted = int(path.rsplit("/", 1)[1])
            with self.lock:
                found = [c for c in self.state.comments if c["id"] == wanted]
            self._reply(200 if found else 404, found[0] if found else None)
        elif path == f"/repos/{REPOSITORY}/issues/7/comments":
            query = parse_qs(urlsplit(self.path).query)
            page = int(query.get("page", ["1"])[0])
            with self.lock:
                chunk = self.state.comments[(page - 1) * 100 : page * 100]
            self._reply(200, chunk)
        else:
            self._reply(404, {"message": "Not Found"})

    def do_POST(self) -> None:
        path, body = self._record()
        if path == "/graphql":
            if self.state.graphql_status != 200:
                message = "Resource not accessible by integration"
                self._reply(self.state.graphql_status, {"message": message})
            elif self.state.viewer is None:
                self._reply(200, {"errors": [{"message": "forbidden"}]})
            else:
                viewer = {"__typename": "Bot", "login": self.state.viewer}
                self._reply(200, {"data": {"viewer": viewer}})
        elif path == f"/repos/{REPOSITORY}/issues/7/comments":
            if self.state.reject_posts:
                self._reply(self.state.reject_posts, {"message": "rejected"})
                return
            if not body["body"]:
                self._reply(422, {"message": "Validation Failed"})
                return
            with self.lock:
                created = self.state.add_comment(body["body"])
                comment = dict(self.state.comments[-1])
                if self.state.inject_after_post is not None:
                    self.state.add_comment(self.state.inject_after_post)
                    self.state.inject_after_post = None
            self._reply(201, {**comment, "id": created})
        else:
            self._reply(404)

    def do_PATCH(self) -> None:
        path, body = self._record()
        if self.state.reject_patches:
            self._reply(self.state.reject_patches, {"message": "rejected"})
            return
        match = re.fullmatch(rf"/repos/{REPOSITORY}/issues/comments/(\d+)", path)
        with self.lock:
            found = [
                c
                for c in self.state.comments
                if match and c["id"] == int(match.group(1))
            ]
            if found:
                found[0]["body"] = body["body"]
        self._reply(200 if found else 404, found[0] if found else None)

    def do_DELETE(self) -> None:
        path, _ = self._record()
        if self.state.reject_deletes:
            self._reply(self.state.reject_deletes, {"message": "rejected"})
            return
        match = re.fullmatch(rf"/repos/{REPOSITORY}/issues/comments/(\d+)", path)
        with self.lock:
            before = len(self.state.comments)
            self.state.comments[:] = [
                c
                for c in self.state.comments
                if not match or c["id"] != int(match.group(1))
            ]
            gone = len(self.state.comments) < before
        self._reply(204 if gone else 404)


def _handler(state: FakeGitHub) -> type[BaseHTTPRequestHandler]:
    return type("Handler", (_Handler,), {"state": state, "lock": threading.Lock()})


def serve(state: FakeGitHub) -> Iterator[FakeGitHub]:
    """Serve the fake API on loopback for the life of a fixture.

    Args:
        state: API state.

    Yields:
        FakeGitHub: The state, with ``url`` set.
    """
    with ThreadingHTTPServer(("127.0.0.1", 0), _handler(state)) as server:
        # shutdown() waits for the next poll. The default adds up to half
        # a second to every test, even when the fake API receives no calls.
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        thread.start()
        state.url = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


FAKE_LINTRO = textwrap.dedent(
    '''\
    #!{python}
    """Fake lintro: plays one scenario, records what it was given."""
    import json, os, sys, time, urllib.request
    scenario = json.load(open({scenario!r}))
    if sys.argv[1:] == ["--version"]:
        if scenario.get("version") == "fail":
            sys.exit(1)
        print("lintro {version}")
        sys.exit(0)
    if sys.argv[1:] == ["review", "--help"]:
        print(" ".join(scenario.get("help", ["--result-file", "--expect-head-sha"])))
        sys.exit(0)
    names = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY",
             "ANTHROPIC_BASE_URL", "ZAI_AUTH_TOKEN", "KIMI_API_KEY", "CODEX_AUTH_JSON",
             "OPENAI_API_KEY", "CURSOR_API_KEY", "GH_TOKEN", "GITHUB_TOKEN",
             "LINTRO_AI_PROVIDER", "LINTRO_AI_ENABLED", "LINTRO_NOTICE_AUTHOR", "HOME",
             "PATH", "VIRTUAL_ENV", "PYTHONPATH", "LINTRO_AI_REVIEW_PR_BUDGET_USD")
    auth = os.path.join(os.environ["HOME"], ".codex", "auth.json")
    def session():
        return json.load(open(auth)) if os.path.exists(auth) else None
    def mode():
        return oct(os.stat(auth).st_mode & 0o777) if os.path.exists(auth) else None
    json.dump(
        {{"argv": sys.argv, "cwd": os.getcwd(), "cwd_entries": sorted(os.listdir(".")),
          "env": {{n: os.environ.get(n) for n in names}}, "env_names": sorted(os.environ),
          "codex_auth": session(), "codex_mode": mode()}},
        open({observed!r}, "w"),
    )
    result = sys.argv[sys.argv.index("--result-file") + 1]
    attempt = os.environ["GITHUB_RUN_ID"] + ":" + os.environ["GITHUB_RUN_ATTEMPT"]
    record = {{"schema": 1, "attempt_id": attempt, "repository": "{repository}",
               "pull_request": 7, "status": "started", "reason": "started",
               "exit_code": None, "posting": "not-attempted", "comment_kind": None,
               "comment_id": None, "comment_url": None}}
    def write(**changes):
        record.update(changes)
        json.dump(record, open(result, "w"))
    def post(body):
        api = os.environ["GITHUB_API_URL"] + "/repos/{repository}/issues/7/comments"
        request = urllib.request.Request(api, data=json.dumps({{"body": body}}).encode(),
            method="POST", headers={{"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"]}})
        return json.load(urllib.request.urlopen(request))
    bound = sys.argv[sys.argv.index("--expect-head-sha") + 1] if "--expect-head-sha" in sys.argv else None
    reviewed_head = scenario.get("head", bound)
    write(posting="not-attempted" if "--post" in sys.argv else "disabled")
    play = scenario["lintro"]
    if play == "head-moved":
        write(status="no-review", reason="pr-head-moved", exit_code=2)
        sys.exit(2)
    if play == "hang":
        open({pidfile!r}, "w").write(str(os.getpid()))
        time.sleep(600)
    if play == "crash":
        sys.exit(1)
    if play in ("notice", "notice-then-crash"):
        made = post("{marker}\\n<!-- attempt_id: " + attempt + " -->\\n## Latest review attempt did not complete\\n\\n> cli")
        if play == "notice-then-crash":
            sys.exit(1)
        write(status="no-review", reason="auth_failed", exit_code=2, posting="confirmed",
              comment_kind="failure_notice", comment_id=made["id"], comment_url=made["html_url"])
        sys.exit(2)
    if play == "auth-failed":
        write(status="no-review", reason="auth_failed", exit_code=2, posting="failed")
        sys.exit(2)
    status, reason, code = scenario.get("outcome", ["reviewed", "completed", 0])
    if "--post" not in sys.argv:
        write(status=status, reason=reason, exit_code=code, posting="disabled", head_sha=reviewed_head)
        sys.exit(code)
    made = post("{sticky}\\nboard") if scenario.get("board") else {{"id": 1, "html_url": "https://github.com/x"}}
    write(status=status, reason=reason, exit_code=code, posting="confirmed",
          comment_kind="sticky", comment_id=made["id"], comment_url=made["html_url"],
          head_sha=reviewed_head)
    sys.exit(code)
    ''',
)

FAKE_UV = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys
    scenario = json.load(open({scenario!r}))
    json.dump({{n: os.environ.get(n) for n in os.environ}}, open({installer_env!r}, "w"))
    if sys.argv[1:2] not in (["tool"], ["sync"]) or scenario.get("uv") == "fail":
        sys.exit(1)
    if sys.argv[1] == "sync":
        json.dump(sys.argv, open({sync_argv!r}, "w"))
        bin_dir = os.path.join(os.environ["UV_PROJECT_ENVIRONMENT"], "bin")
    else:
        bin_dir = os.environ["UV_TOOL_BIN_DIR"]
    target = os.path.join(bin_dir, "lintro")
    os.makedirs(bin_dir, exist_ok=True)
    open(target, "w").write(open({lintro!r}).read())
    os.chmod(target, 0o755)
    """,
)

FAKE_NPM = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys
    if json.load(open({scenario!r})).get("npm") == "fail":
        sys.exit(1)
    prefix = sys.argv[sys.argv.index("--prefix") + 1]
    binary = "codex" if "@openai/codex" in sys.argv[-1] else "claude"
    target = os.path.join(prefix, "node_modules", ".bin", binary)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    open(target, "w").write("#!/bin/sh\\necho 1.0.0\\n")
    os.chmod(target, 0o755)
    """,
)


@dataclass
class Sandbox:
    """A runner-like layout: action repo, workspace, temp, fake tools."""

    root: Path
    api: FakeGitHub
    scenario: dict[str, Any] = field(default_factory=lambda: {"lintro": "review"})
    env: dict[str, str] = field(default_factory=dict)

    @property
    def action_repo(self) -> Path:
        """Return the copied action repository."""
        return self.root / "action-repo"

    @property
    def workspace(self) -> Path:
        """Return ``GITHUB_WORKSPACE``."""
        return self.root / "workspace"

    @property
    def runner_temp(self) -> Path:
        """Return ``RUNNER_TEMP``."""
        return self.root / "temp"

    @property
    def observed_path(self) -> Path:
        """Return where the fake lintro records what it got."""
        return self.root / "observed.json"

    def observed(self) -> dict[str, Any] | None:
        """Return what the fake lintro recorded, or None when it never ran.

        Returns:
            The record.
        """
        if not self.observed_path.exists():
            return None
        data: dict[str, Any] = json.loads(self.observed_path.read_text())
        return data

    def installer_env(self) -> dict[str, str] | None:
        """Return the environment the fake uv saw, or None when it never ran.

        Returns:
            The environment.
        """
        path = self.root / "installer-env.json"
        return json.loads(path.read_text()) if path.exists() else None

    def write_scenario(self) -> None:
        """Persist the scenario the fakes read."""
        (self.root / "scenario.json").write_text(json.dumps(self.scenario))

    def set_lintro_pin(self, version: str) -> None:
        """Rewrite the copied runtime manifest's lintro pin.

        Args:
            version: Version to pin.
        """
        manifest = self.action_repo / "actions" / "runtime.json"
        pins = json.loads(manifest.read_text())
        pins["lintro"] = version
        manifest.write_text(json.dumps(pins))

    def checkout(self, head: str, *, where: str = ".", packed: bool = False) -> None:
        """Write a ``.git`` directory whose HEAD is *head*, without git.

        Args:
            head: Commit the checkout is at.
            where: Directory under the workspace.
            packed: Store the branch in packed-refs instead of a loose ref.
        """
        gitdir = self.workspace / where / ".git"
        (gitdir / "refs" / "heads").mkdir(parents=True, exist_ok=True)
        (gitdir / "HEAD").write_text("ref: refs/heads/main\n")
        if packed:
            (gitdir / "packed-refs").write_text(
                f"# pack-refs\n{head} refs/heads/main\n",
            )
        else:
            (gitdir / "refs" / "heads" / "main").write_text(f"{head}\n")


def make_sandbox(root: Path, api: FakeGitHub) -> Sandbox:
    """Lay out the action repository, workspace, temp dir and fake tools.

    Args:
        root: Empty temporary directory.
        api: Running fake API.

    Returns:
        The sandbox with a default passing environment.
    """
    box = Sandbox(root=root, api=api)
    repo = box.action_repo
    shutil.copytree(ACTION_DIR, repo / "actions" / "review")
    shutil.copytree(REPO_ROOT / "actions" / "_lib", repo / "actions" / "_lib")
    shutil.copy(REPO_ROOT / "actions" / "runtime.json", repo / "actions")
    (repo / "scripts" / "ci").mkdir(parents=True)
    for name in ("ai_review_lanes.json", "resolve_review_lanes.py"):
        shutil.copy(REPO_ROOT / "scripts" / "ci" / name, repo / "scripts" / "ci")
    box.set_lintro_pin("0.190.0")
    for path in (box.workspace, box.runner_temp, root / "bin"):
        path.mkdir()
    fill = {
        "python": sys.executable,
        "scenario": str(root / "scenario.json"),
        "observed": str(box.observed_path),
        "installer_env": str(root / "installer-env.json"),
        "sync_argv": str(root / "sync-argv.json"),
        "lintro": str(root / "fake-lintro"),
        "pidfile": str(root / "lintro.pid"),
        "repository": REPOSITORY,
        "marker": MARKER,
        "sticky": STICKY,
        "version": "0.190.0",
    }
    (root / "fake-lintro").write_text(FAKE_LINTRO.format(**fill))
    tools = (
        ("uv", FAKE_UV),
        ("npm", FAKE_NPM),
        ("gh", "#!/bin/sh\n"),
        ("node", "#!/bin/sh\n"),
        ("git", "#!/bin/sh\n"),
    )
    for name, template in tools:
        path = root / "bin" / name
        path.write_text(template.format(**fill) if "{" in template else template)
        path.chmod(0o755)
    (root / "bin" / "python3").symlink_to(sys.executable)
    box.write_scenario()
    box.env = {
        "PATH": f"{root / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "RUNNER_TEMP": str(box.runner_temp),
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "GITHUB_WORKSPACE": str(box.workspace),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_RUN_ID": "4242",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_EVENT_NAME": "pull_request_target",
        "GITHUB_WORKFLOW_SHA": sha("base"),
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_API_URL": api.url,
        "GITHUB_GRAPHQL_URL": f"{api.url}/graphql",
        "CLAUDE_CODE_OAUTH_TOKEN": token("oauth"),
    }
    return box


def default_inputs(api: FakeGitHub) -> dict[str, str]:
    """Return inputs for a passing review of pull request 7.

    Args:
        api: Fake API, for the head SHA.

    Returns:
        Action inputs.
    """
    return {
        "repository": REPOSITORY,
        "pr-number": "7",
        "expected-head-sha": api.head_sha,
        "lane": "anthropic",
        "read-token": token("read"),
        "post-token": token("post"),
    }


@dataclass
class ActionRun:
    """What one execution of the composite action produced."""

    outputs: dict[str, str]
    steps: dict[str, dict[str, str]]
    returncodes: dict[str, int]
    summary: str
    log: str
    step_env: dict[str, dict[str, str]]

    @property
    def failed(self) -> bool:
        """Return whether any step failed, as the runner would show it."""
        return any(code != 0 for code in self.returncodes.values())


def _substitute(value: str, context: Mapping[str, Any]) -> str:
    def lookup(match: re.Match[str]) -> str:
        expression = match.group(1)
        if expression.startswith("inputs."):
            return str(context["inputs"].get(expression.removeprefix("inputs."), ""))
        if expression.startswith("steps."):
            _, step, _, name = expression.split(".")
            return str(context["steps"].get(step, {}).get(name, ""))
        if expression == "github.action_ref":
            return "actions-v2.0.0"
        if expression == "runner.temp":
            return str(context["runner_temp"])
        raise AssertionError(f"unsupported expression {expression}")

    return _EXPRESSION.sub(lookup, value)


def _condition(condition: str | None, context: Mapping[str, Any], failed: bool) -> bool:
    if condition is None:
        return not failed
    if condition in {"always()", "${{ !cancelled() }}"}:
        return True
    match = re.fullmatch(r"steps\.(\w+)\.outputs\.([\w-]+) == '(\w+)'", condition)
    assert match, f"unsupported condition {condition}"
    value = context["steps"].get(match.group(1), {}).get(match.group(2))
    return not failed and value == match.group(3)


def _outputs(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        key, _, value = line.partition("=")
        values[key] = value
    return values


def run_action(
    box: Sandbox,
    inputs: Mapping[str, str],
    *,
    action: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> ActionRun:
    """Execute a composite action's steps the way the runner does.

    Args:
        box: Sandbox.
        inputs: Action inputs (defaults from action.yml fill the rest).
        action: Action directory; defaults to the copied review action.
        env: Caller step environment; defaults to the sandbox's.

    Returns:
        Outputs, step results, summary and log.
    """
    directory = action or box.action_repo / "actions" / "review"
    spec = yaml.safe_load((directory / "action.yml").read_text())
    defaults = {
        name: str(meta.get("default", "")) for name, meta in spec["inputs"].items()
    }
    context: dict[str, Any] = {
        "inputs": {**defaults, **inputs},
        "steps": {},
        "runner_temp": box.runner_temp,
    }
    summary = box.root / "summary.md"
    summary.write_text("")
    caller = dict(box.env if env is None else env)
    returncodes: dict[str, int] = {}
    step_env: dict[str, dict[str, str]] = {}
    log: list[str] = []
    failed = False
    for index, step in enumerate(spec["runs"]["steps"]):
        name = step.get("id", f"step{index}")
        if not _condition(step.get("if"), context, failed) or "uses" in step:
            continue
        output = box.root / f"output-{name}"
        output.write_text("")
        local = {
            k: _substitute(str(v), context) for k, v in (step.get("env") or {}).items()
        }
        merged = {
            **caller,
            **local,
            "GITHUB_ACTION_PATH": str(directory),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(summary),
        }
        step_env[name] = merged
        script = box.root / f"step-{name}.sh"
        # The runner's system interpreter is the test's own Python here; the
        # path is still absolute, so nothing on PATH is consulted.
        script.write_text(step["run"].replace(SYSTEM_PYTHON, sys.executable))
        argv = [part.replace("{0}", str(script)) for part in step["shell"].split()]
        completed = subprocess.run(  # nosec B603 - action.yml shell line, shell=False
            argv,
            env=merged,
            cwd=box.workspace,
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        log.append(completed.stdout + completed.stderr)
        returncodes[name] = completed.returncode
        failed = failed or completed.returncode != 0
        context["steps"][name] = _outputs(output)
    outputs = {
        key: _substitute(meta["value"], context)
        for key, meta in spec["outputs"].items()
    }
    return ActionRun(
        outputs=outputs,
        steps=context["steps"],
        returncodes=returncodes,
        summary=summary.read_text(),
        log="\n".join(log),
        step_env=step_env,
    )
