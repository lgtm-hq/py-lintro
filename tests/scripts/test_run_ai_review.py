"""Tests for the dogfood AI review CI helpers.

Covers the graceful-skip behaviour of ``run-ai-review.sh``, the review CLI
flags the script relies on, and that the ``ai-review.yml`` workflow parses as
valid YAML and feeds ``LINTRO_AI_*`` from repo Actions variables (#1971).
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import subprocess  # nosec B404 - subprocess is used to drive the tool/CLI under test; invocations use shell=False
import tempfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that
from click.testing import CliRunner

from actions.review import review
from lintro.ai import transport
from lintro.cli import cli
from tests.scripts._action_pins import action_pin, actions_used_in

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_SCRIPT = REPO_ROOT / "scripts" / "ci" / "enable_review_config.py"
SHELL_SCRIPT = REPO_ROOT / "scripts" / "ci" / "run-ai-review.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ai-review.yml"
PROJECT_CONFIG = REPO_ROOT / ".lintro-config.yaml"

#: Guarded provider credentials. Anthropic dogfood uses the ``claude`` CLI
#: OAuth token; Cursor dogfood uses ``CURSOR_API_KEY``.
CREDENTIAL_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
CURSOR_CREDENTIAL_ENV = "CURSOR_API_KEY"
PROVIDER_CREDENTIAL_ENVS = (CREDENTIAL_ENV, CURSOR_CREDENTIAL_ENV)
#: Lane credentials added by #2472, now carried under their SECRET names and
#: bound by the wrapper (#2870): the Codex session is decoded by the wrapper
#: for the attempt; the z.ai token is bound to ANTHROPIC_AUTH_TOKEN.
CODEX_SESSION_ENV = "CODEX_AUTH_JSON"
ZAI_GATEWAY_ENV = "ZAI_AUTH_TOKEN"
KIMI_GATEWAY_ENV = "KIMI_API_KEY"
GATEWAY_AUTH_ENV = "ANTHROPIC_AUTH_TOKEN"
#: Every chain credential the review step may carry, each gated on chain
#: membership (ADR-0011 A).
CHAIN_CREDENTIALS = {
    "anthropic": CREDENTIAL_ENV,
    "openai": CODEX_SESSION_ENV,
    "cursor": CURSOR_CREDENTIAL_ENV,
    "zai": ZAI_GATEWAY_ENV,
    "kimi": KIMI_GATEWAY_ENV,
}
MANIFEST = REPO_ROOT / "scripts" / "ci" / "ai_review_lanes.json"
#: ``{}`` as base64: a Codex session file with nothing in it, enough for the
#: gate, which only stats the file.
EMPTY_CODEX_SESSION = base64.b64encode(b"{}").decode("ascii")


def _lane(lane_id: str = "anthropic", **row_overrides: Any) -> dict[str, str]:
    """Return the lane job's outputs for one lane, as the wrapper reads them.

    The effective ``ai.*`` config is supplied agreeing with the row, as
    ``lintro config --json`` would report it after the row's overlays.

    Args:
        lane_id: The manifest row to bind.
        **row_overrides: Row fields to change for the test.

    Returns:
        The ``LINTRO_REVIEW_*`` inputs the wrapper requires.
    """
    row = {**json.loads(MANIFEST.read_text(encoding="utf-8"))["lanes"][lane_id]}
    row.update(row_overrides)
    effective = {
        "provider": row["provider"],
        "transport": row["transport"],
        "model": row["model"],
        "api_base_url": None,
        "api_key_env": None,
        "fallback_models": [],
    }
    return {
        "LINTRO_REVIEW_CHAIN": json.dumps([lane_id]),
        "LINTRO_REVIEW_LANES": json.dumps({lane_id: row}),
        "LINTRO_EFFECTIVE_AI_JSON": json.dumps(effective),
    }


def test_the_job_pr_number_comes_from_the_event_or_the_validated_request() -> None:
    """``AI_REVIEW_PR`` is the event's PR number or the request job's output.

    Every state-artifact name and the review step read it, so it must never be
    anything a comment author controls directly.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    assert_that(loaded["jobs"]["ai-review"]["env"]["AI_REVIEW_PR"]).is_equal_to(
        "${{ github.event.pull_request.number || needs.request.outputs.pr-number }}",
    )


def _pinned_checkout() -> str:
    """Return the repo-wide ``actions/checkout`` pin, resolved lazily.

    Resolving at call time keeps the repo-wide pin scan out of module import,
    so a pin regression fails the tests that assert it instead of erroring the
    whole module at collection.

    Returns:
        str: The ``actions/checkout@<sha>`` reference every workflow uses.
    """
    return action_pin("actions/checkout")


_HEAD_REF_RE = re.compile(
    r"github\.event\.pull_request\.head\.(?:sha|ref|name)\b"
    r"|github\.(?:head_ref|sha|ref_name|ref)\b",
)
_GIT_HEAD_FETCH_RE = re.compile(
    r"\bgit(?:\s+\S+)*\s+(?:fetch|pull|checkout)\b",
)
_GH_PR_CHECKOUT_RE = re.compile(
    r"\bgh(?:\s+\S+)*\s+pr(?:\s+\S+)*\s+checkout\b",
)
_PULL_HEAD_REF_RE = re.compile(r"pull/\S*/head")
_CHECKOUT_LIKE_RE = re.compile(r"checkout")


def _executable_run_text(run_block: str) -> str:
    """Return a ``run:`` block with full-line shell comments removed.

    Args:
        run_block: Raw workflow ``run`` string.

    Returns:
        Executable lines only, joined with newlines.
    """
    without_comments = "\n".join(
        line for line in run_block.splitlines() if not line.lstrip().startswith("#")
    )
    return without_comments.replace("\\\n", " ")


def _is_checkout_like_action(uses: str) -> bool:
    """Return whether a ``uses:`` value is a checkout-like action.

    Args:
        uses: Workflow ``uses`` pin (``owner/repo@sha``).

    Returns:
        True when the action repo looks like a checkout action.
    """
    name = uses.split("@", 1)[0].split("#", 1)[0].strip().lower()
    repo = name.rsplit("/", 1)[-1]
    return bool(_CHECKOUT_LIKE_RE.search(f"/{repo}"))


def _run_shell(
    *,
    args: list[str],
    env_overrides: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """Run the shell helper with a controlled environment.

    Args:
        args: Positional arguments passed to the script.
        env_overrides: Environment variables layered onto a minimal base.

    Returns:
        The completed subprocess result.
    """
    # A fresh HOME, removed afterwards: the lane gate also looks for a
    # competing session on disk.
    with tempfile.TemporaryDirectory() as home:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": home}
        env.update(_lane())
        env.update(env_overrides)
        return subprocess.run(  # nosec B603 - fixed argv run against a real binary in a controlled test; shell=False, no user shell input
            [str(SHELL_SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
        )


def test_patch_script_is_gone() -> None:
    """The YAML-patching workaround must not return (#1971)."""
    assert_that(CONFIG_SCRIPT.exists()).is_false()
    shell_text = SHELL_SCRIPT.read_text(encoding="utf-8")
    assert_that(shell_text).does_not_contain("enable_review_config.py")


def test_committed_config_keeps_ai_off_with_review_ready() -> None:
    """Local default stays AI-off; CI turns it on via ``LINTRO_AI_ENABLED=1``.

    ``ai.review: true`` is committed so enabling the master switch does not
    rely on the deprecated implied-sub-toggle path. ``ai.max_cost_usd`` is
    unset after the #2156 rollout (no committed cap; CI forwards
    ``LINTRO_AI_MAX_COST_USD``, and dogfood operators set ``uncapped``).
    Historical: #2018 / 9f43a98a briefly shipped 0.50; #2025 restored 2.00 as
    the interim committed cap.
    """
    loaded = yaml.safe_load(PROJECT_CONFIG.read_text(encoding="utf-8"))
    ai_section = loaded["ai"]
    assert_that(ai_section["enabled"]).is_false()
    assert_that(ai_section["review"]).is_true()
    assert_that(ai_section).does_not_contain_key("max_cost_usd")
    workflow_text = WORKFLOW.read_text(encoding="utf-8")
    assert_that(workflow_text).contains("#2018 / 9f43a98a")
    assert_that(workflow_text).contains("LINTRO_AI_MAX_COST_USD")
    assert_that(workflow_text).does_not_contain("|| '2.00'")
    assert_that(workflow_text).does_not_contain("0.50 that landed with\n# #1971")


def test_workflow_feeds_only_budget_overlays_from_repo_variables() -> None:
    """Routing comes from the lane row; only budget overlays are variables.

    ADR-0011 A: provider, transport and model are exported by the wrapper
    from the resolved row, so the review step carries the chain and its rows
    from the lane job and no ``LINTRO_AI_PROVIDER`` / ``_TRANSPORT`` /
    ``_MODEL`` variable at all.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = loaded["jobs"]["ai-review"]["steps"]
    review_steps = [
        step for step in steps if str(step.get("name", "")).startswith("Run AI review")
    ]
    assert_that(review_steps).is_length(1)
    env = review_steps[0]["env"]
    inputs = review_steps[0]["with"]
    assert_that(review.AGENT_SETTINGS["LINTRO_AI_ENABLED"]).is_equal_to("1")
    for routing in ("LINTRO_AI_TRANSPORT", "LINTRO_AI_PROVIDER", "LINTRO_AI_MODEL"):
        assert_that(env).does_not_contain_key(routing)
    # The selector and the model override are the lane job's inputs alone.
    lane_steps = loaded["jobs"]["lane"]["steps"]
    resolve = next(step for step in lane_steps if step.get("id") == "resolve")
    assert_that(resolve["env"]["LINTRO_AI_PROVIDER"]).is_equal_to(
        "${{ vars.LINTRO_AI_PROVIDER }}",
    )
    assert_that(resolve["env"]["LINTRO_AI_MODEL"]).is_equal_to(
        "${{ vars.LINTRO_AI_MODEL }}",
    )
    assert_that(env["LINTRO_REVIEW_CHAIN"]).is_equal_to(
        "${{ needs.lane.outputs.chain }}",
    )
    assert_that(env["LINTRO_REVIEW_LANES"]).is_equal_to(
        "${{ needs.lane.outputs.lanes }}",
    )
    assert_that(loaded["jobs"]["ai-review"]["needs"]).contains("lane")
    assert_that(str(loaded["jobs"]["ai-review"]["if"])).contains(
        "needs.lane.result == 'success'",
    )
    assert_that(inputs["max-cost-usd"]).is_equal_to(
        "${{ vars.LINTRO_AI_MAX_COST_USD }}",
    )
    assert_that(inputs["pr-budget-usd"]).is_equal_to(
        "${{ vars.LINTRO_AI_REVIEW_PR_BUDGET_USD }}",
    )
    assert_that(env).does_not_contain_key("AI_REVIEW_MAX_COST_USD")


def test_shell_help_exits_zero() -> None:
    """The --help flag prints usage and exits 0."""
    result = _run_shell(args=["--help"], env_overrides={})

    assert_that(result.returncode).is_equal_to(0)
    assert_that(result.stdout).contains("Usage:")
    assert_that(result.stdout).contains("--locate-prior-state")


def test_shell_locate_prior_state_is_a_noop_without_github() -> None:
    """Locate mode does not require a provider credential and always exits 0."""
    result = _run_shell(args=["--locate-prior-state"], env_overrides={})

    assert_that(result.returncode).is_equal_to(0)
    assert_that(result.stdout).contains("run-id=")


def test_shell_fails_visibly_without_oauth_token() -> None:
    """A missing credential is a visible failure, never a silent green pass.

    This is the #1826 regression guard: the script used to exit 0 here, so a PR
    whose review never ran still showed ``AI Review ✓``. The credential checked
    is the CLI transport's OAuth token (#1894), not an API key.
    """
    result = _run_shell(
        args=[],
        env_overrides={CREDENTIAL_ENV: "", "PR_NUMBER": "123"},
    )

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("::error")
    assert_that(result.stdout).contains("no provider credential")
    assert_that(result.stderr).contains("nothing was reviewed")


def test_shell_standard_anthropic_path_with_empty_gateway_env() -> None:
    """Empty gateway env must not disturb the standard claude subscription path.

    An empty ANTHROPIC_BASE_URL or ANTHROPIC_AUTH_TOKEN is not a competing
    credential or override. With a valid OAuth token and both empty, the
    gate must still pass — the failure here must be the missing PR number,
    not a no-credential skip.
    """
    result = _run_shell(
        args=[],
        env_overrides={
            CREDENTIAL_ENV: "dummy-claude-token",
            GATEWAY_AUTH_ENV: "",
            "ANTHROPIC_BASE_URL": "",
            "PR_NUMBER": "",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("never invoked")
    assert_that(result.stdout).does_not_contain("no provider credential")


def test_shell_fails_visibly_without_cursor_key_when_provider_is_cursor() -> None:
    """The cursor lane must not treat a Claude token as the Cursor credential.

    A chain naming the cursor lane with only ``CLAUDE_CODE_OAUTH_TOKEN`` set
    is how #2018's first dogfood run looked after the variables flipped: the
    wrapper would have proceeded, then crashed inside ``get_provider``. The
    Claude token is captured and unset, never a competitor; the lane's own
    credential is what is missing.
    """
    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("cursor"),
            CREDENTIAL_ENV: "dummy-claude-token",
            CURSOR_CREDENTIAL_ENV: "",
            "PR_NUMBER": "123",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("::error")
    assert_that(result.stdout).contains("no provider credential")


def test_shell_fails_visibly_without_codex_session_when_provider_is_openai(
    tmp_path: Path,
) -> None:
    """The codex lane is satisfied by its session secret, not a token env.

    Codex has no OAuth-token env var (#2472): a set ``CLAUDE_CODE_OAUTH_TOKEN``
    must not satisfy the codex gate, and an unset ``CODEX_AUTH_JSON`` (the
    secret the wrapper decodes into the session for the attempt, #2870) is
    the visible no-credential failure.
    """
    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("openai"),
            "HOME": str(tmp_path),
            CREDENTIAL_ENV: "dummy-claude-token",
            CODEX_SESSION_ENV: "",
            "PR_NUMBER": "123",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("::error")
    assert_that(result.stdout).contains("no provider credential")


def test_shell_materialises_the_codex_session_for_the_attempt(tmp_path: Path) -> None:
    """CODEX_AUTH_JSON satisfies the codex gate; the session lives one attempt.

    The wrapper decodes the secret into ``$HOME/.codex/auth.json`` after the
    gate and deletes it at exit (ADR-0011 D, #2870). The failure must be the
    missing PR number (classifier, invoked), not a missing-credential skip.
    """
    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("openai"),
            "HOME": str(tmp_path),
            CREDENTIAL_ENV: "",
            CODEX_SESSION_ENV: EMPTY_CODEX_SESSION,
            "PR_NUMBER": "",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("never invoked")
    assert_that(result.stdout).does_not_contain("no provider credential")
    assert_that(result.stdout).contains("Codex session restored")
    assert_that((tmp_path / ".codex" / "auth.json").exists()).is_false()
    # The subprocess holds one copy of the credential: the file, not the
    # source variable (ADR-0011 D).
    assert_that(SHELL_SCRIPT.read_text(encoding="utf-8")).contains(
        'unset "$LANE_CREDENTIAL_SOURCE_ENV"',
    )


def test_shell_never_overwrites_a_session_it_does_not_own(tmp_path: Path) -> None:
    """A file already at the credential path is refused, not replaced.

    The exit trap deletes the file this attempt materialised; a developer's
    own ``codex login`` session at the same path must survive a local run,
    so the wrapper refuses before restoring and never registers it for
    deletion.
    """
    (tmp_path / ".codex").mkdir()
    session = tmp_path / ".codex" / "auth.json"
    session.write_text('{"mine": true}\n', encoding="utf-8")
    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("openai"),
            "HOME": str(tmp_path),
            CREDENTIAL_ENV: "",
            CODEX_SESSION_ENV: EMPTY_CODEX_SESSION,
            "PR_NUMBER": "",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("already exists")
    assert_that(session.read_text(encoding="utf-8")).is_equal_to('{"mine": true}\n')


def test_shell_binds_the_gateway_token_on_the_zai_lane() -> None:
    """On the z.ai lane the ZAI_AUTH_TOKEN secret satisfies the gate.

    The wrapper binds it to ANTHROPIC_AUTH_TOKEN and exports the row's
    endpoint as ANTHROPIC_BASE_URL itself (ADR-0011 A): nothing else may set
    either. The failure here must be the missing PR number, not a
    no-credential skip.
    """
    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("zai"),
            CREDENTIAL_ENV: "",
            ZAI_GATEWAY_ENV: "dummy-gateway-token",
            "PR_NUMBER": "",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("never invoked")
    assert_that(result.stdout).contains("endpoint https://api.z.ai/api/anthropic")
    assert_that(result.stdout).does_not_contain("no provider credential")


def test_shell_binds_the_kimi_key_on_the_kimi_lane() -> None:
    """On the Kimi lane the KIMI_API_KEY secret satisfies the gate.

    The second gateway row: the wrapper binds the secret to
    ANTHROPIC_AUTH_TOKEN and exports the Moonshot endpoint itself, exactly as
    for z.ai, so a lane switch between gateways changes nothing but the row.
    """
    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("kimi"),
            CREDENTIAL_ENV: "",
            KIMI_GATEWAY_ENV: "dummy-moonshot-key",
            "PR_NUMBER": "",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("never invoked")
    assert_that(result.stdout).contains("endpoint https://api.moonshot.ai/anthropic")
    assert_that(result.stdout).does_not_contain("no provider credential")


def test_shell_refuses_a_competing_credential_beside_the_lanes() -> None:
    """A second credential in scope is a refusal, not a choice (ADR-0011 A).

    The chain's secrets are captured and unset, so only a credential the
    workflow never gates — here a stray ANTHROPIC_API_KEY — can compete;
    the wrapper refuses before any provider call rather than letting the
    CLI pick one.
    """
    result = _run_shell(
        args=[],
        env_overrides={
            CREDENTIAL_ENV: "dummy-claude-token",
            "ANTHROPIC_API_KEY": "sk-ant-stray",
            "PR_NUMBER": "123",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("never invoked")
    assert_that(result.stdout).contains("refused to run")
    assert_that(result.stderr).contains("competing credentials ['ANTHROPIC_API_KEY']")


def test_shell_fails_visibly_without_the_gateway_token_on_the_zai_lane() -> None:
    """An absent lane credential is red with no-credential, never a fallback."""
    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("zai"),
            CREDENTIAL_ENV: "",
            ZAI_GATEWAY_ENV: "",
            "PR_NUMBER": "",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("no provider credential")
    assert_that(result.stdout).does_not_contain("never invoked")


def test_shell_looks_credentials_up_by_name_never_by_eval(tmp_path: Path) -> None:
    """A hostile manifest name reaches no shell evaluation (defence in depth).

    The rows come from the resolver at ``workflow_sha``, which validates
    every name; the gate validates them again and the wrapper expands them
    indirectly, so even a row that slipped through could only be looked
    up, never run.
    """
    shell_text = SHELL_SCRIPT.read_text(encoding="utf-8")
    # The only evals left are the capture loop over a literal name list.
    evals = [line for line in shell_text.splitlines() if "eval " in line]
    assert_that(evals).is_length(1)
    assert_that(evals[0]).contains("_captured_${_name}")
    marker = tmp_path / "x"
    hostile = json.loads(MANIFEST.read_text(encoding="utf-8"))["lanes"]["anthropic"]
    hostile["credential_secret"] = (
        f'CLAUDE_CODE_OAUTH_TOKEN}}"; touch {marker}; : "${{X'
    )
    result = _run_shell(
        args=[],
        env_overrides={
            "LINTRO_REVIEW_CHAIN": json.dumps(["anthropic"]),
            "LINTRO_REVIEW_LANES": json.dumps({"anthropic": hostile}),
            CREDENTIAL_ENV: "dummy-claude-token",
            "PR_NUMBER": "123",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("could not be bound")
    assert_that(marker.exists()).is_false()


def test_shell_refuses_a_base_url_override_on_a_first_party_lane() -> None:
    """On a first-party lane any ANTHROPIC_BASE_URL is a refusal (ADR-0011 A).

    An unset override equals the provider's own endpoint; a set one would
    send the subscription token somewhere the manifest does not name. The
    resolver already refuses a cleartext endpoint, so the wrapper's check is
    host equality, not scheme.
    """
    result = _run_shell(
        args=[],
        env_overrides={
            CREDENTIAL_ENV: "dummy-claude-token",
            "ANTHROPIC_BASE_URL": "https://api.z.ai/api/anthropic",
            "PR_NUMBER": "123",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("refused to run")
    assert_that(result.stderr).contains("must be unset")


def test_shell_ignores_a_preset_effective_config_inside_actions(
    tmp_path: Path,
) -> None:
    """In Actions the effective config is read through lintro, never pre-set.

    Outside Actions a pre-set ``LINTRO_EFFECTIVE_AI_JSON`` stands in for
    ``lintro config --json`` (the tests supply it). Inside Actions it is
    ignored, so nothing set earlier in the job can vouch for the binding:
    with a ``uv`` that cannot run lintro the read fails and the attempt is
    refused, while the same environment outside Actions honours the JSON,
    never calls ``uv`` and gets past the gate (next failure: the missing PR
    number).
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv_stub = bin_dir / "uv"
    uv_stub.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    uv_stub.chmod(0o755)
    base = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        CREDENTIAL_ENV: "dummy-claude-token",
        "PR_NUMBER": "",
    }

    inside = _run_shell(args=[], env_overrides={**base, "GITHUB_ACTIONS": "true"})
    outside = _run_shell(args=[], env_overrides=base)

    assert_that(inside.returncode).is_equal_to(1)
    assert_that(inside.stdout).contains("never invoked")
    assert_that(inside.stdout).contains("could not be read")
    assert_that(outside.returncode).is_equal_to(1)
    assert_that(outside.stdout).does_not_contain("could not be read")
    assert_that(outside.stdout).contains("PR_NUMBER")


def test_codex_session_path_is_bound_between_scripts(tmp_path: Path) -> None:
    """The wrapper restores auth.json where the manifest and the gate say.

    The codex row names ``$HOME/.codex/auth.json`` as its file credential;
    the wrapper calls ``restore-codex-session.sh``, which writes exactly that
    path, after the gate and deletes it at exit (#2870). Exercised against a
    shared ``HOME``: a decodable secret passes the gate (next failure: the
    missing PR number) and leaves no file behind; an undecodable one is a
    visible refusal.
    """
    shell_text = SHELL_SCRIPT.read_text(encoding="utf-8")
    assert_that(shell_text).contains("restore-codex-session.sh")
    codex_row = json.loads(MANIFEST.read_text(encoding="utf-8"))["lanes"]["openai"]
    assert_that(codex_row["credential_file"]).is_equal_to("$HOME/.codex/auth.json")
    restore_script = REPO_ROOT / "scripts" / "ci" / "restore-codex-session.sh"
    assert_that(restore_script.read_text(encoding="utf-8")).contains(
        ".codex/auth.json",
    )
    # No workflow step restores the session any more: the review step hands
    # the secret to the wrapper, which binds it for the attempt.
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    names = [str(step.get("name", "")) for step in loaded["jobs"]["ai-review"]["steps"]]
    assert_that(names).does_not_contain("Restore Codex subscription session")
    restored = _run_shell(
        args=[],
        env_overrides={
            **_lane("openai"),
            CREDENTIAL_ENV: "",
            CODEX_SESSION_ENV: EMPTY_CODEX_SESSION,
            "PR_NUMBER": "",
            "HOME": str(tmp_path),
        },
    )
    assert_that(restored.returncode).is_equal_to(1)
    assert_that(restored.stdout).contains("never invoked")
    assert_that(restored.stdout).does_not_contain("no provider credential")
    assert_that(tmp_path.joinpath(".codex", "auth.json").exists()).is_false()
    undecodable = _run_shell(
        args=[],
        env_overrides={
            **_lane("openai"),
            CREDENTIAL_ENV: "",
            CODEX_SESSION_ENV: "not base64 of a json object",
            "PR_NUMBER": "",
            "HOME": str(tmp_path.joinpath("empty-home")),
        },
    )
    assert_that(undecodable.returncode).is_equal_to(1)
    assert_that(undecodable.stdout).contains("could not be materialised")


def test_shell_lowercases_provider_without_bash4_syntax() -> None:
    """Provider matching must work on bash 3.2 (no ``${var,,}``)."""
    shell_text = SHELL_SCRIPT.read_text(encoding="utf-8")
    assert_that(shell_text).does_not_contain("${provider,,}")
    assert_that(shell_text).contains("tr '[:upper:]' '[:lower:]'")

    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("cursor", provider="CURSOR"),
            CREDENTIAL_ENV: "dummy-claude-token",
            CURSOR_CREDENTIAL_ENV: "",
            "PR_NUMBER": "123",
        },
    )

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("no provider credential")


def test_shell_no_credential_path_respects_transport_overlay() -> None:
    """A missing credential must classify against the lane's transport.

    Hardcoding ``--transport cli`` on the no-credential path mislabels an
    ``api`` lane as a CLI OAuth failure (#2025).
    """
    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("anthropic", transport="API"),
            CREDENTIAL_ENV: "",
            "PR_NUMBER": "123",
        },
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("[api]")
    assert_that(result.stdout).contains("no provider credential")
    assert_that(result.stdout).does_not_contain("[cli]")


def test_shell_accepts_cursor_key_without_claude_token() -> None:
    """A Cursor key satisfies the guard even when the Claude token is absent.

    The failure here must be the missing PR number (classifier, invoked), not
    a missing-credential skip — otherwise flipping the provider variable would
    still demand the Anthropic secret.
    """
    result = _run_shell(
        args=[],
        env_overrides={
            **_lane("cursor"),
            CREDENTIAL_ENV: "",
            CURSOR_CREDENTIAL_ENV: "dummy-cursor-key",
            "PR_NUMBER": "",
        },
    )

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("never invoked")
    assert_that(result.stdout).contains("No PR number provided")
    assert_that(result.stdout).does_not_contain("no provider credential")


def test_shell_fails_visibly_without_pr_number() -> None:
    """A configured credential but no PR number fails *through the classifier*.

    Exiting directly would redden the check without emitting an annotation or a
    summary, which is a red check that cannot explain itself.
    """
    result = _run_shell(
        args=[],
        env_overrides={CREDENTIAL_ENV: "dummy-token", "PR_NUMBER": ""},
    )

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stdout).contains("::error")
    assert_that(result.stdout).contains("never invoked")
    assert_that(result.stdout).contains("No PR number provided")


def test_shell_writes_outcome_to_step_summary(tmp_path: Path) -> None:
    """The outcome is appended to the job summary so the PR list is readable.

    Args:
        tmp_path: Temporary directory holding the fake step-summary file.
    """
    summary = tmp_path / "summary.md"
    result = _run_shell(
        args=[],
        env_overrides={
            CREDENTIAL_ENV: "",
            "PR_NUMBER": "123",
            "GITHUB_STEP_SUMMARY": str(summary),
        },
    )

    assert_that(result.returncode).is_equal_to(1)
    written = summary.read_text(encoding="utf-8")
    assert_that(written).contains("AI Review")
    assert_that(written).contains("no provider credential")


def test_review_cli_accepts_script_flags() -> None:
    """The review command exposes the flags the script invokes."""
    runner = CliRunner()
    result = runner.invoke(cli, ["review", "--help"])

    assert_that(result.exit_code).is_equal_to(0)
    assert_that(result.output).contains("--pr")
    assert_that(result.output).contains("--depth")
    assert_that(result.output).contains("--output")
    assert_that(result.output).contains("json")
    assert_that(result.output).contains("--lint-report")


def test_workflow_yaml_parses() -> None:
    """The ai-review workflow is valid YAML with the expected trigger."""
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    assert_that(loaded).contains_key("jobs")
    assert_that(loaded["jobs"]).contains_key("ai-review")
    trigger = loaded[True] if True in loaded else loaded["on"]
    assert_that(trigger).contains_key("pull_request_target")
    assert_that(trigger).does_not_contain_key("pull_request")


def test_workflow_concurrency_keys_on_the_pr_number() -> None:
    """``pull_request_target`` sets ``github.ref`` to the base branch.

    Keying concurrency on ``github.ref`` would cancel every in-flight review
    whenever any other PR targeting that branch synchronized.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    concurrency = loaded["concurrency"]
    group = " ".join(concurrency["group"].split())
    assert_that(group).is_equal_to(
        "ai-review-${{ github.event_name == 'pull_request_target' "
        "&& github.event.pull_request.number "
        "|| format('comment-{0}', github.run_id) }}",
    )
    assert_that(group).does_not_contain("github.ref")
    assert_that(concurrency["cancel-in-progress"]).is_true()


def test_workflow_serializes_ai_review_in_two_slots() -> None:
    """A second, job-level group queues reviews instead of cancelling them.

    The workflow-level group is per-PR with ``cancel-in-progress``, so a
    push supersedes its own review. That alone lets every open PR review
    at once and pile onto the same provider rate limit, and a cancelled
    review is exactly the case #2506 is trying to stop paying for. The
    job-level group has ``cancel-in-progress: false``: one review job at a
    time per slot, two slots keyed on the PR number's parity since #2796
    (one repo-wide slot before), and the queued ones wait. The exact slot
    expression is pinned in ``tests/scripts/test_ai_review_slots.py``.

    ``queue: max`` is required there, not optional. The default
    ``queue: single`` holds at most one pending run per group and cancels
    it when a third arrives, so a burst of pushes across PRs would drop
    the middle review - and ``AI Review`` is absent from
    ``auto-rerun-on-infra-failure.yml``, so nothing reruns it. The
    per-PR group must NOT carry it: there, replacing a stale pending
    review of the same PR is the wanted behaviour.

    Both levels are asserted because both apply. A job-level group does
    not opt its job out of the workflow-level one: the workflow-level
    group cancels the *run* (GitHub cancels "a workflow run, including
    all jobs and steps"), while the job-level group only gates when the
    *job* starts and whether a competitor in its own group cancels it.
    No GitHub documentation makes a job carrying its own group exempt.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    job_concurrency = loaded["jobs"]["ai-review"]["concurrency"]
    assert_that(job_concurrency["group"]).starts_with("ai-review-slot-${{")
    assert_that(job_concurrency["group"]).contains("'even' || 'odd'")
    assert_that(job_concurrency["cancel-in-progress"]).is_false()
    assert_that(job_concurrency["queue"]).is_equal_to("max")
    assert_that(loaded["concurrency"]).does_not_contain_key("queue")


def test_ai_review_job_timeout_is_the_coupling_floor() -> None:
    """The job budget is pinned at 55 minutes (#2506, #2571, #3883).

    53 is the smallest value ``test_review_timeout_fits_inside_the_job_timeout``
    allows with the 1800 s per-chunk CLI timeout and the 600 s wall-clock
    lint-report wait: ceil(1800 / 60) + 7 min setup + 10 min wait + 5 min for
    one locate straddling the deadline + 1 min posting margin (38 before the
    wait). Measured review durations over the last 40 runs are
    median 10 to 14 min and p75 21 min, so the ceiling is not what a healthy
    review needs — it bounds the tail. The long tail that previously argued for
    120 was reruns restarting from scratch, which #2506 fixed by resuming the
    run's own prior attempt. Raising this number is a decision about the CLI
    timeout or the wait, not about this line: bump them together. The other two
    minutes let the review action stop the wrapper and post its notice after
    its own deadline (#3883).
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    assert_that(loaded["jobs"]["ai-review"]["timeout-minutes"]).is_equal_to(55)


def test_workflow_runs_on_every_pr_without_a_paths_filter() -> None:
    """The pull_request_target trigger carries no ``paths`` filter (#1902).

    The old ``lintro/**`` filter meant CI, script, and workflow PRs shipped with
    no AI review at all — the #1900 timeout bug went out exactly that way. Under
    subscription billing every PR gets the dogfood review.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    trigger = loaded[True] if True in loaded else loaded["on"]
    pull_request = trigger["pull_request_target"]
    assert_that(pull_request).does_not_contain_key("paths")
    assert_that(pull_request).does_not_contain_key("paths-ignore")


_BEST_EFFORT_STATE_STEPS = frozenset(
    {
        "Locate prior review-state run",
        "Download prior review-state artifacts",
    },
)


def test_workflow_never_rewrites_its_conclusion_to_success() -> None:
    """The review step cannot swallow failure; locate/download may.

    Job-level ``continue-on-error`` rewrites the job conclusion to ``success``,
    which is exactly how a review that produced nothing kept reading as a pass for
    months (#1826). Locate and download are best-effort plumbing: their
    ``continue-on-error`` keeps a missing prior artifact from skipping the
    review. The review step itself still has none. The check is not required,
    so a red conclusion is visible without being blocking.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    job = loaded["jobs"]["ai-review"]
    assert_that(job).does_not_contain_key("continue-on-error")
    review_seen = False
    for step in job["steps"]:
        name = str(step.get("name", ""))
        if name in _BEST_EFFORT_STATE_STEPS:
            assert_that(step.get("continue-on-error")).described_as(
                f"step {name!r} is best-effort plumbing",
            ).is_true()
            continue
        if name.startswith("Run AI review"):
            review_seen = True
        assert_that(step).described_as(
            f"step {name!r} must not swallow its own failure",
        ).does_not_contain_key("continue-on-error")
    assert_that(review_seen).is_true()


def test_workflow_job_is_same_repo_only() -> None:
    """The keyed job only runs for same-repository (non-fork) PRs.

    The job ``if`` guard combines the draft check with a head-repo equality
    check so fork PRs never attempt the job that has the secret in scope.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    guard = loaded["jobs"]["ai-review"]["if"]
    assert_that(guard).contains("github.event.pull_request.draft == false")
    assert_that(guard).contains(
        "github.event.pull_request.head.repo.full_name == github.repository",
    )


def test_workflow_job_reads_pull_requests() -> None:
    """The workflow token stays read-only: contents, PRs, and actions.

    ``actions/checkout`` reads the trusted base ref (``contents: read``).
    ``gh`` fetches the PR diff (``pull-requests: read``). Cross-run
    artifact listing needs ``actions: read`` (#2158). ``--post`` writes
    as ``lintro-review[bot]`` via the App token (#2050), so the
    job-scoped ``GITHUB_TOKEN`` never gains write.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    perms = loaded["jobs"]["ai-review"]["permissions"]
    assert_that(perms["pull-requests"]).is_equal_to("read")
    assert_that(perms["contents"]).is_equal_to("read")
    assert_that(perms["actions"]).is_equal_to("read")


def test_workflow_installs_from_base_ref_not_pr_head() -> None:
    """Lintro is installed from the trusted base ref, never the PR head.

    The checkout used for the keyed install must pin ``ref`` to the PR's base
    SHA so PR-controlled code never executes with the provider credential in
    scope. The PR itself is still reviewed via ``gh`` (diff fetched over the
    API), independent of the checked-out tree.

    Strict trust boundary (#2025): this job may have exactly one
    ``actions/checkout``. A second checkout with any ``path:`` (the #2018
    ``.ai-review-installer`` side-checkout of ``github.sha``) executes
    PR-authored code on the credential-holding job. Two-PR bootstrap:
    new CI scripts land inert in PR 1; the workflow step that invokes them
    lands in PR 2 after PR 1 is on main. Never land a new script and its
    first workflow invocation in the same PR.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    steps = loaded["jobs"]["ai-review"]["steps"]
    checkout_steps = [
        step
        for step in steps
        if isinstance(step.get("uses"), str)
        and step["uses"].startswith("actions/checkout@")
    ]
    assert_that(checkout_steps).is_length(1)

    checkout = checkout_steps[0]
    assert_that(checkout).contains_key("with")
    assert_that(checkout["with"]).does_not_contain_key("path")
    # Structurally assert the checkout pins to the trusted base ref. A harmless
    # head-ref mention in a comment/log elsewhere in the file must not false-fail
    # this, so we assert on the parsed step rather than banning text file-wide.
    assert_that(checkout["with"]["ref"]).is_equal_to(_TRUSTED_CHECKOUT_REF)
    workflow_text = WORKFLOW.read_text(encoding="utf-8")
    # Same-commit scripts (ADR-0011 A): the two-PR bootstrap is retired.
    assert_that(workflow_text).does_not_contain("TWO-PR BOOTSTRAP")
    assert_that(workflow_text).contains("SAME-COMMIT SCRIPTS")
    assert_that(workflow_text).contains("base-branch commit")
    assert_that(workflow_text).does_not_contain(
        "GitHub runs the workflow YAML from the PR",
    )
    assert_that(workflow_text).does_not_contain(".ai-review-installer")
    assert_that(workflow_text).does_not_contain("enable_cursor_workspace_trust")


@pytest.mark.parametrize(
    ("uses", "expected"),
    [
        ("pin:actions/checkout", True),
        ("evil/checkout@deadbeef", True),
        ("acme/checkout-action@1", True),
        ("acme/pr-checkout@1", True),
        ("acme/pr-checkout-action@1", True),
        ("pin:actions/setup-node", False),
        ("pin:astral-sh/setup-uv", False),
    ],
    ids=[
        "pinned-actions-checkout",
        "forked-checkout",
        "checkout-prefix",
        "checkout-suffix",
        "checkout-infix",
        "setup-node",
        "setup-uv",
    ],
)
def test_is_checkout_like_action(*, uses: str, expected: bool) -> None:
    """Checkout-like ``uses:`` values are the ones the audit must pin.

    Args:
        uses: A workflow ``uses`` pin.
        expected: Whether the pin is checkout-like.
    """
    if uses.startswith("pin:"):
        uses = action_pin(uses.removeprefix("pin:"))
    assert_that(_is_checkout_like_action(uses)).is_equal_to(expected)


#: The only checkout ref the credential-holding job may use: the default-branch
#: commit that supplied the workflow definition and the manifest the lane job
#: read (ADR-0011 A, #2870). pull_request.base.sha is the base as of the PR's
#: last sync and can lag main, so it is not accepted, even as a fallback.
_TRUSTED_CHECKOUT_REF = "${{ github.workflow_sha }}"


@pytest.mark.parametrize(
    ("ref", "trusted"),
    [
        (_TRUSTED_CHECKOUT_REF, True),
        ("", False),
        ("${{ github.head_ref }}", False),
        ("${{ github.ref }}", False),
        ("${{ github.ref_name }}", False),
        ("${{ github.sha }}", False),
        ("${{ github.event.pull_request.head.sha }}", False),
        ("${{ github.event.pull_request.base.sha }}", False),
        ("${{ github.event.pull_request.base.sha || github.workflow_sha }}", False),
        ("${{ github.event.pull_request.base.sha || github.sha }}", False),
        (
            "${{ github.event.pull_request.base.sha || "
            "github.event.pull_request.head.sha }}",
            False,
        ),
    ],
    ids=[
        "workflow-sha",
        "omitted-ref",
        "head-ref",
        "github-ref",
        "ref-name",
        "github-sha",
        "pr-head-sha",
        "base-sha",
        "base-sha-then-workflow-sha",
        "fallback-github-sha",
        "fallback-pr-head-sha",
    ],
)
def test_checkout_ref_must_be_workflow_sha(*, ref: str, trusted: bool) -> None:
    """Only github.workflow_sha is trusted for this job (ADR-0011 A).

    Args:
        ref: A checkout ``with.ref`` value, or empty when omitted.
        trusted: Whether the audit must accept the ref.
    """
    assert_that(ref == _TRUSTED_CHECKOUT_REF).is_equal_to(trusted)
    if ref:
        banned = any(
            marker in ref
            for marker in (
                "pull_request.head",
                "pull_request.base",
                "github.sha",
                "github.head_ref",
                "github.ref",
            )
        )
        assert_that(banned).is_equal_to(not trusted)


@pytest.mark.parametrize(
    "ref",
    [
        "${{ github.event.pull_request.base.sha }}",
        "${{ github.event.pull_request.base.sha || github.workflow_sha }}",
        "${{ github.workflow_sha || github.event.pull_request.base.sha }}",
    ],
    ids=["base-sha-alone", "base-sha-then-workflow-sha", "workflow-sha-then-base-sha"],
)
def test_checkout_ref_is_exactly_workflow_sha(ref: str) -> None:
    """The workflow's real ref is the audited one and none of its near-misses.

    base.sha, alone or as either half of a fallback, is the base as of the
    PR's last sync and can lag the manifest the lane job read; the code that
    enforces ADR-0011 must never be older than that manifest, so the only
    ref is github.workflow_sha (ADR-0011 A). The comparison is against the
    ref read from ai-review.yml, so this test fails if the workflow drifts
    to any of these.

    Args:
        ref: A near-miss checkout ``with.ref`` value.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    (checkout,) = [
        step
        for step in loaded["jobs"]["ai-review"]["steps"]
        if isinstance(step.get("uses"), str)
        and step["uses"].startswith("actions/checkout@")
    ]
    real_ref = checkout["with"]["ref"]

    assert_that(real_ref).is_equal_to(_TRUSTED_CHECKOUT_REF)
    assert_that(ref).is_not_equal_to(real_ref)


@pytest.mark.parametrize(
    ("run_block", "banned"),
    [
        ("gh pr checkout 12\n", True),
        ("gh --repo lgtm-hq/py-lintro pr checkout 12\n", True),
        ("gh pr --repo lgtm-hq/py-lintro checkout 12\n", True),
        ("gh pr \\\n  checkout 12\n", True),
        ("# decoy \\\ngh pr checkout 12\n", True),
        ("git fetch origin pull/12/head\n", True),
        ("git -C . checkout ${{ github.head_ref }}\n", True),
        ("git --git-dir=.git fetch origin pull/12/head\n", True),
        ("git pull origin ${{ github.event.pull_request.head.sha }}\n", True),
        (
            "# gh pr checkout is banned in executable steps\npython3 scripts/ci/ai_tools_arg_pin.py\n",
            False,
        ),
        ("python3 scripts/ci/ai_tools_arg_pin.py NODE_VERSION\n", False),
    ],
    ids=[
        "gh-pr-checkout",
        "gh-repo-pr-checkout",
        "gh-pr-repo-checkout",
        "gh-pr-checkout-continued",
        "comment-backslash-then-checkout",
        "git-fetch-pull-head",
        "git-dash-c-checkout-head-ref",
        "git-git-dir-fetch-pull-head",
        "git-pull-head-sha",
        "comment-only-mention",
        "pin-script",
    ],
)
def test_head_ref_fetch_patterns(*, run_block: str, banned: bool) -> None:
    """Banned head-ref fetch shapes are detected in executable ``run:`` text.

    Args:
        run_block: A sample workflow ``run`` block.
        banned: Whether the block must fail the audit.
    """
    executable = _executable_run_text(run_block)
    matched = any(
        pattern.search(executable)
        for pattern in (
            _GH_PR_CHECKOUT_RE,
            _GIT_HEAD_FETCH_RE,
            _PULL_HEAD_REF_RE,
            _HEAD_REF_RE,
        )
    )
    assert_that(matched).is_equal_to(banned)


def test_workflow_forbids_head_ref_fetches() -> None:
    """Head-ref fetches and checkout forks fail the structural audit (#2047).

    The existing one-checkout assertion cannot see ``gh pr checkout``,
    ``git fetch origin pull/N/head``, ``github.event.pull_request.head.sha``
    as a checkout ref, or a forked checkout action. Those all execute
    PR-authored code on the credential-holding job. Comments and the
    same-repo ``head.repo.full_name`` guard are not fetches.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = loaded["jobs"]["ai-review"]["steps"]

    checkout_uses: list[str] = []
    for step in steps:
        uses = step.get("uses")
        if isinstance(uses, str) and _is_checkout_like_action(uses):
            pin = uses.split("#", 1)[0].strip()
            checkout_uses.append(pin)
            assert_that(pin).is_equal_to(_pinned_checkout())

        with_block = step.get("with") or {}
        ref = str(with_block.get("ref", ""))
        if isinstance(uses, str) and _is_checkout_like_action(uses):
            assert_that(ref).is_equal_to(_TRUSTED_CHECKOUT_REF)
        assert_that(ref).does_not_contain("pull_request.head")
        assert_that(ref).does_not_contain("github.sha")
        assert_that(ref).does_not_contain("github.head_ref")
        assert_that(ref).does_not_contain("github.ref")
        assert_that(_PULL_HEAD_REF_RE.search(ref)).is_none()

        run = step.get("run")
        if not isinstance(run, str):
            continue
        executable = _executable_run_text(run)
        assert_that(_GH_PR_CHECKOUT_RE.search(executable)).described_as(
            f"step {step.get('name')!r} must not run gh pr checkout",
        ).is_none()
        assert_that(_GIT_HEAD_FETCH_RE.search(executable)).described_as(
            f"step {step.get('name')!r} must not git fetch/pull/checkout",
        ).is_none()
        assert_that(_PULL_HEAD_REF_RE.search(executable)).described_as(
            f"step {step.get('name')!r} must not fetch pull/*/head",
        ).is_none()
        assert_that(_HEAD_REF_RE.search(executable)).described_as(
            f"step {step.get('name')!r} must not use pull_request.head sha/ref",
        ).is_none()

    assert_that(checkout_uses).is_equal_to([_pinned_checkout()])


def test_workflow_does_not_patch_cursor_workspace_trust() -> None:
    """#2023 defaults ``ai.providers.cursor.trust_workspace``; no CI patcher."""
    assert_that(
        (REPO_ROOT / "scripts" / "ci" / "enable_cursor_workspace_trust.py").exists(),
    ).is_false()
    names = [
        str(step.get("name", ""))
        for step in yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][
            "ai-review"
        ]["steps"]
    ]
    assert_that(names).does_not_contain("Enable Cursor workspace trust")
    assert_that(names).does_not_contain(
        "Checkout cursor-agent installer (matches this workflow)",
    )


def test_workflow_secret_scoped_to_review_step_only() -> None:
    """Chain credentials are injected only into the review step, gated on the chain.

    Secrets must not appear in workflow- or job-level env maps, nor in
    earlier steps (checkout, CLI install, uv sync, etc.), so PR-controlled
    code paths never receive a token before the trusted install completes.
    This is the ordering control audited in #1317. Since #2870 the review
    step is the only injection site: every chain credential travels under
    its SECRET name, forwarded by one literal expression gated on membership
    of the chain the secret-free lane job published (ADR-0011 A), never
    indexed dynamically and never selected by a variable's presence; the
    wrapper binds the active lane's. The lane job itself holds no secret.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    workflow_env = loaded.get("env")
    job_env = loaded["jobs"]["ai-review"].get("env")
    lane_credentials = (*CHAIN_CREDENTIALS.values(), GATEWAY_AUTH_ENV)
    for credential_env in lane_credentials:
        if workflow_env is not None:
            assert_that(workflow_env).does_not_contain_key(credential_env)
        if job_env is not None:
            assert_that(job_env).does_not_contain_key(credential_env)
    steps = loaded["jobs"]["ai-review"]["steps"]
    review_steps = [
        step for step in steps if str(step.get("name", "")).startswith("Run AI review")
    ]
    assert_that(review_steps).is_length(1)
    review_step = review_steps[0]
    # Exact-expression assertions, not substring checks: GitHub Actions has
    # no ternary, and `cond && '' || secret` degrades to always-secret because
    # '' is falsy — only the inverted form (secret in the TRUE branch) can
    # yield ''.
    for lane_id, secret in CHAIN_CREDENTIALS.items():
        assert_that(review_step["env"][secret]).described_as(secret).is_equal_to(
            f"${{{{ contains(fromJSON(needs.lane.outputs.chain), '{lane_id}')"
            f" && secrets.{secret} || '' }}}}",
        )
    # The variable the CLI reads for the gateway token, and the gateway
    # endpoint, are the wrapper's to set from the row; the workflow sets neither.
    assert_that(review_step["env"]).does_not_contain_key(GATEWAY_AUTH_ENV)
    assert_that(review_step["env"]).does_not_contain_key("ANTHROPIC_BASE_URL")
    # Every other step carries none of them.
    for step in steps:
        if step is review_step:
            continue
        for credential_env in lane_credentials:
            assert_that(step.get("env") or {}).described_as(
                f"step {step.get('name')!r}",
            ).does_not_contain_key(credential_env)
    # No `secrets.` reference anywhere in the job but the review step's
    # chain credentials, the App token mint, and the workflow token.
    for step in steps:
        blob = " ".join(
            str(value)
            for value in (
                *(step.get("env") or {}).values(),
                *(step.get("with") or {}).values(),
            )
        )
        for reference in re.findall(r"secrets\.[A-Za-z_][A-Za-z0-9_]*", blob):
            assert_that(reference).described_as(f"step {step.get('name')!r}").is_in(
                "secrets.GITHUB_TOKEN",
                "secrets.LINTRO_REVIEW_APP_ID",
                "secrets.LINTRO_REVIEW_APP_PRIVATE_KEY",
                *(f"secrets.{secret}" for secret in CHAIN_CREDENTIALS.values()),
            )
    assert_that(json.dumps(loaded["jobs"]["lane"])).does_not_contain("secrets.")
    # The scan above guards something only if it sees the chain secrets.
    review_blob = " ".join(str(value) for value in review_step["env"].values())
    assert_that(
        set(re.findall(r"secrets\.[A-Za-z_][A-Za-z0-9_]*", review_blob)),
    ).contains(
        *(f"secrets.{secret}" for secret in CHAIN_CREDENTIALS.values()),
    )


def test_workflow_reviews_pr_via_gh_not_working_tree() -> None:
    """The executable review command targets the PR and emits JSON.

    ``lintro review --pr`` collects the PR diff through the GitHub API, so the
    PR's changes are reviewed as data even though the checked-out tree is the
    base ref. Assert on the actual executable invocation line (skipping comment
    lines) so a stray comment mention can never satisfy the check on its own.
    """
    lines = SHELL_SCRIPT.read_text(encoding="utf-8").splitlines()
    command_lines = [
        line
        for line in lines
        if "uv run lintro review" in line and not line.lstrip().startswith("#")
    ]
    assert_that(command_lines).is_length(1)

    command = command_lines[0]
    assert_that(command).contains("--pr")
    assert_that(command).contains("--depth 1")
    assert_that(command).contains("--output json")
    # --post publishes the sticky review comment (and inline findings) on the PR.
    assert_that(command).contains("--post")


def _review_command_line() -> str:
    """Return the single executable ``lintro review`` line of the script.

    Comment lines are skipped so a mention in prose can never satisfy a
    check on the real invocation.

    Returns:
        The command line.
    """
    lines = SHELL_SCRIPT.read_text(encoding="utf-8").splitlines()
    command_lines = [
        line
        for line in lines
        if "uv run lintro review" in line and not line.lstrip().startswith("#")
    ]
    assert_that(command_lines).is_length(1)
    return command_lines[0]


def _executable_shell_lines() -> list[str]:
    """Return the script's non-comment lines.

    Returns:
        Lines with comments removed.
    """
    return [
        line
        for line in SHELL_SCRIPT.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]


def test_review_command_passes_the_downloaded_lint_report() -> None:
    """Linter facts reach the review through ``--lint-report``, not ``--with-lint``.

    The trusted job checks out the base ref, so running the tools in-process
    would lint main rather than the PR (#2571); the saved report from the
    untrusted lint job is the only correct source. The flag joins the existing
    invocation unchanged.
    """
    command = _review_command_line()

    # The flag is spliced in from an array that is only populated once a
    # report was actually downloaded (#2571 follow-up): a literal path on the
    # command line would pass a nonexistent file on fallback.
    assert_that(command).contains('"${lint_report_arg[@]}"')
    assert_that(command).does_not_contain("--lint-report")
    assert_that(command).does_not_contain("--with-lint")
    for flag in ("--pr", "--depth 1", "--post", "--output json"):
        assert_that(command).contains(flag)
    text = "\n".join(_executable_shell_lines())
    assert_that(text).contains('lint_report_arg=(--lint-report "$lint_report_path")')
    populate = text.index('lint_report_arg=(--lint-report "$lint_report_path")')
    guard = text.index('[[ -s "$lint_report_path" ]]')
    assert_that(guard).is_less_than(populate)


def test_review_job_runs_no_linter() -> None:
    """Neither the script nor the review job runs lintro's tools or PR code."""
    for line in _executable_shell_lines():
        assert_that(line).does_not_contain("--with-lint")
        assert_that(line).does_not_match(r"lintro\s+(chk|check|fmt|format)\b")
    for step in _ai_review_steps():
        run = str(step.get("run", ""))
        assert_that(run).does_not_contain("--with-lint")
        assert_that(run).does_not_match(r"lintro\s+(chk|check|fmt|format)\b")
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    permissions = loaded["jobs"]["ai-review"]["permissions"]
    # `gh run download` of the lint report needs actions: read, already
    # granted for review-state artifacts; nothing wider.
    assert_that(permissions["actions"]).is_equal_to("read")


def test_lint_report_download_is_keyed_on_the_located_run() -> None:
    """The script downloads only the run the head-pinned locator named.

    ``review_state_artifacts.py lint-report`` resolves the docker-ci run
    whose head SHA equals the PR head; ``gh run download`` is then given that
    run id and the one artifact name, never a search of its own.
    """
    text = "\n".join(_executable_shell_lines())

    assert_that(text).contains('review_state_artifacts.py" lint-report')
    assert_that(text).contains("sed -n 's/^run-id=//p'")
    downloads = [
        line for line in _executable_shell_lines() if "gh run download" in line
    ]
    assert_that(downloads).is_length(1)
    assert_that(downloads[0]).contains('gh run download "$lint_run_id"')
    assert_that(text).contains("--name linting-json-report")
    # The download is bounded so a stalled artifact cannot eat the budget.
    download_index = text.index("gh run download")
    assert_that(text[:download_index].rsplit("\n", 3)[-2]).contains("timeout")


def test_missing_lint_report_degrades_to_a_header_note() -> None:
    """No report for this head means a visible note, never an abort.

    When nothing was downloaded the script passes no ``--lint-report`` at
    all; it passes ``--lint-report-missing`` with the reason instead, and
    lintro renders the fixed "linter facts unavailable for this head" note
    in the review header. The script's own log line uses the same words so
    the Actions log and the posted comment agree.
    """
    text = "\n".join(_executable_shell_lines())

    assert_that(text).contains("linter facts unavailable for this head")
    assert_that(text).does_not_contain('[[ -s "$lint_report_path" ]] || exit')
    # No `exit` between the locator and the review invocation: absence is
    # handled by falling through to the review with the (missing) path.
    start = text.index('review_state_artifacts.py" lint-report')
    end = text.index("uv run lintro review")
    assert_that(text[start:end]).does_not_match(r"\bexit\b")


#: Lint-report wait policy (#2571 follow-up): docker-ci.yml and ai-review.yml
#: start on the same push, so the report is polled for up to ten minutes
#: before the review falls back to running without linter facts.
LINT_REPORT_POLL_SECONDS = 30
LINT_REPORT_WAIT_SECONDS = 10 * 60


def _shell_default(name: str) -> int:
    """Return the env-overridable default a script variable declares.

    Args:
        name: Variable declared as ``NAME="${NAME:-<default>}"``.

    Returns:
        The declared default.
    """
    matches = re.findall(
        rf'^{name}="\$\{{{name}:-(\d+)\}}"\s*$',
        SHELL_SCRIPT.read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    assert_that(matches).described_as(
        f"run-ai-review.sh must declare {name} once, env-overridable",
    ).is_length(1)
    return int(matches[0])


def test_lint_report_wait_is_bounded_at_ten_minutes() -> None:
    """The exact-head report is polled every 30 s for at most 10 minutes.

    Both values are script variables with an env override so the tests
    below can shrink them; the defaults are the policy and are pinned here.
    """
    assert_that(_shell_default("LINT_REPORT_POLL_SECONDS")).is_equal_to(
        LINT_REPORT_POLL_SECONDS,
    )
    assert_that(_shell_default("LINT_REPORT_WAIT_SECONDS")).is_equal_to(
        LINT_REPORT_WAIT_SECONDS,
    )
    text = "\n".join(_executable_shell_lines())
    locate = text.index('review_state_artifacts.py" lint-report')
    assert_that(text.index("while :; do")).described_as(
        "the locator call must sit inside the poll loop",
    ).is_less_than(locate)
    assert_that(text).contains('sleep "$lint_sleep"')
    assert_that(text).contains("lint_sleep=$((LINT_REPORT_WAIT_SECONDS - lint_waited))")
    assert_that(text).contains('"$lint_waited" -ge "$LINT_REPORT_WAIT_SECONDS"')
    assert_that(text).contains("lint_waited=$((SECONDS - lint_wait_started))")


_LINT_PR_NUMBER = 12
_LINT_HEAD_SHA = "0123456789abcdef0123456789abcdef01234567"
_LINT_RUN_ID = 777


def _write_stub(bin_dir: Path, name: str, body: str) -> None:
    """Write an executable stub binary into a PATH shim directory.

    Args:
        bin_dir: Directory prepended to PATH for the script under test.
        name: Binary name to shadow (``gh``, ``uv``).
        body: Bash script body executed when the stub is invoked.
    """
    stub = bin_dir / name
    stub.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    stub.chmod(0o755)


def _run_review_with_lint_stubs(
    tmp_path: Path,
    *,
    report_appears_on_poll: int | None,
    wait_seconds: int,
    poll_seconds: str = "1",
    download_fails: bool = False,
    extra_env: dict[str, str] | None = None,
    seed_state: bool = False,
) -> tuple[str, list[str], int]:
    """Run the script end to end with ``gh`` and ``uv`` stubbed.

    The ``gh`` stub answers the locator's API calls: the PR head, the
    docker-ci run listing for that head (empty until the ``report_appears_on_poll``-th
    listing), the run's artifacts, and ``gh run download`` (writes the JSON
    report). The ``uv`` stub records the assembled ``lintro review`` argv and
    exits 0 so the classifier sees a produced review.

    Args:
        tmp_path: Per-test scratch directory.
        report_appears_on_poll: 1-based locator poll on which the run listing
            first carries the report; ``None`` means it never appears.
        wait_seconds: ``LINT_REPORT_WAIT_SECONDS`` override.
        poll_seconds: ``LINT_REPORT_POLL_SECONDS`` override; defaults to 1 s.
        download_fails: Make the stubbed ``gh run download`` exit non-zero.
        extra_env: Further environment for the script, e.g. the on-request
            review inputs.
        seed_state: Put a prior round's state file in the state directory,
            as the workflow's download step does before the script runs.

    Returns:
        The script's combined output, the recorded ``uv`` argv, and the
        number of run listings the locator made.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    if seed_state:
        (state_dir / "review-state.json").write_text("{}\n", encoding="utf-8")
    listing_count = tmp_path / "listings"
    uv_argv = tmp_path / "uv-argv"
    appears_on = "never" if report_appears_on_poll is None else report_appears_on_poll
    runs_payload = json.dumps(
        {
            "workflow_runs": [
                {
                    "id": _LINT_RUN_ID,
                    "event": "pull_request",
                    "status": "in_progress",
                    "path": ".github/workflows/docker-ci.yml",
                    "created_at": "2026-09-11T12:00:00Z",
                    "head_sha": _LINT_HEAD_SHA,
                },
            ],
        },
        separators=(",", ":"),
    )
    _write_stub(
        bin_dir,
        "gh",
        f"""
        set -euo pipefail
        if [[ "$1" == "run" && "$2" == "download" ]]; then
            if [[ "${{LINT_STUB_DOWNLOAD_FAILS:-0}}" == "1" ]]; then
                echo "stub: download failed" >&2
                exit 1
            fi
            dir=""
            while [[ $# -gt 0 ]]; do
                if [[ "$1" == "--dir" ]]; then dir="$2"; shift; fi
                shift
            done
            printf '{{"tool_results":[]}}\\n' >"$dir/results.json"
            exit 0
        fi
        [[ "$1" == "api" ]] || exit 1
        case "$2" in
            repos/lgtm-hq/py-lintro/pulls/{_LINT_PR_NUMBER}*)
                if [[ "${{LINT_STUB_PR_FAILS:-0}}" == "1" ]]; then
                    echo "stub: HTTP 502" >&2
                    exit 1
                elif [[ "${{LINT_STUB_PR_EMPTY:-0}}" == "1" ]]; then
                    :
                elif [[ -n "${{LINT_STUB_PR_JSON:-}}" ]]; then
                    printf '%s\\n' "$LINT_STUB_PR_JSON"
                else
                    printf '{{"state":"open","draft":false,"head":{{"sha":"{_LINT_HEAD_SHA}","repo":{{"full_name":"lgtm-hq/py-lintro"}}}}}}\\n'
                fi ;;
            repos/lgtm-hq/py-lintro/actions/workflows/docker-ci.yml/runs*)
                n=$(cat "{listing_count}" 2>/dev/null || echo 0)
                n=$((n + 1))
                printf '%s\\n' "$n" >"{listing_count}"
                if [[ "{appears_on}" != "never" && "$n" -ge "{appears_on}" ]]; then
                    printf '%s\\n' '{runs_payload}'
                else
                    printf '{{"workflow_runs":[]}}\\n'
                fi ;;
            repos/lgtm-hq/py-lintro/actions/runs/{_LINT_RUN_ID}/artifacts*)
                printf '{{"artifacts":[{{"id":1,"name":"linting-json-report","expired":false}}]}}\\n' ;;
            *) exit 1 ;;
        esac
        """,
    )
    _write_stub(
        bin_dir,
        "uv",
        f"""
        printf '%s\\n' "$@" >"{uv_argv}"
        printf '{{"findings":[],"metadata":{{}}}}\\n'
        exit 0
        """,
    )
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "HOME": str(tmp_path / "home"),
        **_lane(),
        CREDENTIAL_ENV: "test-token",
        "PR_NUMBER": str(_LINT_PR_NUMBER),
        "GITHUB_REPOSITORY": "lgtm-hq/py-lintro",
        "LINTRO_REVIEW_STATE_DIR": str(state_dir),
        "LINT_REPORT_POLL_SECONDS": poll_seconds,
        "LINT_REPORT_WAIT_SECONDS": str(wait_seconds),
        "LINT_STUB_DOWNLOAD_FAILS": "1" if download_fails else "0",
        **(extra_env or {}),
    }
    # Output goes to a file, not a captured pipe: the script's heartbeat
    # ``sleep`` outlives the EXIT trap and would hold a pipe open for 15 s.
    output = tmp_path / "output.log"
    with output.open("w", encoding="utf-8") as sink:
        completed = subprocess.run(  # nosec B603 - fixed argv run against a repo script in a controlled test; shell=False, no user shell input
            [str(SHELL_SCRIPT)],
            stdout=sink,
            stderr=subprocess.STDOUT,
            check=False,
            env=env,
            timeout=60,
        )
    (tmp_path / "exit-code").write_text(str(completed.returncode), encoding="utf-8")
    argv = uv_argv.read_text(encoding="utf-8").splitlines() if uv_argv.exists() else []
    # No listing file: the script stopped before polling (a refused input).
    listings = (
        int(listing_count.read_text(encoding="utf-8").strip() or 0)
        if listing_count.exists()
        else 0
    )
    return output.read_text(encoding="utf-8"), argv, listings


def test_lint_report_appearing_during_the_wait_reaches_the_review(
    tmp_path: Path,
) -> None:
    """A report uploaded while the script polls is downloaded and passed.

    The first two locator polls find no docker-ci run for the head (the
    lint job is still running); the third does. The script must keep
    polling instead of falling back after the first miss, then hand the
    downloaded file to ``--lint-report``.
    """
    output, argv, listings = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=3,
        wait_seconds=30,
    )

    assert_that(listings).is_equal_to(3)
    assert_that(output).matches(r"retrying in 1s \(waited [0-2]/30s\)")
    assert_that(output).matches(r"retrying in 1s \(waited [1-5]/30s\)")
    assert_that(output).contains(
        f"linting-json-report from docker-ci run {_LINT_RUN_ID} "
        f"(head {_LINT_HEAD_SHA}) after ",
    )
    assert_that(argv[:3]).is_equal_to(["run", "lintro", "review"])
    assert_that(argv).contains("--lint-report")
    report_path = argv[argv.index("--lint-report") + 1]
    assert_that(report_path).ends_with("/results.json")
    assert_that(argv).contains("--pr", str(_LINT_PR_NUMBER), "--post")


def test_lint_report_never_appearing_falls_back_after_the_bound(
    tmp_path: Path,
) -> None:
    """When the bound expires the review still runs, without the flag.

    The locator is polled at 0 s, 1 s and 2 s of wall clock (bound 2 s at a
    1 s interval; the locator's own run time counts) and then the script
    stops waiting. No ``--lint-report`` is passed, so
    lintro renders only its own "linter facts unavailable" note rather than
    a second "not readable" note for a path that never existed.
    """
    output, argv, listings = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=None,
        wait_seconds=2,
    )

    # Wall-clock bound at 1 s granularity: the locator itself takes time, so
    # the loop makes two or three listings before the 2 s deadline passes.
    assert_that(listings).is_between(1, 3)
    assert_that(output).matches(
        r"linter facts unavailable for this head: no linting-json-report "
        rf"for head {_LINT_HEAD_SHA} after [2-9]s",
    )
    assert_that(argv[:3]).is_equal_to(["run", "lintro", "review"])
    assert_that(argv).does_not_contain("--lint-report")
    assert_that(argv).does_not_contain("--with-lint")
    assert_that(argv).contains("--pr", str(_LINT_PR_NUMBER), "--post")
    missing = argv[argv.index("--lint-report-missing") + 1]
    assert_that(missing).matches(
        rf"^no linting-json-report for head {_LINT_HEAD_SHA} after [0-9]+s$",
    )


def test_lint_report_fallback_passes_no_report_argument_at_all(
    tmp_path: Path,
) -> None:
    """The fallback argv carries no report path in any position.

    Guards against the pre-follow-up shape, where ``--lint-report`` was
    always passed with a path inside the scratch download directory.
    """
    _output, argv, _listings = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=None,
        wait_seconds=0,
    )

    assert_that(argv).is_not_empty()
    assert_that([arg for arg in argv if arg.endswith("results.json")]).is_empty()
    assert_that(argv).does_not_contain("--lint-report")


@pytest.mark.parametrize(
    "action",
    [
        "step-security/harden-runner",
        "actions/checkout",
        "actions/setup-node",
        "actions/create-github-app-token",
        "actions/download-artifact",
        "actions/upload-artifact",
        "actions/github-script",
    ],
)
def test_workflow_uses_pinned_actions(*, action: str) -> None:
    """The reviewed workflow keeps using each action it depends on.

    Membership of the action is the assertion; the SHA it resolves to is
    derived from the workflow files (#2432), and its shape -- a 40-hex commit
    with a ``# vX.Y.Z`` comment, identical across every workflow -- is enforced
    by ``pinned_action_shas`` in ``tests/scripts/test_action_pins.py``.

    Args:
        action: The ``owner/repo`` identifier expected in the workflow.
    """
    assert_that(actions_used_in(WORKFLOW)).contains(action)
    assert_that(WORKFLOW.read_text(encoding="utf-8")).contains(action_pin(action))


def test_workflow_mints_lintro_review_app_token_for_posting() -> None:
    """The App token is minted repo-scoped and used only for ``--post``.

    ``gh`` still fetches the PR diff with the workflow ``GITHUB_TOKEN``. The
    mint step must not pass ``owner:`` (that would mint an org-wide token)
    and must not be a second checkout.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = loaded["jobs"]["ai-review"]["steps"]

    mint_steps = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith("actions/create-github-app-token@")
    ]
    assert_that(mint_steps).is_length(1)
    mint = mint_steps[0]
    assert_that(mint["id"]).is_equal_to("lintro-review-app")
    assert_that(mint["uses"]).is_equal_to(
        action_pin("actions/create-github-app-token"),
    )
    mint_with = mint["with"]
    assert_that(mint_with["app-id"]).is_equal_to(
        "${{ secrets.LINTRO_REVIEW_APP_ID }}",
    )
    assert_that(mint_with["private-key"]).is_equal_to(
        "${{ secrets.LINTRO_REVIEW_APP_PRIVATE_KEY }}",
    )
    assert_that(mint_with["permission-issues"]).is_equal_to("write")
    assert_that(mint_with["permission-pull-requests"]).is_equal_to("write")
    assert_that(mint_with).does_not_contain_key("permission-contents")
    assert_that(mint_with).does_not_contain_key("owner")
    assert_that(mint_with).does_not_contain_key("repositories")
    assert_that(_is_checkout_like_action(mint["uses"])).is_false()

    review_steps = [
        step for step in steps if str(step.get("name", "")).startswith("Run AI review")
    ]
    assert_that(review_steps).is_length(1)
    review_inputs = review_steps[0]["with"]
    assert_that(review_inputs["post-token"]).is_equal_to(
        "${{ steps.lintro-review-app.outputs.token }}",
    )
    assert_that(review_inputs["read-token"]).is_equal_to(
        "${{ secrets.GITHUB_TOKEN }}",
    )

    mint_index = steps.index(mint)
    review_index = steps.index(review_steps[0])
    assert_that(review_index).is_equal_to(mint_index + 1)

    app_secret_values = (
        "${{ secrets.LINTRO_REVIEW_APP_ID }}",
        "${{ secrets.LINTRO_REVIEW_APP_PRIVATE_KEY }}",
        "${{ steps.lintro-review-app.outputs.token }}",
    )
    for step in steps:
        if step is mint or step is review_steps[0]:
            continue
        step_env = step.get("env") or {}
        step_with = step.get("with") or {}
        blob = " ".join(
            str(value) for value in (*step_env.values(), *step_with.values())
        )
        for secret_value in app_secret_values:
            assert_that(blob).described_as(
                f"step {step.get('name')!r}",
            ).does_not_contain(
                secret_value,
            )


def test_workflow_never_puts_an_api_key_in_scope() -> None:
    """ANTHROPIC_API_KEY appears nowhere in the review workflow.

    Two reasons, both load-bearing. Its account balance is depleted, so an API
    key in scope buys nothing; and lintro's bare-mode detection treats a
    reachable ``ANTHROPIC_API_KEY`` as proof that a bare ``claude`` invocation
    can authenticate, which is exactly the wrong conclusion here (#1838/#1894).
    """
    content = WORKFLOW.read_text(encoding="utf-8")
    loaded = yaml.safe_load(content)

    steps = loaded["jobs"]["ai-review"]["steps"]
    for step in steps:
        assert_that(step.get("env") or {}).described_as(
            f"step {step.get('name')!r}",
        ).does_not_contain_key("ANTHROPIC_API_KEY")

    assert_that(loaded.get("env") or {}).does_not_contain_key("ANTHROPIC_API_KEY")
    assert_that(loaded["jobs"]["ai-review"].get("env") or {}).does_not_contain_key(
        "ANTHROPIC_API_KEY",
    )


def test_workflow_forbids_bare_mode_for_the_cli_transport() -> None:
    """The review action pins ``LINTRO_CLI_BARE`` to ``never``.

    ``claude --bare`` disables OAuth session login and authenticates only
    against an API key, so sending it would break the very credential this job
    runs on. AUTO would resolve the same way with no API key in scope; pinning
    it makes CI independent of that detection.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    review_steps = [
        step
        for step in loaded["jobs"]["ai-review"]["steps"]
        if str(step.get("name", "")).startswith("Run AI review")
    ]
    assert_that(review_steps).is_length(1)
    # A step env value would not reach the wrapper: the action's allowlist
    # drops it and sets its own.
    assert_that(review_steps[0]["env"]).does_not_contain_key("LINTRO_CLI_BARE")
    assert_that(review.AGENT_SETTINGS["LINTRO_CLI_BARE"]).is_equal_to("never")


def test_workflow_installs_the_cli_from_the_dockerfile_pin() -> None:
    """Agent CLI versions are resolved, not hard-coded in the workflow.

    A second pin site would drift from ``docker/ai-tools.Dockerfile``, and the
    dogfood would then review with a CLI version the contract tests never
    checked. Cursor's calendar build id is not semver, so it is resolved
    without ``--exact``.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    steps = loaded["jobs"]["ai-review"]["steps"]
    resolve_steps = [
        step for step in steps if "ai_tools_arg_pin.py" in str(step.get("run", ""))
    ]
    assert_that(resolve_steps).is_length(3)

    claude_pins = next(step for step in resolve_steps if step.get("id") == "pins")
    pin_run = claude_pins["run"]
    assert_that(pin_run).contains("NODE_VERSION")
    assert_that(pin_run).contains("CLAUDE_CODE_VERSION")
    assert_that(pin_run).contains("--exact")
    assert_that(pin_run).does_not_contain("CURSOR_AGENT_VERSION")

    cursor_pins = next(
        step for step in resolve_steps if step.get("id") == "cursor-pins"
    )
    assert_that(cursor_pins["if"]).is_equal_to(
        "${{ needs.lane.outputs.provider == 'cursor' }}",
    )
    assert_that(cursor_pins["run"]).contains("CURSOR_AGENT_VERSION")
    assert_that(cursor_pins["run"]).contains("CURSOR_AGENT_SHA256_X64")
    assert_that(cursor_pins["run"]).does_not_contain("--exact")

    claude_install_steps = [
        step
        for step in steps
        if str(step.get("run", "")).strip() == "scripts/ci/install-claude-cli.sh"
    ]
    assert_that(claude_install_steps).is_length(1)
    assert_that(claude_install_steps[0]["if"]).is_equal_to(
        "${{ needs.lane.outputs.provider == 'anthropic' }}",
    )
    assert_that(claude_install_steps[0]["env"]["CLAUDE_CODE_VERSION"]).is_equal_to(
        "${{ steps.pins.outputs.claude-code-version }}",
    )

    cursor_install_steps = [
        step
        for step in steps
        if str(step.get("run", "")).strip() == "scripts/ci/install-cursor-agent.sh"
    ]
    assert_that(cursor_install_steps).is_length(1)
    cursor_install = cursor_install_steps[0]
    assert_that(cursor_install["if"]).is_equal_to(
        "${{ needs.lane.outputs.provider == 'cursor' }}",
    )
    cursor_env = cursor_install["env"]
    assert_that(cursor_env["CURSOR_AGENT_VERSION"]).is_equal_to(
        "${{ steps.cursor-pins.outputs.cursor-agent-version }}",
    )
    assert_that(cursor_env["CURSOR_AGENT_SHA256_X64"]).is_equal_to(
        "${{ steps.cursor-pins.outputs.cursor-agent-sha256-x64 }}",
    )

    # Codex lane (#2472): Renovate-pinned npm install, gated on the provider.
    # The codex pin step is the invocation PR's third ai_tools_arg_pin.py
    # call site — resolve_steps counts three.
    codex_pins = next(step for step in resolve_steps if step.get("id") == "codex-pins")
    assert_that(codex_pins["if"]).is_equal_to(
        "${{ needs.lane.outputs.provider == 'openai' }}",
    )
    assert_that(codex_pins["run"]).contains("CODEX_VERSION")
    assert_that(codex_pins["run"]).contains("--exact")

    codex_install_steps = [
        step
        for step in steps
        if str(step.get("run", "")).strip() == "scripts/ci/install-codex-cli.sh"
    ]
    assert_that(codex_install_steps).is_length(1)
    codex_install = codex_install_steps[0]
    assert_that(codex_install["if"]).is_equal_to(
        "${{ needs.lane.outputs.provider == 'openai' }}",
    )
    assert_that(codex_install["env"]["CODEX_VERSION"]).is_equal_to(
        "${{ steps.codex-pins.outputs.codex-version }}",
    )


# The wildcard #2353 once granted for GitHub's hosted-runner watchdog
# domain. harden-runner v2.21.1 allows it from GitHub meta itself, so the
# AI Review job allowlists no wildcard at all (#2352, #2488).
_WATCHDOG_WILDCARD_ENDPOINT = "*.githubapp.com:443"


def test_workflow_allows_the_npm_registry_egress() -> None:
    """Harden-runner permits the endpoints the pinned CLI install needs.

    The runner blocks egress by default, so a missing endpoint turns the CLI
    install — not the review — into the failure, which reads as an unrelated
    outage. Provider hosts are not written here at all: the allowlist is the
    static GitHub and toolchain hosts plus the chain's hosts the lane job
    derived from the manifest (ADR-0011 A).
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    harden_steps = [
        step
        for step in loaded["jobs"]["ai-review"]["steps"]
        if isinstance(step.get("uses"), str)
        and step["uses"].startswith("step-security/harden-runner@")
    ]
    assert_that(harden_steps).is_length(1)
    endpoints_raw = harden_steps[0]["with"]["allowed-endpoints"]
    assert_that(endpoints_raw).contains("${{ env.AI_REVIEW_LANE_EGRESS }}")
    endpoints = endpoints_raw.replace("${{ env.AI_REVIEW_LANE_EGRESS }}", "").split()
    assert_that(endpoints).contains(
        "registry.npmjs.org:443",
        "nodejs.org:443",
        "release-assets.githubusercontent.com:443",
        "pipelines.actions.githubusercontent.com:443",
        "results-receiver.actions.githubusercontent.com:443",
    )
    # No hosted-runner watchdog grant (#2352, #2488): harden-runner v2.21.1
    # allows *.githubapp.com from GitHub meta, so the wildcard #2353 added is
    # redundant, and with it gone no wildcard of any kind is permitted here.
    assert_that(endpoints).does_not_contain(_WATCHDOG_WILDCARD_ENDPOINT)
    manifest_hosts = {
        host
        for row in json.loads(MANIFEST.read_text(encoding="utf-8"))["lanes"].values()
        for host in row["egress"]
    }
    for endpoint in endpoints:
        assert_that(endpoint).described_as(endpoint).does_not_contain("*")
        assert_that(endpoint.lower()).described_as(endpoint).does_not_contain(
            "githubapp.com",
        )
        # A provider host is defined in the manifest and nowhere else.
        assert_that(endpoint).described_as(endpoint).is_not_in(*sorted(manifest_hosts))
    job_env = loaded["jobs"]["ai-review"]["env"]
    assert_that(job_env["AI_REVIEW_LANE_EGRESS"]).is_equal_to(
        "${{ needs.lane.outputs.egress }}",
    )
    for name in job_env:
        assert_that(name).does_not_match(r"^AI_REVIEW_(CURSOR|OPENAI|ZAI)_EGRESS$")


def test_run_ai_review_tees_under_pipefail() -> None:
    """The review pipeline must tee output and fail when the CLI exits non-zero."""
    shell_text = SHELL_SCRIPT.read_text(encoding="utf-8")
    assert_that(shell_text).contains("set -euo pipefail")
    assert_that(shell_text).contains("PYTHONUNBUFFERED=1")
    assert_that(shell_text).contains('>"$output_file" 2>&1 &')
    assert_that(shell_text).contains('kill -TERM "$lintro_pid"')
    assert_that(shell_text).contains('tail --pid="$lintro_pid"')
    assert_that(shell_text).contains("ps -o sid=")
    assert_that(shell_text).contains('"$sid" == "$child"')
    assert_that(shell_text).contains("kill -KILL")
    assert_that(shell_text).contains("trap '' TERM")
    assert_that(shell_text).contains("reaped=$?")
    assert_that(shell_text).contains("sleep 0.5")
    assert_that(shell_text).contains("[ai-review] still running")
    assert_that(shell_text).contains("persist-on-SIGTERM enabled")
    assert_that(shell_text).contains("review_state_artifacts.py")
    assert_that(shell_text).contains(
        'upload --suffix "$suffix" --budget-seconds "$budget"',
    )
    assert_that(shell_text).contains("timeout --signal=TERM --kill-after=1")
    assert_that(shell_text).contains("_CANCEL_UPLOAD_BUDGET_SECONDS=2")
    assert_that(shell_text).contains(
        '_upload_review_state inline "${_CANCEL_UPLOAD_BUDGET_SECONDS}"',
    )
    inline_call = '_upload_review_state inline "${_CANCEL_UPLOAD_BUDGET_SECONDS}"'
    assert_that(shell_text.index(inline_call)).is_less_than(
        shell_text.rindex("classify_review_outcome.py"),
    )
    assert_that(shell_text).contains("ckpt-${elapsed}")
    assert_that(shell_text).contains("unset ACTIONS_RUNTIME_TOKEN ACTIONS_RESULTS_URL")
    assert_that(shell_text).contains(
        'ACTIONS_RUNTIME_TOKEN="${REVIEW_STATE_RUNTIME_TOKEN}"',
    )
    result = subprocess.run(  # nosec B603 B607 - fixed bash argv in a controlled test; binary name resolved from PATH, not attacker-controlled; shell=False
        [
            "bash",
            "-c",
            'set -euo pipefail; set +e; false | tee /dev/null; status=$?; exit "$status"',
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert_that(result.returncode).is_not_equal_to(0)


def test_term_immune_log_mirror_is_reaped_with_sigkill() -> None:
    """A ``trap '' TERM`` tail must not block wait after the review exits."""
    result = subprocess.run(  # nosec B603 B607 - fixed bash argv in a controlled test; binary name resolved from PATH, not attacker-controlled; shell=False
        [
            "bash",
            "-c",
            """
            set -euo pipefail
            tmp="$(mktemp)"
            : >"$tmp"
            ( sleep 0.2; printf '{}\\n' >"$tmp" ) &
            child=$!
            (trap '' TERM; tail --pid="$child" -n +1 -f "$tmp") &
            log_pid=$!
            wait "$child"
            status=$?
            while kill -0 "$child" 2>/dev/null; do
              wait "$child"
              status=$?
            done
            kill -KILL "$log_pid" 2>/dev/null || true
            wait "$log_pid" 2>/dev/null || true
            rm -f "$tmp"
            exit "$status"
            """,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert_that(result.returncode).is_equal_to(0)


def test_review_timeout_fits_inside_the_job_timeout() -> None:
    """The CLI transport profile timeout fires before the job ``timeout-minutes``.

    The two values are load-bearing together: when the job budget is exhausted
    first, the Actions runner kills the review mid-flight, no JSON error
    envelope is written, and ``classify_review_outcome.py`` reads a truncated
    output file (how PR #1916's review died under 600 s / 15 min). The
    invariant is ``ceil(cli_timeout / 60) + setup overhead + lint-report wait
    + posting margin <= timeout-minutes``, with ~7 minutes observed for
    harden-runner + checkout + Node/claude install + uv sync, up to
    ``LINT_REPORT_WAIT_SECONDS`` spent waiting for the exact-head lint report
    (#2571), and a 1-minute posting margin. Bump the values together —
    ``CLI_REVIEW_TIMEOUT_SECONDS`` and ``LINT_REPORT_WAIT_SECONDS`` in
    run-ai-review.sh (the former kept in sync with
    ``ai.transports.cli.timeout`` / DEFAULT_CLI_TIMEOUT) and
    ``timeout-minutes`` in ai-review.yml. The review invocation itself must
    not pass a hand-tuned ``--timeout`` once the profile default covers it
    (#1923).
    """
    setup_overhead_minutes = 7
    posting_margin_minutes = 1
    lint_report_wait_minutes = math.ceil(
        _shell_default("LINT_REPORT_WAIT_SECONDS") / 60,
    )

    shell_text = SHELL_SCRIPT.read_text(encoding="utf-8")
    # Collapse backslash continuations so a flag wrapped onto its own line
    # cannot hide from the single-line assertion below.
    joined_text = shell_text.replace("\\\n", " ")
    command_lines = [
        line
        for line in joined_text.splitlines()
        if "uv run lintro review" in line and not line.lstrip().startswith("#")
    ]
    assert_that(command_lines).is_length(1)
    assert_that(command_lines[0]).does_not_contain("--timeout")

    timeout_matches = re.findall(
        r"^CLI_REVIEW_TIMEOUT_SECONDS=(\d+)\s*$",
        shell_text,
        flags=re.MULTILINE,
    )
    assert_that(timeout_matches).described_as(
        "run-ai-review.sh must declare CLI_REVIEW_TIMEOUT_SECONDS for the "
        "job-budget invariant (kept in sync with DEFAULT_CLI_TIMEOUT)",
    ).is_length(1)
    assert_that(float(timeout_matches[0])).described_as(
        "the CLI_REVIEW_TIMEOUT_SECONDS documentation variable in "
        "run-ai-review.sh has drifted from transport.DEFAULT_CLI_TIMEOUT",
    ).is_equal_to(transport.DEFAULT_CLI_TIMEOUT)
    review_timeout_minutes = math.ceil(transport.DEFAULT_CLI_TIMEOUT / 60)

    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    job_timeout_minutes = loaded["jobs"]["ai-review"]["timeout-minutes"]

    # One locate may straddle the wall-clock deadline: three gh sequences
    # (PR head, run listing, artifact listing) of three 30 s attempts each
    # plus retry sleeps (scripts/ci/review_state_artifacts.py), ~4.6 min.
    locate_overshoot_minutes = 5
    budget = review_timeout_minutes + setup_overhead_minutes
    budget += lint_report_wait_minutes + locate_overshoot_minutes
    budget += posting_margin_minutes
    assert_that(job_timeout_minutes).described_as(
        f"timeout-minutes ({job_timeout_minutes}) must cover the CLI profile "
        f"timeout ({review_timeout_minutes} min) plus "
        f"{setup_overhead_minutes} min setup, "
        f"{lint_report_wait_minutes} min lint-report wait, "
        f"{locate_overshoot_minutes} min locate overshoot and "
        f"{posting_margin_minutes} min posting margin — bump it together "
        "with CLI_REVIEW_TIMEOUT_SECONDS / LINT_REPORT_WAIT_SECONDS",
    ).is_greater_than_or_equal_to(budget)


def _ai_review_steps() -> list[Any]:
    """Return the parsed AI-review job steps.

    Returns:
        Step mappings from ``ai-review.yml``.
    """
    loaded = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = loaded["jobs"]["ai-review"]["steps"]
    assert_that(steps).is_instance_of(list)
    return list(steps)


def test_workflow_locates_prior_state_via_existing_script() -> None:
    """Prior-state lookup extends ``run-ai-review.sh``, not a new script."""
    steps = _ai_review_steps()
    locate_steps = [
        step for step in steps if step.get("name") == "Locate prior review-state run"
    ]
    assert_that(locate_steps).is_length(1)
    locate = locate_steps[0]
    assert_that(locate["id"]).is_equal_to("prior-state")
    assert_that(locate.get("continue-on-error")).is_true()
    run = locate["run"]
    assert_that(run).contains("scripts/ci/review_state_artifacts.py")
    assert_that(run).contains("scripts/ci/run-ai-review.sh --locate-prior-state")
    assert_that(run).contains("GITHUB_OUTPUT")
    env = locate["env"]
    assert_that(env["PR_NUMBER"]).is_equal_to("${{ env.AI_REVIEW_PR }}")
    assert_that(env["GITHUB_REPOSITORY"]).is_equal_to("${{ github.repository }}")
    assert_that(env["GITHUB_RUN_ID"]).is_equal_to("${{ github.run_id }}")
    # A rerun keeps run_id and bumps run_attempt; the locator needs both to
    # resume this run's own cancelled attempt (#2506).
    assert_that(env["GITHUB_RUN_ATTEMPT"]).is_equal_to("${{ github.run_attempt }}")
    assert_that(env["GH_TOKEN"]).is_equal_to("${{ secrets.GITHUB_TOKEN }}")
    for credential_env in PROVIDER_CREDENTIAL_ENVS:
        assert_that(env).does_not_contain_key(credential_env)


def test_workflow_downloads_prior_state_across_runs() -> None:
    """Cross-run download uses the pinned action and skips when no run-id."""
    steps = _ai_review_steps()
    download_steps = [
        step
        for step in steps
        if isinstance(step.get("uses"), str)
        and str(step["uses"]).startswith("actions/download-artifact@")
    ]
    assert_that(download_steps).is_length(1)
    download = download_steps[0]
    assert_that(download.get("continue-on-error")).is_true()
    assert_that(download["if"]).is_equal_to("steps.prior-state.outputs.run-id != ''")
    download_with = download["with"]
    assert_that(download_with["run-id"]).is_equal_to(
        "${{ steps.prior-state.outputs.run-id }}",
    )
    assert_that(download_with["pattern"]).is_equal_to(
        "lintro-review-state-pr-${{ env.AI_REVIEW_PR }}-*",
    )
    assert_that(download_with["merge-multiple"]).is_true()
    assert_that(download_with["github-token"]).is_equal_to(
        "${{ secrets.GITHUB_TOKEN }}",
    )
    assert_that(download_with["path"]).is_equal_to("ai-review-state")


def test_workflow_uploads_state_artifacts_on_always() -> None:
    """The final upload is always() and no-ops when no state files exist."""
    steps = _ai_review_steps()
    upload_steps = [
        step
        for step in steps
        if isinstance(step.get("uses"), str)
        and str(step["uses"]).startswith("actions/upload-artifact@")
    ]
    assert_that(upload_steps).is_length(1)
    upload = upload_steps[0]
    assert_that(upload["if"]).is_equal_to("always()")
    upload_with = upload["with"]
    name = str(upload_with["name"])
    assert_that(name).contains("lintro-review-state-pr-")
    assert_that(name).contains("env.AI_REVIEW_PR")
    assert_that(name).contains("github.run_attempt")
    assert_that(name).contains("-final")
    assert_that(upload_with["path"]).is_equal_to("ai-review-state/")
    assert_that(upload_with["if-no-files-found"]).is_equal_to("ignore")
    assert_that(upload_with["retention-days"]).is_equal_to(90)


def test_workflow_keeps_mint_immediately_before_review() -> None:
    """Artifact plumbing must not sit between the App token and ``--post``."""
    steps = _ai_review_steps()
    names = [str(step.get("name", "")) for step in steps]
    mint_index = names.index("Mint lintro-review App token")
    review_index = next(
        index for index, name in enumerate(names) if name.startswith("Run AI review")
    )
    upload_index = names.index("Upload review-state artifacts")
    locate_index = names.index("Locate prior review-state run")
    download_index = names.index("Download prior review-state artifacts")
    runtime_index = names.index("Expose Actions runtime for state upload")
    assert_that(review_index).is_equal_to(mint_index + 1)
    assert_that(locate_index).is_less_than(mint_index)
    assert_that(download_index).is_less_than(mint_index)
    assert_that(runtime_index).is_less_than(mint_index)
    assert_that(upload_index).is_greater_than(review_index)


def test_workflow_exports_runtime_token_into_review_step() -> None:
    """In-step upload needs the runtime token that ``run:`` steps lack."""
    steps = _ai_review_steps()
    runtime = next(
        step
        for step in steps
        if step.get("name") == "Expose Actions runtime for state upload"
    )
    assert_that(runtime["id"]).is_equal_to("artifact-runtime")
    assert_that(str(runtime["uses"])).starts_with("actions/github-script@")
    review = next(
        step for step in steps if str(step.get("name", "")).startswith("Run AI review")
    )
    assert_that(review["env"]["ACTIONS_RUNTIME_TOKEN"]).is_equal_to(
        "${{ steps.artifact-runtime.outputs.runtime-token }}",
    )
    assert_that(review["env"]["ACTIONS_RESULTS_URL"]).is_equal_to(
        "${{ steps.artifact-runtime.outputs.results-url }}",
    )


def test_lint_report_wait_rejects_a_zero_poll_interval(tmp_path: Path) -> None:
    """A poll interval of zero would never advance the wait, so it is replaced.

    With the bound also at zero the loop exits after one locate, so the test
    observes the warning and the fallback without sleeping.
    """
    output, argv, listings = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=None,
        wait_seconds=0,
        poll_seconds="0",
    )

    assert_that(output).contains(
        "::warning::LINT_REPORT_POLL_SECONDS=0 is not a positive integer; using 30",
    )
    assert_that(listings).is_equal_to(1)
    assert_that(argv).does_not_contain("--lint-report")


def test_lint_report_last_poll_sleeps_only_the_remaining_wait(
    tmp_path: Path,
) -> None:
    """A poll interval longer than the remaining wait is capped to it.

    Bound 2 s at a 5 s interval: the script sleeps 2 s, not 5 s, then
    makes its final locate and gives up.
    """
    output, _argv, listings = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=None,
        wait_seconds=2,
        poll_seconds="5",
    )

    # A slow first locate may already exhaust the 2 s bound; either way no
    # sleep is ever longer than the remaining wait.
    assert_that(output).does_not_contain("retrying in 5s")
    assert_that(output).does_not_contain("retrying in 4s")
    assert_that(output).does_not_contain("retrying in 3s")
    assert_that(listings).is_between(1, 3)
    assert_that(output).matches(r"after [2-9]s")


def test_lint_report_download_failure_falls_back_with_the_reason(
    tmp_path: Path,
) -> None:
    """A located run whose download fails still reviews, without the flag.

    The locator finds the run on its first poll, ``gh run download`` exits
    non-zero, and the script passes ``--lint-report-missing`` naming the
    failed run instead of a report path.
    """
    output, argv, listings = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=1,
        wait_seconds=30,
        download_fails=True,
    )

    assert_that(listings).is_equal_to(1)
    assert_that(output).contains("download of run 777 failed")
    assert_that(argv).does_not_contain("--lint-report")
    assert_that(argv).contains("--lint-report-missing")
    missing = argv[argv.index("--lint-report-missing") + 1]
    assert_that(missing).is_equal_to("download of docker-ci run 777 failed")


def test_lint_report_wait_reads_leading_zero_values_as_decimal(
    tmp_path: Path,
) -> None:
    """``0900``-style overrides are decimal seconds, never octal.

    Bound ``02`` at interval ``01`` behaves exactly like ``2`` at ``1``: the
    script neither aborts on an invalid-octal expansion nor shortens the
    wait, and the log reports the decimal bound.
    """
    output, argv, listings = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=None,
        wait_seconds="02",  # type: ignore[arg-type]
        poll_seconds="01",
    )

    assert_that(output).does_not_contain("::warning::")
    assert_that(output).contains("/2s)")
    assert_that(listings).is_between(1, 3)
    assert_that(argv[:3]).is_equal_to(["run", "lintro", "review"])
    assert_that(argv).contains("--lint-report-missing")


# --- on-request review mode (#2795) -------------------------------------------


@pytest.mark.parametrize(
    ("mode", "paths", "expected", "absent"),
    [
        ("full", "[]", ["--full"], ["--path"]),
        ("delta", "[]", [], ["--full", "--path"]),
        ("", "", [], ["--full", "--path"]),
        (
            "paths",
            '["lintro/ai/review","docs/github-integration.md"]',
            ["--path", "lintro/ai/review", "--path", "docs/github-integration.md"],
            ["--full"],
        ),
    ],
    ids=["full", "delta", "pull-request-event", "paths"],
)
def test_the_request_mode_reaches_the_review_argv(
    tmp_path: Path,
    mode: str,
    paths: str,
    expected: list[str],
    absent: list[str],
) -> None:
    """Each validated mode maps to exactly its ``lintro review`` flags.

    An empty mode is a pull-request event and must leave the argv unchanged.

    Args:
        tmp_path: Per-test scratch directory.
        mode: ``REVIEW_REQUEST_MODE``.
        paths: ``REVIEW_REQUEST_PATHS``.
        expected: Argv items that must appear, in order.
        absent: Flags that must not appear.
    """
    output, argv, _ = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=1,
        wait_seconds=5,
        extra_env={
            "REVIEW_REQUEST_MODE": mode,
            "REVIEW_REQUEST_PATHS": paths,
            "REVIEW_REQUESTER": "octocat",
        },
    )

    assert_that(argv).is_not_empty()
    if expected:
        start = argv.index(expected[0])
        assert_that(argv[start : start + len(expected)]).is_equal_to(expected)
    for flag in absent:
        assert_that(argv).does_not_contain(flag)
    if mode:
        assert_that(output).contains(f"on request by octocat: {mode}")


@pytest.mark.parametrize(
    ("mode", "paths", "message"),
    [
        ("paths", '["../etc"]', "refusing on-request path prefix"),
        ("paths", '["/abs"]', "refusing on-request path prefix"),
        ("paths", '["src/*.py"]', "refusing on-request path prefix"),
        ("paths", '["--full"]', "refusing on-request path prefix"),
        ("paths", '["-"]', "refusing on-request path prefix"),
        ("paths", "[]", "without any path prefix"),
        ("everything", "[]", "unknown REVIEW_REQUEST_MODE"),
        ("paths", "not-json", "is not a JSON list of strings"),
        ("paths", '{"a": 1}', "is not a JSON list of strings"),
        ("paths", "[1, 2]", "is not a JSON list of strings"),
    ],
    ids=[
        "dotdot",
        "absolute",
        "glob",
        "leading-dash",
        "bare-dash",
        "no-paths",
        "unknown-mode",
        "not-json",
        "not-a-list",
        "not-strings",
    ],
)
def test_a_bad_request_input_fails_before_the_review_runs(
    tmp_path: Path,
    mode: str,
    paths: str,
    message: str,
) -> None:
    """The credential-holding step re-validates and never widens the review.

    Args:
        tmp_path: Per-test scratch directory.
        mode: ``REVIEW_REQUEST_MODE``.
        paths: ``REVIEW_REQUEST_PATHS``.
        message: Text the error must contain.
    """
    output, argv, _ = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=1,
        wait_seconds=5,
        extra_env={"REVIEW_REQUEST_MODE": mode, "REVIEW_REQUEST_PATHS": paths},
    )

    assert_that(output).contains(message)
    assert_that(argv).is_empty()
    exit_code = int((tmp_path / "exit-code").read_text(encoding="utf-8"))
    assert_that(exit_code).is_not_equal_to(0)


@pytest.mark.parametrize(
    "pull",
    [
        '{"state":"closed","draft":false,"head":{"repo":{"full_name":"lgtm-hq/py-lintro"}}}',
        '{"state":"open","draft":true,"head":{"repo":{"full_name":"lgtm-hq/py-lintro"}}}',
        '{"state":"open","draft":false,"head":{"repo":{"full_name":"someone/fork"}}}',
    ],
    ids=["closed", "draft", "fork"],
)
def test_an_on_request_review_of_an_ineligible_pr_is_skipped(
    tmp_path: Path,
    pull: str,
) -> None:
    """A PR confirmed closed, drafted or not from this repo gets no review.

    The request job checked the PR, but the review job may wait in the
    queue for its review slot; the same three conditions are checked again at
    its start.
    A confirmed-ineligible PR is a log line and exit 0: there is nothing to
    review.

    Args:
        tmp_path: Per-test scratch directory.
        pull: The pulls API's answer at run time.
    """
    output, argv, _ = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=1,
        wait_seconds=5,
        extra_env={
            "REVIEW_REQUEST_MODE": "delta",
            "REVIEW_REQUESTER": "octocat",
            "LINT_STUB_PR_JSON": pull,
        },
    )

    assert_that(output).contains("on-request review skipped")
    assert_that(argv).is_empty()
    exit_code = int((tmp_path / "exit-code").read_text(encoding="utf-8"))
    assert_that(exit_code).is_equal_to(0)


def test_a_skipped_on_request_review_leaves_no_state_to_upload(
    tmp_path: Path,
) -> None:
    """A confirmed-ineligible PR's skip clears the downloaded prior state.

    The workflow downloads the prior round's state into the state directory
    before the script runs, and the ``always()`` upload publishes whatever is
    left there. A skipped run must not republish the prior round's state as
    its own (carry (a) from #2806).

    Args:
        tmp_path: Per-test scratch directory.
    """
    state_dir = tmp_path / "state"
    output, argv, _ = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=1,
        wait_seconds=5,
        extra_env={
            "REVIEW_REQUEST_MODE": "delta",
            "REVIEW_REQUESTER": "octocat",
            "LINT_STUB_PR_JSON": (
                '{"state":"closed","draft":false,'
                '"head":{"repo":{"full_name":"lgtm-hq/py-lintro"}}}'
            ),
        },
        seed_state=True,
    )

    assert_that(output).contains("on-request review skipped")
    assert_that(argv).is_empty()
    assert_that(state_dir.exists()).is_false()
    exit_code = int((tmp_path / "exit-code").read_text(encoding="utf-8"))
    assert_that(exit_code).is_equal_to(0)


def test_gh_stderr_reaches_the_log_but_not_the_reason(tmp_path: Path) -> None:
    """A failed PR read logs gh's own error; the reason stays a fixed sentence.

    Carry (f) from #2806: the operator sees why ``gh`` failed, and API text
    never lands inside the annotation's reason.

    Args:
        tmp_path: Per-test scratch directory.
    """
    output, argv, _ = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=1,
        wait_seconds=5,
        extra_env={
            "REVIEW_REQUEST_MODE": "delta",
            "REVIEW_REQUESTER": "octocat",
            "LINT_STUB_PR_FAILS": "1",
        },
    )

    assert_that(output).contains("gh said:")
    assert_that(output).contains("stub: HTTP 502")
    reason_lines = [line for line in output.splitlines() if "could not be read" in line]
    assert_that(reason_lines).is_not_empty()
    for line in reason_lines:
        assert_that(line).does_not_contain("HTTP 502")
    assert_that(argv).is_empty()
    exit_code = int((tmp_path / "exit-code").read_text(encoding="utf-8"))
    assert_that(exit_code).is_equal_to(1)


#: A pulls reply with a head but no ``state``: unreadable, not ineligible.
_NO_STATE_REPLY = '{"head":{"repo":{"full_name":"lgtm-hq/py-lintro"}}}'


@pytest.mark.parametrize(
    ("stub_env", "reason"),
    [
        ({"LINT_STUB_PR_FAILS": "1"}, "could not be read"),
        ({"LINT_STUB_PR_EMPTY": "1"}, "unreadable reply"),
        ({"LINT_STUB_PR_JSON": "not json"}, "unreadable reply"),
        ({"LINT_STUB_PR_JSON": "[]"}, "unreadable reply"),
        ({"LINT_STUB_PR_JSON": "{}"}, "unreadable reply"),
        ({"LINT_STUB_PR_JSON": '{"state":"open"}'}, "unreadable reply"),
        ({"LINT_STUB_PR_JSON": _NO_STATE_REPLY}, "unreadable reply"),
    ],
    ids=[
        "gh-fails",
        "empty-payload",
        "not-json",
        "not-an-object",
        "empty-object",
        "no-head",
        "no-state",
    ],
)
def test_an_unreadable_pr_fails_the_on_request_review_visibly(
    tmp_path: Path,
    stub_env: dict[str, str],
    reason: str,
) -> None:
    """A PR that cannot be read is a red job with a reason, not a quiet skip.

    A transient API error after the queue wait must not drop a writer's valid
    request behind a green check (AI Review P2 / Greptile on #2806).

    Args:
        tmp_path: Per-test scratch directory.
        stub_env: How the stubbed pulls call fails.
        reason: Text the visible reason must contain.
    """
    output, argv, _ = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=1,
        wait_seconds=5,
        extra_env={
            "REVIEW_REQUEST_MODE": "delta",
            "REVIEW_REQUESTER": "octocat",
            **stub_env,
        },
    )

    assert_that(output).contains(reason)
    assert_that(output).contains("re-request with @lintro review")
    assert_that(output).does_not_contain("on-request review skipped")
    assert_that(argv).is_empty()
    exit_code = int((tmp_path / "exit-code").read_text(encoding="utf-8"))
    assert_that(exit_code).is_equal_to(1)


def test_a_pull_request_event_review_does_not_recheck(tmp_path: Path) -> None:
    """The re-check is for on-request reviews only; push reviews are unchanged.

    Args:
        tmp_path: Per-test scratch directory.
    """
    output, argv, _ = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=1,
        wait_seconds=5,
        extra_env={
            "LINT_STUB_PR_JSON": '{"state":"closed","draft":true,"head":{}}',
        },
    )

    assert_that(output).does_not_contain("on-request review skipped")
    assert_that(argv).is_not_empty()


def test_dogfood_review_runs_through_the_review_action() -> None:
    """The dogfood calls ``./actions/review`` from the trusted checkout (#3883).

    The expected head is read from the API just before, the lane is the lane
    job's, an unproduced review is red, and the action's deadline covers the
    lint-report wait, one locate and the CLI timeout inside the job's budget.
    """
    steps = _ai_review_steps()
    (action,) = [step for step in steps if step.get("uses") == "./actions/review"]
    head = next(step for step in steps if step.get("id") == "head")
    inputs = action["with"]

    assert_that(inputs["runtime"]).is_equal_to("source")
    assert_that(inputs["lane"]).is_equal_to("${{ needs.lane.outputs.lane }}")
    assert_that(inputs["expected-head-sha"]).is_equal_to(
        "${{ steps.head.outputs.sha }}",
    )
    assert_that(head["run"]).contains("--jq .head.sha")
    assert_that(inputs["blocking"]).is_equal_to("true")
    assert_that(inputs).does_not_contain_key("comment")
    floor = transport.DEFAULT_CLI_TIMEOUT / 60 + 5 + 1
    floor += _shell_default("LINT_REPORT_WAIT_SECONDS") / 60
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["ai-review"]
    deadline = int(inputs["timeout-minutes"])
    assert_that(deadline).is_greater_than_or_equal_to(math.ceil(floor))
    # Room for setup before the deadline and the notice after it.
    assert_that(job["timeout-minutes"] - deadline).is_greater_than_or_equal_to(9)


@pytest.mark.parametrize("from_action", [True, False], ids=["action", "bare"])
def test_the_wrapper_records_a_result_only_for_the_review_action(
    tmp_path: Path,
    from_action: bool,
) -> None:
    """The result file and head binding reach lintro only when the action asks.

    Args:
        tmp_path: Per-test scratch directory.
        from_action: Whether the action's two variables are set.
    """
    result = str(tmp_path / "result.json")
    extra = {
        "LINTRO_REVIEW_RESULT_FILE": result,
        "LINTRO_REVIEW_HEAD_SHA": _LINT_HEAD_SHA,
    }
    _, argv, _ = _run_review_with_lint_stubs(
        tmp_path,
        report_appears_on_poll=1,
        wait_seconds=5,
        extra_env=extra if from_action else None,
    )

    assert_that(argv).contains("review")
    if from_action:
        start = argv.index("--result-file")
        assert_that(argv[start : start + 4]).is_equal_to(
            ["--result-file", result, "--expect-head-sha", _LINT_HEAD_SHA],
        )
    else:
        assert_that(argv).does_not_contain("--result-file")
        assert_that(argv).does_not_contain("--expect-head-sha")
