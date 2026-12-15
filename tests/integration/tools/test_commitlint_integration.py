"""Integration tests for the commitlint tool (commit-message linter).

These tests exercise the real ``commitlint`` binary against throwaway git
repositories. They are skipped when ``commitlint`` or ``git`` is unavailable.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - test helper, fixed args, no shell
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.enums.commitlint_message_source import STDIN_MESSAGE_OPTION
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.commitlint.commitlint_issue import CommitlintIssue
from lintro.plugins import ToolRegistry
from lintro.utils.execution.exit_codes import has_no_verdict
from lintro.utils.result_reason import incomplete_reason
from tests.integration._tools import in_tools_image, require_tool
from tests.test_samples_helpers import sample_path

_SELF_CONTAINED_CONFIG = (
    "module.exports = {\n"
    "  rules: {\n"
    "    'type-empty': [2, 'never'],\n"
    "    'subject-empty': [2, 'never'],\n"
    "  },\n"
    "};\n"
)

# The standard preset, exactly as a repository without Node dependencies
# writes it.
_PRESET_CONFIG = "module.exports = { extends: ['@commitlint/config-conventional'] };\n"

# The bundled preset is a property of the lintro image (install-tools.sh
# --docker pins it beside the CLI); a laptop's commitlint need not carry it.
requires_tools_image = pytest.mark.skipif(
    not in_tools_image(),
    reason="the bundled commitlint preset is only guaranteed in the lintro image",
)

pytestmark = [
    require_tool("commitlint"),
    require_tool("git"),
]


def _git(repo: Path, *args: str) -> None:
    """Run a git command inside a repository.

    Args:
        repo: Repository working directory.
        *args: Git arguments.
    """
    subprocess.run(  # nosec B603 B607 - fixed argv run against git in a controlled test; binary name resolved from PATH, not attacker-controlled; shell=False, no user shell input
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )


def _init_repo(repo: Path, *, config: str | None) -> None:
    """Initialise a git repository with an optional commitlint config.

    Args:
        repo: Directory to initialise.
        config: commitlint config JS source, or None for no config.
    """
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    if config is not None:
        (repo / "commitlint.config.js").write_text(config, encoding="utf-8")


def _sample_message(name: str) -> str:
    """Load a commitlint sample message.

    Args:
        name: Filename under the commitlint git sample directory.

    Returns:
        Commit message text with fixture leading/trailing whitespace removed.
    """
    return (
        sample_path("tools", "git", "commitlint", name)
        .read_text(
            encoding="utf-8",
        )
        .strip()
    )


def test_commitlint_detects_bad_last_commit(tmp_path: Path) -> None:
    """Commitlint flags a non-conventional last commit message."""
    _init_repo(tmp_path, config=_SELF_CONTAINED_CONFIG)
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-m", _sample_message("commitlint_violations.txt"))

    tool = ToolRegistry.get("commitlint")
    tool.exclude_patterns = []
    result: ToolResult = tool.check([str(tmp_path)], {})

    assert_that(result.name).is_equal_to("commitlint")
    assert_that(result.success).is_false()
    assert_that(result.issues_count > 0).is_true()
    issues = [i for i in (result.issues or []) if isinstance(i, CommitlintIssue)]
    assert_that([i.rule for i in issues]).contains("subject-empty")


def test_commitlint_passes_conventional_commit(tmp_path: Path) -> None:
    """Commitlint accepts a conventional last commit message."""
    _init_repo(tmp_path, config=_SELF_CONTAINED_CONFIG)
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-m", _sample_message("commitlint_clean.txt"))

    tool = ToolRegistry.get("commitlint")
    tool.exclude_patterns = []
    result: ToolResult = tool.check([str(tmp_path)], {})

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def test_commitlint_skips_without_config(tmp_path: Path) -> None:
    """Commitlint is skipped (non-error) when no config is present."""
    _init_repo(tmp_path, config=None)
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-m", "anything at all")

    tool = ToolRegistry.get("commitlint")
    tool.exclude_patterns = []
    result: ToolResult = tool.check([str(tmp_path)], {})

    assert_that(result.skipped).is_true()
    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)


def _commit_and_check(repo: Path, message: str) -> ToolResult:
    """Commit ``message`` in ``repo`` and lint it through the commitlint plugin.

    Args:
        repo: Repository whose commitlint config is already written.
        message: Commit message to create and lint.

    Returns:
        The plugin's result for the repository's last commit.
    """
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)

    tool = ToolRegistry.get("commitlint")
    tool.exclude_patterns = []
    return tool.check([str(repo)], {})


@requires_tools_image
@pytest.mark.parametrize(
    "message",
    ["feat!: x", "chore(scope)!: y", "fix(parser)!: handle empty input"],
)
def test_standard_preset_accepts_breaking_marker_without_node_modules(
    tmp_path: Path,
    registry_requests: list[str],
    message: str,
) -> None:
    """A repo with no node_modules lints the ``!`` marker with the bundled preset.

    When ``node`` was Bun, bun auto-installed the latest preset into its cache
    and crashed loading that copy's own dependency (#3601); under real Node.js
    the pinned preset installed beside the CLI answers, with no registry
    request.

    Args:
        tmp_path: Pytest temporary directory.
        registry_requests: Paths requested from the recording registry.
        message: Breaking-change commit message that must pass.
    """
    _init_repo(tmp_path, config=_PRESET_CONFIG)

    result = _commit_and_check(tmp_path, message)

    assert_that(result.output).is_none()
    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_equal_to(0)
    assert_that(registry_requests).is_empty()


@requires_tools_image
def test_standard_preset_still_rejects_bad_message_without_node_modules(
    tmp_path: Path,
    registry_requests: list[str],
) -> None:
    """The bundled preset keeps its rules: a non-conventional message fails.

    Args:
        tmp_path: Pytest temporary directory.
        registry_requests: Paths requested from the recording registry.
    """
    _init_repo(tmp_path, config=_PRESET_CONFIG)

    result = _commit_and_check(tmp_path, "updated stuff")

    issues = [i for i in (result.issues or []) if isinstance(i, CommitlintIssue)]
    assert_that(result.success).is_false()
    assert_that([i.rule for i in issues]).contains("type-empty", "subject-empty")
    assert_that(registry_requests).is_empty()


@requires_tools_image
def test_repo_node_modules_preset_wins_over_the_bundled_one(
    tmp_path: Path,
    registry_requests: list[str],
) -> None:
    """A repo that ships its own preset keeps using it, not the bundled copy.

    The repo's ``@commitlint/config-conventional`` is a stand-in that only
    admits the type ``zzz``; ``feat`` passes the bundled preset, so a failure on
    ``type-enum`` can only come from the repo's copy having been resolved.

    Args:
        tmp_path: Pytest temporary directory.
        registry_requests: Paths requested from the recording registry.
    """
    _init_repo(tmp_path, config=_PRESET_CONFIG)
    preset = tmp_path / "node_modules" / "@commitlint" / "config-conventional"
    preset.mkdir(parents=True)
    (preset / "package.json").write_text(
        json.dumps(
            {"name": "@commitlint/config-conventional", "version": "0.0.0"},
        ),
        encoding="utf-8",
    )
    (preset / "index.js").write_text(
        "module.exports = { rules: { 'type-enum': [2, 'always', ['zzz']] } };\n",
        encoding="utf-8",
    )

    result = _commit_and_check(tmp_path, "feat: add a thing")

    issues = [i for i in (result.issues or []) if isinstance(i, CommitlintIssue)]
    assert_that(result.success).is_false()
    assert_that([i.rule for i in issues]).contains("type-enum")
    assert_that(registry_requests).is_empty()


# --- stdin mode (#3620) ------------------------------------------------------
#
# These lint one message piped to commitlint in a directory that is not a git
# repository, exactly as ``lintro chk`` hands it over.


def _lint_stdin(project: Path, message: bytes) -> ToolResult:
    """Lint ``message`` in stdin mode inside ``project``.

    Args:
        project: Directory holding the commitlint config, not a git repo.
        message: The bytes lintro read from its stdin.

    Returns:
        The plugin's result.
    """
    # A private copy, as a run uses: options set on the registry's shared
    # instance would put every later test in stdin mode.
    tool = ToolRegistry.get("commitlint").copy_for_execution()
    tool.set_options(message_from="stdin")
    tool.options[STDIN_MESSAGE_OPTION] = message
    return tool.check([str(project)], {})


def _stdin_project(tmp_path: Path, config: str | None) -> Path:
    """Create a project directory outside any git repository.

    Args:
        tmp_path: Pytest temporary directory.
        config: commitlint config source, or None for no config.

    Returns:
        The project directory.
    """
    project = tmp_path / "message-only"
    project.mkdir()
    if config is not None:
        (project / "commitlint.config.js").write_text(config, encoding="utf-8")
    return project


@pytest.mark.parametrize(
    "message",
    [
        b"feat: add x\n\nfirst body line\nsecond body line\n",
        b"feat: add x\r\n\r\nbody\r\n",
        b"feat: add x\n\n# a line starting with a hash\n",
        # The self-contained config has no conventional parser preset, so
        # the footer form is used rather than the ``feat!:`` marker.
        b"feat: drop y\n\nBREAKING CHANGE: y is gone\n",
    ],
    ids=["multiline", "crlf", "hash-line", "breaking-footer"],
)
def test_stdin_message_passes_outside_a_git_repository(
    tmp_path: Path,
    message: bytes,
) -> None:
    """A conventional message passes with no repository around it.

    Args:
        tmp_path: Pytest temporary directory.
        message: The piped message.
    """
    project = _stdin_project(tmp_path, _SELF_CONTAINED_CONFIG)

    result = _lint_stdin(project, message)

    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_zero()


def test_stdin_message_violation_is_reported(tmp_path: Path) -> None:
    """A non-conventional message fails with commitlint's findings.

    Args:
        tmp_path: Pytest temporary directory.
    """
    project = _stdin_project(tmp_path, _SELF_CONTAINED_CONFIG)

    result = _lint_stdin(project, b"updated stuff\n")

    issues = [i for i in (result.issues or []) if isinstance(i, CommitlintIssue)]
    assert_that(result.success).is_false()
    assert_that([i.rule for i in issues]).contains("subject-empty", "type-empty")
    assert_that(has_no_verdict(result)).is_false()


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        (None, "commitlint config missing: "),
        ("module.exports = {{{ ;\n", "commitlint config failed to load"),
    ],
    ids=["missing-config", "broken-config"],
)
def test_stdin_config_problem_has_no_verdict(
    tmp_path: Path,
    config: str | None,
    reason: str,
) -> None:
    """A missing or unloadable config is an execution failure, not a skip.

    Args:
        tmp_path: Pytest temporary directory.
        config: Config source, or None for none.
        reason: How the incomplete reason starts.
    """
    project = _stdin_project(tmp_path, config)

    result = _lint_stdin(project, b"feat: add x\n")

    assert_that(result.skipped).is_false()
    assert_that(has_no_verdict(result)).is_true()
    assert_that(incomplete_reason(result)).starts_with(reason)


def test_stdin_missing_preset_fails_without_a_registry_request(
    tmp_path: Path,
    registry_requests: list[str],
) -> None:
    """A preset that is not installed fails the run and is never fetched.

    Args:
        tmp_path: Pytest temporary directory.
        registry_requests: Paths requested from the recording registry.
    """
    project = _stdin_project(
        tmp_path,
        "module.exports = { extends: ['@commitlint/lintro-missing-preset'] };\n",
    )

    result = _lint_stdin(project, b"feat: add x\n")

    assert_that(has_no_verdict(result)).is_true()
    assert_that(incomplete_reason(result)).contains(
        "@commitlint/lintro-missing-preset",
    )
    assert_that(registry_requests).is_empty()


# A local plugin whose rules carry a slash, a scope and a dot, as plugin rules
# do, beside a warning-level rule from commitlint itself.
_PLUGIN_RULES_CONFIG = (
    "module.exports = {\n"
    "  plugins: [{ rules: {\n"
    "    'team/subject': (parsed) =>\n"
    "      [!String(parsed.subject || '').includes('bad'), 'bad subject'],\n"
    "    '@scope/x.y_z': () => [false, 'scoped warning'],\n"
    "  } }],\n"
    "  rules: {\n"
    "    'type-empty': [2, 'never'],\n"
    "    'team/subject': [2, 'always'],\n"
    "    '@scope/x.y_z': [1, 'always'],\n"
    "  },\n"
    "};\n"
)

_WARNING_CONFIG = (
    "module.exports = {\n"
    "  rules: {\n"
    "    'type-empty': [2, 'never'],\n"
    "    'body-leading-blank': [1, 'always'],\n"
    "  },\n"
    "};\n"
)

# A config that crashes with text shaped like a violation line.
_REPORT_LIKE_CRASH_CONFIG = (
    'throw new Error("bad config\\n\u2716   config invalid [type-empty]");\n'
)

_THROWING_RULE_CONFIG = (
    "module.exports = {\n"
    "  plugins: [{ rules: { boom: () => { throw new Error('rule exploded'); } } }],\n"
    "  rules: { boom: [2, 'always'] },\n"
    "};\n"
)


def test_stdin_plugin_rule_names_are_findings(tmp_path: Path) -> None:
    """Rule names with a slash, a scope or a dot are violations, not a crash.

    Args:
        tmp_path: Pytest temporary directory.
    """
    project = _stdin_project(tmp_path, _PLUGIN_RULES_CONFIG)

    result = _lint_stdin(project, b"feat: bad thing\n")

    issues = [i for i in (result.issues or []) if isinstance(i, CommitlintIssue)]
    assert_that(has_no_verdict(result)).is_false()
    assert_that(result.success).is_false()
    assert_that([(i.rule, i.level) for i in issues]).is_equal_to(
        [("team/subject", "error"), ("@scope/x.y_z", "warning")],
    )


def test_stdin_warning_alone_passes(tmp_path: Path) -> None:
    """Commitlint exits 0 for warnings, and so does the verdict.

    Args:
        tmp_path: Pytest temporary directory.
    """
    project = _stdin_project(tmp_path, _WARNING_CONFIG)

    result = _lint_stdin(project, b"feat: x\nbody line no blank\n")

    issues = [i for i in (result.issues or []) if isinstance(i, CommitlintIssue)]
    assert_that(result.success).is_true()
    assert_that(result.issues_count).is_zero()
    assert_that([(i.rule, i.level) for i in issues]).is_equal_to(
        [("body-leading-blank", "warning")],
    )


@pytest.mark.parametrize(
    ("config", "error"),
    [
        # The error line itself: Node.js and Bun spell its prefix differently.
        (_REPORT_LIKE_CRASH_CONFIG, "bad config"),
        (_THROWING_RULE_CONFIG, "rule exploded"),
    ],
    ids=["report-like-crash", "throwing-rule"],
)
def test_stdin_crash_is_no_verdict(tmp_path: Path, config: str, error: str) -> None:
    """A crash has no verdict, whatever its error text looks like.

    Args:
        tmp_path: Pytest temporary directory.
        config: Config source that crashes.
        error: Text of the error line the reason quotes.
    """
    project = _stdin_project(tmp_path, config)

    result = _lint_stdin(project, b"feat: add x\n")

    assert_that(has_no_verdict(result)).is_true()
    assert_that(result.issues or []).is_empty()
    assert_that(incomplete_reason(result)).contains(error)


@pytest.mark.parametrize(
    ("config", "message", "expected"),
    [
        (_PLUGIN_RULES_CONFIG, b"feat: bad thing\n", 1),
        (_REPORT_LIKE_CRASH_CONFIG, b"feat: add x\n", 3),
        (_WARNING_CONFIG, b"feat: x\nbody line no blank\n", 0),
    ],
    ids=["plugin-rule-violation", "report-like-crash", "warning-only"],
)
def test_stdin_exit_code_through_lintro_chk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: str,
    message: bytes,
    expected: int,
) -> None:
    """``lintro chk`` exits 1 for a violation, 3 for a crash, 0 for warnings.

    The project is also a git repository and ``--diff`` names a ref that does
    not exist: stdin mode ignores it.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
        config: commitlint config source.
        message: The piped message.
        expected: The detailed exit code.
    """
    from click.testing import CliRunner

    from lintro.cli import cli

    project = _stdin_project(tmp_path, config)
    _git(project, "init", "-q")
    monkeypatch.chdir(project)

    result = CliRunner().invoke(
        cli,
        [
            "chk",
            "--tools",
            "commitlint",
            "--tool-options",
            "commitlint:message_from=stdin",
            "--diff",
            "not-a-ref",
            "--exit-code-detail",
            "--no-art",
            str(project),
        ],
        input=message,
        catch_exceptions=False,
    )

    assert_that(result.exit_code).is_equal_to(expected)


# --- through the image's entrypoint (#3607) ----------------------------------
#
# ``scripts/docker/entrypoint.sh`` moves ``BUN_INSTALL`` to /tmp and puts bun's
# bin directories at the front of PATH for every uid outside the ``tools``
# group. ``docker run --user uid:gid`` starts it as such a uid; a root start
# drops to the owner of /code through ``gosu uid:gid``, which carries no
# supplementary groups. Either way the run reaches bun's raw global commitlint
# link, so it must pass offline without anything in front of it.

_ENTRYPOINT = Path("/usr/local/bin/entrypoint.sh")
_CODE = Path("/code")
_NON_ROOT = "65534:65534"
_ENTRYPOINT_TIMEOUT_SECONDS = 300
_ENV_PROBE = (
    "import os, shutil; "
    "print(os.getuid()); "
    "print(os.environ['BUN_INSTALL']); "
    "print(shutil.which('commitlint'))"
)


def _gosu() -> str:
    """Return gosu for starting the entrypoint, skipping when it cannot.

    Returns:
        Path to gosu.
    """
    gosu = shutil.which("gosu")
    if os.geteuid() != 0 or gosu is None or not _ENTRYPOINT.is_file():
        pytest.skip("needs root, gosu and the image entrypoint")
    return gosu


def _through_entrypoint(
    launch: list[str],
    args: list[str],
    *,
    env: dict[str, str],
    stdin: str = "",
) -> subprocess.CompletedProcess[str]:
    """Run the image entrypoint with ``args`` as its command.

    Args:
        launch: Argv that starts the entrypoint (as root or as another uid).
        args: Entrypoint arguments (``lintro ...`` or ``python ...``).
        env: Environment the entrypoint starts with.
        stdin: Text piped to the command.

    Returns:
        The finished process.
    """
    return subprocess.run(  # nosec B603 - fixed argv built by this module
        [*launch, str(_ENTRYPOINT), *args],
        input=stdin,
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=_ENTRYPOINT_TIMEOUT_SECONDS,
    )


def _assert_entrypoint_runs_the_preset_offline(
    launch: list[str],
    shared_tmp: Path,
    registry_requests: list[str],
) -> None:
    """Check the entrypoint's non-root environment, then lint through it.

    Args:
        launch: Argv that starts the entrypoint.
        shared_tmp: Scratch directory any uid can use.
        registry_requests: Paths requested from the recording registry.
    """
    image_bun = os.environ.get("BUN_INSTALL", "")
    if not image_bun:
        pytest.skip("BUN_INSTALL is not set; the entrypoint keeps PATH as is")
    # The default mode lints the repository's last commit, as #3607's run did;
    # stdin mode already turns bun's auto-install off on its own.
    repo = shared_tmp / "repo"
    repo.mkdir()
    _init_repo(repo, config=_PRESET_CONFIG)
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat!: drop the old flag")
    for path in [repo, *repo.rglob("*")]:
        path.chmod(0o777 if path.is_dir() else 0o666)
    # The fixture's empty caches are private to root. A dropped uid that
    # cannot write its package cache never tries to fetch, which would hide
    # the very auto-install under test, so give it empty caches it can write.
    # The repository belongs to root, so git must trust it for the other uid.
    env = {
        **os.environ,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.directory",
        "GIT_CONFIG_VALUE_0": "*",
    }
    for name in ("BUN_INSTALL_CACHE_DIR", "npm_config_cache"):
        cache = shared_tmp / name
        cache.mkdir()
        cache.chmod(0o777)
        env[name] = str(cache)
    # Lintro writes a run directory under ./.lintro, falling back to
    # /tmp/.lintro. Both can belong to root here (the cwd, and an earlier test
    # in the same container), so point the dropped uid at a log dir it owns.
    log_dir = shared_tmp / "lintro-log"
    log_dir.mkdir()
    log_dir.chmod(0o777)
    env["LINTRO_LOG_DIR"] = str(log_dir)

    probe = _through_entrypoint(launch, ["python", "-c", _ENV_PROBE], env=env)
    uid, bun_install, commitlint = probe.stdout.split()
    lint = _through_entrypoint(
        launch,
        [
            "lintro",
            "chk",
            "--tools",
            "commitlint",
            "--exit-code-detail",
            "--no-art",
            str(repo),
        ],
        env=env,
    )

    output = f"exit {lint.returncode}\n{lint.stdout}\n{lint.stderr}"
    assert_that(uid).is_not_equal_to("0")
    assert_that(bun_install).is_not_equal_to(image_bun)
    assert_that(commitlint).starts_with(f"{image_bun}/bin/")
    assert_that(lint.returncode).described_as(output).is_equal_to(0)
    assert_that(registry_requests).described_as(output).is_empty()


@requires_tools_image
def test_preset_passes_offline_through_entrypoint_as_a_user_uid(
    shared_tmp: Path,
    registry_requests: list[str],
) -> None:
    """``docker run --user uid:gid``: the entrypoint starts as a non-root uid.

    Args:
        shared_tmp: Scratch directory any uid can use.
        registry_requests: Paths requested from the recording registry.
    """
    launch = [_gosu(), _NON_ROOT]

    _assert_entrypoint_runs_the_preset_offline(launch, shared_tmp, registry_requests)


@requires_tools_image
def test_preset_passes_offline_through_entrypoint_gosu_drop(
    shared_tmp: Path,
    registry_requests: list[str],
) -> None:
    """A root start drops through ``gosu`` to the non-root owner of /code.

    Args:
        shared_tmp: Scratch directory any uid can use.
        registry_requests: Paths requested from the recording registry.
    """
    _gosu()
    if not _CODE.is_dir() or _CODE.stat().st_uid == 0:
        pytest.skip("/code must exist and belong to a non-root uid")

    _assert_entrypoint_runs_the_preset_offline([], shared_tmp, registry_requests)
