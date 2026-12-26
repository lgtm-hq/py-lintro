"""Inputs, verdicts and isolation of the check action's lintro step (#3665)."""

from __future__ import annotations

import json
import platform
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that

from actions._lib import runtime
from actions.check import check, comment
from actions.check.tests import self_test
from lintro import __version__
from tests.unit.review_action.harness import (
    REPO_ROOT,
    FakeGitHub,
    Sandbox,
    run_action,
)

ACTION = REPO_ROOT / "actions" / "check"
_WORKFLOW = (REPO_ROOT / ".github/workflows/check-action-pr.yml").read_text(
    encoding="utf-8",
)
_CASES = {
    "pass": ("clean", "ruff"),
    "findings": ("dirty", "ruff"),
    "usage-error": ("clean", "no-such-tool"),
    "no-verdict": ("broken", "ruff"),
}


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """Return valid inputs over a small workspace."""
    self_test.prepare(tmp_path / "ws")
    return {
        "GITHUB_WORKSPACE": str(tmp_path / "ws"),
        "RUNNER_TEMP": str(tmp_path),
        "INPUT_MODE": "check",
        "INPUT_WORKING_DIRECTORY": "clean",
        "INPUT_PATHS": "a.py\n",
        "INPUT_TOOLS": "ruff, osv_scanner",
        "INPUT_TOOL_OPTIONS": "ruff:select=E|F,mypy:timeout=120",
        "INPUT_CONFIG": "",
        "INPUT_RUNTIME": "image",
        "INPUT_COMMENT": "false",
        "INPUT_COMMENT_KEY": "default",
        "INPUT_COMMENT_STATUS": "disabled",
    }


def test_action_contract() -> None:
    """Inputs cross the shell boundary as env, and only one step sees the token."""
    action = yaml.safe_load((ACTION / "action.yml").read_text(encoding="utf-8"))
    used = set(re.findall(r"inputs\.([\w-]+)", str(action["runs"])))
    assert_that(used).is_equal_to(set(action["inputs"]))
    assert_that(set(action["outputs"])).is_equal_to(
        {
            "verdict",
            "exit-code",
            "report-path",
            "comment-body-path",
            "comment-status",
            "comment-url",
            "lintro-version",
            "lintro-source",
            "lintro-digest",
        },
    )
    assert_that(action["outputs"]["lintro-digest"]["value"]).is_equal_to(
        "${{ steps.run.outputs.lintro-digest }}",
    )
    steps = action["runs"]["steps"]
    for step in steps:
        assert_that(step["run"]).matches(
            r'^/usr/bin/python3 -I -S -B "\$GITHUB_ACTION_PATH/\w+\.py"$',
        )
    holders = [step["id"] for step in steps if "INPUT_TOKEN" in step["env"]]
    assert_that(holders).is_equal_to(["comment"])
    assert_that(steps[0]["id"]).is_equal_to("comment")
    assert_that(check.EXECUTED).is_equal_to(comment.EXECUTED)


@pytest.mark.parametrize("mode", ["check", "format"])
@pytest.mark.parametrize("verdict", list(_CASES))
def test_verdicts(box: Sandbox, mode: str, verdict: str) -> None:
    """Real lintro gives every verdict; format leaves the tree byte-identical."""
    self_test.prepare(box.workspace)
    directory, tools = _CASES[verdict]
    run = run_action(
        box,
        {
            "mode": mode,
            "runtime": "bare",
            "working-directory": directory,
            "tools": tools,
        },
        action=box.action_repo / "actions" / "check",
    )
    code = int(self_test.CODES[verdict])
    assert_that(run.outputs["verdict"]).is_equal_to(verdict)
    assert_that(run.outputs["exit-code"]).is_equal_to(str(code))
    assert_that(run.returncodes).is_equal_to({"comment": 0, "run": code})
    assert_that(run.outputs["comment-status"]).is_equal_to("disabled")
    heading, _, body = run.summary.partition("### ")
    assert_that(heading).starts_with("Lintro ")
    assert_that(heading).contains(" · preprovisioned (bare)\n")
    assert_that(body).starts_with(f"Lintro {mode}: {verdict}\n")
    assert_that(run.outputs["lintro-source"]).is_equal_to("preprovisioned (bare)")
    assert_that(run.outputs["lintro-version"]).is_equal_to(__version__)
    assert_that(run.outputs["lintro-digest"]).is_empty()
    posted = Path(run.outputs["comment-body-path"]).read_text(encoding="utf-8")
    assert_that(posted).does_not_contain("preprovisioned")
    assert_that(run.summary.count("### Lintro")).is_equal_to(1)
    body = Path(run.outputs["comment-body-path"]).read_text(encoding="utf-8")
    assert_that(body).starts_with(f"<!-- lintro-{mode}:default -->\n")
    if verdict == "findings":
        assert_that(body).contains("`dirty/a.py:1` `ruff/F401`")
    if verdict == "no-verdict":
        assert_that(body).contains("**Skipped or incomplete**", "`ruff failed`")
        assert_that(run.log).contains("invalid type")
    if mode == "format":
        assert_that(self_test.tree(box.workspace)).is_equal_to(self_test.FIXTURES)


def test_missing_tool_is_no_verdict(box: Sandbox) -> None:
    """Strict missing-tool handling is always on and the gap is shown."""
    (box.workspace / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    run = run_action(
        box,
        {"runtime": "bare", "tools": "hadolint"},
        action=box.action_repo / "actions" / "check",
    )
    assert_that(run.outputs["verdict"]).is_equal_to("no-verdict")
    assert_that(run.summary).contains("**Skipped or incomplete**", "`hadolint`")


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("MODE", "fix", "mode"),
        ("RUNTIME", "ghcr.io/other/image:latest", "runtime"),
        ("COMMENT", "yes", "comment"),
        ("COMMENT_KEY", "a --> b", "comment-key"),
        ("WORKING_DIRECTORY", "../", "working-directory"),
        ("WORKING_DIRECTORY", "clean/a.py", "directory"),
        ("PATHS", "", "paths"),
        ("PATHS", "a.py\n--fix", "dash"),
        ("PATHS", ",", "one per line"),
        ("PATHS", "/etc", "paths"),
        ("PATHS", "../dirty", "paths"),
        ("PATHS", "escape", "paths"),
        ("PATHS", "missing.py", "paths"),
        ("CONFIG", "../../secret.yaml", "config"),
        ("TOOLS", "ruff,--fix", "tools"),
        ("TOOLS", "Ruff", "tools"),
        ("TOOLS", "ruff;id", "tools"),
        ("TOOL_OPTIONS", "ruff.timeout=3", "tool-options"),
        ("TOOL_OPTIONS", "--fix", "tool-options"),
    ],
)
def test_refused_inputs(
    env: dict[str, str],
    tmp_path: Path,
    name: str,
    value: str,
    message: str,
) -> None:
    """Every unsafe or silently ignored value is an error before lintro runs."""
    (tmp_path / "ws" / "clean" / "escape").symlink_to(tmp_path)
    env[f"INPUT_{name}"] = value
    with pytest.raises(ValueError, match=message):
        check.parse(env)


def test_arguments(env: dict[str, str]) -> None:
    """Format is always a dry run, and paths cannot become options."""
    assert_that(check.arguments(check.parse(env), "r.json")).is_equal_to(
        [
            "chk",
            *("--exit-code-detail", "--strict-missing-tools", "--no-art", "--yes"),
            *("--output-format=json", "--output=r.json"),
            *("--tools=ruff,osv_scanner",),
            *("--tool-options=ruff:select=E|F,mypy:timeout=120", "--", "a.py"),
        ],
    )
    env["INPUT_MODE"] = "format"
    formatted = check.arguments(check.parse(env), "r.json")
    assert_that(formatted[:2]).is_equal_to(["fmt", "--dry-run"])


def _fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    docker = tmp_path / "bin" / "docker"
    docker.parent.mkdir()
    docker.write_text(f'#!/bin/sh\necho "$@" >>"{tmp_path}/calls"\n{body}\n')
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{docker.parent}:/usr/bin:/bin")


@pytest.mark.parametrize(
    ("system", "docker", "reason"),
    [
        ("Linux", None, "needs Docker"),
        ("Darwin", "exit 0", "needs Linux"),
        ("Linux", '[ "$1" != pull ]', "Could not pull"),
        ("Linux", '[ "$1" = pull ] || exit 125', "no readable report"),
        ("Linux", '[ "$1" = pull ] || exit 1', "no readable report"),
        ("Linux", "exit 0", "no readable report"),
    ],
)
def test_image_never_falls_back(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    docker: str | None,
    reason: str,
) -> None:
    """Without the image, or without its report, there is no verdict."""
    _fake_docker(tmp_path, monkeypatch, docker or "")
    monkeypatch.setattr(platform, "system", lambda: system)
    if docker is None:
        monkeypatch.setenv("PATH", str(tmp_path))
    work = tmp_path / "work"
    work.mkdir()
    outcome = check._attempt(env, work)
    assert_that(outcome.code).is_equal_to(3)
    assert_that(outcome.reason).contains(reason)


def test_pull_output_cannot_issue_commands(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """What docker pull prints is shown only while commands are stopped."""
    _fake_docker(tmp_path, monkeypatch, "echo ::error::from-docker\nexit 1")
    for name in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        env[name] = str(tmp_path / name)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert_that(check.main()).is_equal_to(3)
    shown = capsys.readouterr().out
    stop, end = re.findall(r"^::(?:stop-commands::)?([0-9a-f]{64})", shown, re.M)
    assert_that(stop).is_equal_to(end)
    inside = shown.split(f"::stop-commands::{stop}")[1].split(f"::{stop}::")[0]
    assert_that(inside).contains("::error::from-docker")
    assert_that(shown.count("from-docker")).is_equal_to(1)


@pytest.mark.parametrize("status", ["refused", "failed", ""])
def test_only_a_known_safe_status_runs_lintro(
    env: dict[str, str],
    tmp_path: Path,
    status: str,
) -> None:
    """A refusal, an unanswered test or a silent comment step stops the run."""
    env["INPUT_COMMENT_STATUS"] = status
    outcome = check._attempt(env, tmp_path)
    assert_that(outcome.code).is_equal_to(3)
    assert_that(outcome.reason).contains("did not run")
    assert_that((tmp_path / check.EXECUTED).exists()).is_false()


def test_failed_copy_is_removed(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A copy that stops halfway, as on a full disk, leaves nothing behind."""

    def partial(source: Path, target: Path, **_: object) -> None:
        (target / source.name).mkdir(parents=True)
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copytree", partial)
    env["INPUT_MODE"] = "format"
    work = tmp_path / "work"
    work.mkdir()
    outcome = check._attempt(env, work)
    assert_that(outcome.code).is_equal_to(3)
    assert_that([path.name for path in work.iterdir()]).is_equal_to(["out"])


@pytest.mark.parametrize(
    "link",
    ["absolute-file", "absolute-directory", "relative", "dangling", "chain"],
)
def test_format_refuses_a_link_out_of_the_copy(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    link: str,
) -> None:
    """A tool never gets a path through which it could write the checkout."""
    workspace = tmp_path / "ws"
    original = workspace / "clean" / "a.py"
    lintro = tmp_path / "bin" / "lintro"
    lintro.parent.mkdir()
    # Writes through whatever the copy holds, as a formatter cache would.
    lintro.write_text(
        '#!/bin/sh\nfor f in linked linked/a.py; do echo changed >"$f"; done\n',
        encoding="utf-8",
    )
    lintro.chmod(0o755)
    monkeypatch.setenv("PATH", f"{lintro.parent}:/usr/bin:/bin")
    planted = workspace / "clean" / "linked"
    if link == "absolute-file":
        planted.symlink_to(original)
    elif link == "absolute-directory":
        planted.symlink_to(workspace / "clean")
    elif link == "relative":
        planted.symlink_to("../../../../ws/clean/a.py")
    elif link == "dangling":
        planted.symlink_to(workspace / "clean" / "new-cache")
    else:
        (workspace / "clean" / "hop").symlink_to(original)
        planted.symlink_to("hop")
    before = self_test.tree(workspace)
    env["INPUT_MODE"], env["INPUT_RUNTIME"] = "format", "bare"
    work = tmp_path / "work"
    work.mkdir()
    outcome = check._attempt(env, work)
    assert_that(outcome.code).is_equal_to(3)
    assert_that(outcome.reason).contains("symbolic link")
    assert_that(outcome.log).contains("clean/")
    assert_that(self_test.tree(workspace)).is_equal_to(before)
    assert_that((workspace / "clean" / "new-cache").exists()).is_false()
    assert_that([path.name for path in work.iterdir()]).is_equal_to(["out"])


def test_format_keeps_links_inside_the_copy(
    env: dict[str, str],
    tmp_path: Path,
) -> None:
    """A relative link within the workspace points into the copy and is kept."""
    del env
    (tmp_path / "ws" / "clean" / "alias.py").symlink_to("a.py")
    target = tmp_path / "copy"
    check.copy_workspace((tmp_path / "ws").resolve(), target)
    alias = target / "clean" / "alias.py"
    assert_that(alias.is_symlink()).is_true()
    assert_that(alias.resolve()).is_equal_to((target / "clean" / "a.py").resolve())


def test_not_run_reasons_are_shown() -> None:
    """A tool that declined says why, instead of reading as having no files."""
    idle = {"status": "not_run"}
    results = [
        {**idle, "tool": "ruff", "not_run_reason": "No files matched"},
        {**idle, "tool": "mypy", "not_run_reason": "No files matched"},
        {**idle, "tool": "import-linter", "not_run_reason": "No contracts"},
    ]
    outcome = check.Outcome(code=0, report={"results": results})
    body = check.render(outcome, "check", "bare", "a" * 40)
    assert_that(body).contains(
        "- `ruff`, `mypy`: `No files matched`\n",
        "- `import-linter`: `No contracts`\n",
    )
    assert_that(body).does_not_contain("Nothing to check")


@pytest.mark.parametrize(
    ("event", "head", "expected"),
    [
        ("pull_request", "a" * 40, "a" * 40),
        ("pull_request", "a\nb", "b" * 40),
        ("pull_request", None, "b" * 40),
        ("pull_request_target", "a" * 40, "b" * 40),
        ("push", None, "b" * 40),
    ],
)
def test_named_commit(
    tmp_path: Path,
    event: str,
    head: str | None,
    expected: str,
) -> None:
    """The result names the pull request head, not the temporary merge commit."""
    path = tmp_path / "event.json"
    payload = {"pull_request": {"head": {"sha": head}}} if head else {}
    path.write_text(json.dumps(payload), encoding="utf-8")
    env = {
        "GITHUB_EVENT_NAME": event,
        "GITHUB_EVENT_PATH": str(path),
        "GITHUB_SHA": "b" * 40,
    }
    assert_that(check.commit(env)).is_equal_to(expected)


@pytest.mark.parametrize(("mode", "install"), [("check", "1"), ("format", "0")])
def test_image_command(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    install: str,
) -> None:
    """Only the manifest's digest runs, unprivileged and without any secret."""
    report = json.dumps({"results": [{"tool": "ruff", "status": "ok"}]})
    _fake_docker(
        tmp_path,
        monkeypatch,
        f'[ "$1" = pull ] || echo \'{report}\' >"{tmp_path}/work/out/report.json"',
    )
    env["INPUT_MODE"] = mode
    monkeypatch.setenv("GITHUB_TOKEN", "not-forwarded")
    (tmp_path / "work").mkdir()
    assert_that(check._attempt(env, tmp_path / "work").code).is_equal_to(0)
    pull, probe, run = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert_that(probe).contains("--network=none", " / --version")
    assert_that(probe).does_not_contain(":/code")
    pins = json.loads(runtime.MANIFEST.read_text(encoding="utf-8"))
    image = f"ghcr.io/lgtm-hq/py-lintro@{pins['app_digest']}"
    assert_that(pull).is_equal_to(f"pull --quiet {image}")
    assert_that(run).contains(image, "--cap-drop=ALL", "--user=")
    assert_that(run).contains(f"-e LINTRO_AUTO_INSTALL_DEPS={install} ")
    assert_that(run).contains(f"/code/clean {'chk' if mode == 'check' else 'fmt'}")
    for text in ("TOKEN", "docker.sock", "--privileged"):
        assert_that(run).does_not_contain(text)
    assert_that((tmp_path / check.EXECUTED).exists()).is_true()


@pytest.mark.parametrize("observed", ["", "9.9.9"])
def test_image_provenance(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    observed: str,
) -> None:
    """The record names the pinned digest, and any version that disagrees."""
    # The probe prints a version; the run itself then dies without a report.
    probe = f"echo python -m lintro, version {observed}" if observed else "exit 1"
    _fake_docker(
        tmp_path,
        monkeypatch,
        f'[ "$1" = pull ] && exit 0\ncase "$*" in *--version) {probe};; *) exit 1;; esac',
    )
    env["GITHUB_STEP_SUMMARY"] = str(tmp_path / "summary")
    env["GITHUB_OUTPUT"] = str(tmp_path / "output")
    (tmp_path / "work").mkdir()
    assert_that(check._attempt(env, tmp_path / "work").code).is_equal_to(3)
    pins = json.loads(runtime.MANIFEST.read_text(encoding="utf-8"))
    summary = (tmp_path / "summary").read_text(encoding="utf-8")
    version = observed or pins["lintro"]
    assert_that(summary).starts_with(f"Lintro {version} · action manifest · ")
    assert_that(summary).contains(pins["app_digest"])
    assert_that("**warning:**" in summary).is_equal_to(bool(observed))
    output = (tmp_path / "output").read_text(encoding="utf-8")
    assert_that(output).contains(f"lintro-digest={pins['app_digest']}\n")


@pytest.mark.parametrize(
    ("digest", "docker", "source"),
    [
        (None, "exit 0", "rejected"),
        ("sha256:abc", "exit 0", "rejected"),
        ("sha256:" + "a" * 64 + "\nverdict=pass", "exit 0", "rejected"),
        ("sha256:" + "a" * 64, "exit 1", "not run (skipped)"),
    ],
    ids=["missing", "short", "injected", "pull-failed"],
)
def test_no_digest_without_a_resolved_image(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    digest: str | None,
    docker: str,
    source: str,
) -> None:
    """A missing or invalid pin, or a failed pull, publishes no image digest."""
    pins = json.loads(runtime.MANIFEST.read_text(encoding="utf-8"))
    pins["app_digest"] = digest
    if digest is None:
        del pins["app_digest"]
    manifest = tmp_path / "runtime.json"
    manifest.write_text(json.dumps(pins), encoding="utf-8")
    monkeypatch.setattr(runtime, "MANIFEST", manifest)
    _fake_docker(tmp_path, monkeypatch, docker)
    for target in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        env[target] = str(tmp_path / target)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert_that(check.main()).is_equal_to(3)
    output = (tmp_path / "GITHUB_OUTPUT").read_text(encoding="utf-8")
    assert_that(output).contains(f"lintro-source={source}\n")
    assert_that(output).does_not_contain("lintro-digest")
    assert_that(output).does_not_contain("sha256:")
    summary = (tmp_path / "GITHUB_STEP_SUMMARY").read_text(encoding="utf-8")
    assert_that(summary).does_not_contain("sha256:")


@pytest.mark.parametrize(
    ("name", "value"),
    [("INPUT_COMMENT_STATUS", "refused"), ("INPUT_COMMENT_STATUS", "disabled")],
)
def test_no_run_is_recorded(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
) -> None:
    """A refusal or a missing runtime still says that lintro did not run."""
    env[name] = value
    env["INPUT_RUNTIME"] = "bare"
    for target in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
        env[target] = str(tmp_path / target)
    for key, item in env.items():
        monkeypatch.setenv(key, item)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert_that(check.main()).is_equal_to(3)
    summary = (tmp_path / "GITHUB_STEP_SUMMARY").read_text(encoding="utf-8")
    assert_that(summary).starts_with("Lintro · not run (skipped)\n")
    output = (tmp_path / "GITHUB_OUTPUT").read_text(encoding="utf-8")
    assert_that(output).contains("lintro-source=not run (skipped)\n")


def test_bare_tools_get_no_credentials(
    env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Credentials and runner command files never reach repository code."""
    lintro = tmp_path / "bin" / "lintro"
    lintro.parent.mkdir()
    lintro.write_text("#!/bin/sh\nenv\nexit 3\n", encoding="utf-8")
    lintro.chmod(0o755)
    monkeypatch.setenv("PATH", f"{lintro.parent}:/usr/bin:/bin")
    for name in ("MY_TOKEN", "GITHUB_ENV", "GITHUB_OUTPUT", "LINTRO_PROFILE", "KEPT"):
        monkeypatch.setenv(name, "value")
    env["INPUT_RUNTIME"] = "bare"
    (tmp_path / "work").mkdir()
    log = check._attempt(env, tmp_path / "work").log
    names = {line.partition("=")[0] for line in log.splitlines()}
    assert_that(names).contains("KEPT", "LINTRO_GLOBAL_CONFIG")
    for name in ("MY_TOKEN", "GITHUB_ENV", "GITHUB_OUTPUT", "LINTRO_PROFILE"):
        assert_that(names).does_not_contain(name)


def test_report_link_is_removed(tmp_path: Path) -> None:
    """A planted link is neither read nor left for an artifact upload."""
    secret = tmp_path / "secret"
    secret.write_text('{"results": []}', encoding="utf-8")
    report = tmp_path / "report.json"
    report.symlink_to(secret)
    assert_that(check.read_report(report)).is_none()
    assert_that(report.is_symlink()).is_false()
    assert_that(check.read_report(secret)).is_equal_to({"results": []})


def test_unprintable_report_text_is_replaced(tmp_path: Path) -> None:
    """A lone surrogate cannot crash the action before it reports a verdict."""
    report = tmp_path / "report.json"
    report.write_text(r'{"results": [{"tool": "a\ud800"}]}', encoding="utf-8")
    assert_that(check.read_report(report)).is_equal_to({"results": [{"tool": "a?"}]})


def test_body_is_bounded_and_inert() -> None:
    """Hostile report values stay in code spans and the body stays small."""
    evil = (
        "`@org/team` <!-- lintro-ai-review --> ![x](https://e.example)\n# h |"
        " </details> \x1b[31m\x07\u202e\r::error::x #1 "
    ) * 40
    issue = {"file": evil, "line": evil, "code": evil, "message": evil}
    # Distinct texts, so deduplication cannot hide an unbounded list.
    texts = [f"{index} {evil}" for index in range(300)]
    bad: list[Any] = [None, 1, "x", [], {"summary": 1, "message": ["x"]}]
    notes = [{"summary": text, "message": text} for text in texts]
    diagnostics = [
        {"path": text, "line": 10**30, "rule_id": text, "type": text, "message": text}
        for text in texts
    ]
    result: dict[str, Any] = {
        "tool": evil,
        "status": evil,
        "issues_count": evil,
        "incomplete_reason": evil,
        "skip_reason": f"a {evil}",
        "unavailable_reason": f"b {evil}",
        "residual_unknown_reason": f"c {evil}",
        "parse_failures_count": 10**30,
        "baselined_count": 10**30,
        "metadata": {
            "notes": bad + notes,
            "suppressions": bad + [{"status": "expired"}, {"status": "stale"}] * 500,
        },
        "diagnostics": bad + diagnostics,
        "issues": [issue] * 500,
    }
    idle = [
        {"tool": evil, "status": "not_run", "not_run_reason": text} for text in texts
    ]
    report = {
        "results": [result] * 70 + idle,
        "diagnostics": bad
        + [
            {"code": text, "location": text, "message": text, "suggestion": text}
            for text in texts
        ],
        "summary": {
            "total_baselined": 10**30,
            "timeout_budget_warnings": bad + [{"message": text} for text in texts],
        },
    }
    outcome = check.Outcome(code=3, reason="r", report=report)
    body = check.render(outcome, "check", "image", "a" * 40)
    assert_that(len(body)).is_less_than(55_000)
    # The poster lengthens what it makes inert, and cuts at 60,000.
    assert_that(len(comment._LIVE.sub("\\g<0> ", body))).is_less_than(60_000)
    assert_that(body).contains(
        "**Skipped or incomplete**",
        "**Not run**",
        "**Notes**",
        "**Warnings**",
        "**Baseline and suppressions**",
        "- … and ",
        "findings</summary>",
    )
    assert_that(body).does_not_match("[\x00-\x09\x0b-\x1f\x7f-\x9f\u202e]")
    outside = re.sub(r"`[^`\n]*`", "", body)
    for text in ("@", "<!--", "![", "# h", "::error", "#1"):
        assert_that(outside).does_not_contain(text)


def test_pull_request_job() -> None:
    """The self-test is read-only, holds no secret and covers each verdict."""
    workflow = yaml.safe_load(_WORKFLOW)
    job = workflow["jobs"]["fixtures"]
    for text in ("secrets.", "pull_request_target"):
        assert_that(_WORKFLOW).does_not_contain(text)
    assert_that(workflow["permissions"]).is_empty()
    assert_that(job["permissions"]).is_equal_to({"contents": "read"})
    steps = {step["id"]: step["with"] for step in job["steps"] if "id" in step}
    cases = {
        verdict: (inputs["working-directory"].split("/")[1], inputs["tools"])
        for verdict, inputs in steps.items()
    }
    unknown_tool = cases.pop("usage-error")
    assert_that(unknown_tool[0]).is_equal_to("clean")
    expected = {k: v for k, v in _CASES.items() if k != "usage-error"}
    assert_that(cases).is_equal_to(expected)


def test_pull_request_poster_job() -> None:
    """A real read-only token is sent to post, in a job that runs no lintro."""
    job = yaml.safe_load(_WORKFLOW)["jobs"]["poster"]
    assert_that(set(job["permissions"].values())).is_equal_to({"read"})
    used = [s["with"] for s in job["steps"] if s.get("uses", "").startswith("./")]
    assert_that([given["mode"] for given in used]).is_equal_to(["comment"])
    marker = f"<!-- lintro-{used[0]['comment-mode']}:default -->\n"
    assert_that(self_test.FIXTURES["comment.md"]).starts_with(marker)
    outputs = {"comment-status": "forbidden"}
    self_test.verify_poster({"forbidden": {"outcome": "success", "outputs": outputs}})
    outputs["comment-status"] = "failed"
    with pytest.raises(SystemExit, match="green forbidden"):
        self_test.verify_poster(
            {"forbidden": {"outcome": "failure", "outputs": outputs}},
        )


def test_self_test_rejects_a_wrong_verdict(tmp_path: Path, api: FakeGitHub) -> None:
    """The verifier fails on a green non-pass and on a changed tree."""
    del api
    self_test.prepare(tmp_path / "fixtures")
    body = tmp_path / "comment.md"
    body.write_text("<!-- lintro-format:default -->\n", encoding="utf-8")
    steps: dict[str, dict[str, Any]] = {
        verdict: {
            "outcome": "success" if verdict == "pass" else "failure",
            "outputs": {
                "verdict": verdict,
                "exit-code": code,
                "comment-status": "forbidden",
                "comment-body-path": str(body),
            },
        }
        for verdict, code in self_test.CODES.items()
    }
    self_test.verify(steps, "format", tmp_path / "fixtures")
    (tmp_path / "fixtures" / "clean" / ".cache").touch()
    with pytest.raises(SystemExit, match="changed the tree"):
        self_test.verify(steps, "format", tmp_path / "fixtures")
    steps["findings"]["outcome"] = "success"
    with pytest.raises(SystemExit, match="Expected"):
        self_test.verify(steps, "format", tmp_path / "fixtures")
