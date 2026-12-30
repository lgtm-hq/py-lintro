"""Shared fixtures and doubles for AI tests."""

from __future__ import annotations

import asyncio
import os
import subprocess  # nosec B404 - only CompletedProcess objects are constructed here
import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from lintro.ai.config import AIConfig
from lintro.ai.config_overrides import (
    ENV_ENABLED,
    ENV_MAX_COST_USD,
    ENV_MODEL,
    ENV_PROVIDER,
    ENV_PROVIDER_BLOCK_PREFIX,
    ENV_REVIEW,
    ENV_REVIEW_PR_BUDGET_USD,
    ENV_TRANSPORT,
)
from lintro.ai.enums import AITransport
from lintro.ai.models import AIFixSuggestion
from lintro.ai.providers.base import AIResponse, BaseAIProvider
from lintro.ai.providers.claude_auth import BARE_MODE_ENV
from lintro.ai.providers.cli_transport import CliTransport
from lintro.ai.registry import AIProvider
from lintro.models.core.tool_result import ToolResult
from lintro.parsers.base_issue import BaseIssue
from lintro.utils.console.logger import ThreadSafeConsoleLogger

#: The flat ``LINTRO_AI_*`` overrides this suite clears. The tree-wide
#: ``tests/conftest.py`` list must match it; a test pins the two together.
FLAT_AI_OVERRIDE_ENV: tuple[str, ...] = (
    ENV_ENABLED,
    ENV_MAX_COST_USD,
    ENV_REVIEW_PR_BUDGET_USD,
    ENV_MODEL,
    ENV_PROVIDER,
    ENV_REVIEW,
    ENV_TRANSPORT,
)


class RecordingConsoleLogger(ThreadSafeConsoleLogger):
    """Console logger that records its output instead of printing it.

    Subclasses the real :class:`ThreadSafeConsoleLogger` so it satisfies the
    type production code annotates, then overrides the sinks that reach a
    terminal. Every other logger method keeps its real implementation. Tests
    use this instead of a mock so they assert on visible output rather than on
    how a collaborator was called (#2315).

    The transcripts are split, so ``lines`` is **not** everything a user would
    have seen: :meth:`warning` records to ``warnings`` only and never routes
    through ``console_output``, unlike production, which formats a
    ``WARNING:`` line and prints it. Assert on ``warnings`` for warning text
    and on ``lines``/``text`` for the rest.

    Attributes:
        lines: Every message passed to :meth:`console_output` or :meth:`error`,
            in order. Excludes warnings.
        warnings: Every message passed to :meth:`warning`, in order.
    """

    lines: list[str]
    warnings: list[str]

    def __init__(self) -> None:
        """Start with empty console and warning transcripts."""
        super().__init__()
        self.lines = []
        self.warnings = []

    def console_output(self, text: str, color: str | None = None) -> None:
        """Record one console line instead of printing it.

        Args:
            text: Text the production code wants on the console.
            color: Colour the production code asked for, ignored here.
        """
        self.lines.append(text)

    def error(self, message: str, *_args: Any, **_kwargs: Any) -> None:
        """Record one error instead of printing it.

        The real implementation writes to the terminal directly rather than
        routing through :meth:`console_output`, so it needs its own override
        or the text would escape the transcript (#2315).

        Args:
            message: Error text the production code emitted.
            *_args: Ignored positional extras.
            **_kwargs: Ignored keyword extras.
        """
        self.lines.append(f"ERROR: {message}")

    def warning(self, message: str, **_kwargs: Any) -> None:
        """Record one warning instead of printing and logging it.

        Args:
            message: Warning text the production code emitted.
            **_kwargs: Ignored loguru formatting extras.
        """
        self.warnings.append(message)

    @property
    def text(self) -> str:
        """Return every recorded console line joined by newlines.

        Returns:
            str: The console transcript this logger captured, excluding
            warnings (those live in ``warnings``).
        """
        return "\n".join(self.lines)


def completed_process(
    *,
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
    args: list[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Build a ``CompletedProcess`` stand-in for CLI transport tests.

    Args:
        returncode: Process exit code.
        stdout: Process stdout.
        stderr: Process stderr.
        args: Argv the process was invoked with.

    Returns:
        A populated CompletedProcess.
    """
    return subprocess.CompletedProcess(
        args=args or [],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


class _FakeProcess:
    """Stand-in for ``asyncio.subprocess.Process``.

    Replays a canned :class:`subprocess.CompletedProcess`, or hangs
    forever when the test is exercising the timeout path.
    """

    def __init__(
        self,
        result: subprocess.CompletedProcess[str] | None,
        *,
        hang: bool = False,
    ) -> None:
        """Store the canned outcome.

        Args:
            result: Result to replay; ``None`` behaves like a clean exit.
            hang: When True, ``communicate`` never returns so the caller's
                timeout fires.
        """
        self._result = result
        self._hang = hang
        self.returncode: int | None = None
        self.killed = False

    async def communicate(
        self,
        payload: bytes | None = None,
    ) -> tuple[bytes, bytes]:
        """Return the canned stdout/stderr pair.

        Args:
            payload: Ignored stdin payload.

        Returns:
            Encoded ``(stdout, stderr)``.
        """
        del payload
        if self._hang:
            await asyncio.Event().wait()
        stdout = (self._result.stdout or "") if self._result else ""
        stderr = (self._result.stderr or "") if self._result else ""
        self.returncode = self._result.returncode if self._result else 0
        return stdout.encode(), stderr.encode()

    def kill(self) -> None:
        """Record that the transport killed the timed-out process."""
        self.killed = True

    async def wait(self) -> int:
        """Reap the killed process.

        Returns:
            The exit code attributed to the kill.
        """
        self.returncode = -9
        return -9


#: Sentinel result telling the fake process to never return output, so the
#: transport's own timeout fires.
HANG = object()


#: Help text advertising the Claude contract's required flags, for tests that
#: replay one canned completion for every spawn: ``--tools`` is required and a
#: binary whose help omits it is refused before any session (#2685).
CLAUDE_HELP = (
    "  --print\n  --output-format <format>\n  --permission-mode <mode>\n"
    "  --model <model>\n  --append-system-prompt <prompt>\n"
    "  --json-schema <schema>\n  --tools <list>\n"
)


@contextmanager
def patch_cli_exec(
    *,
    help_text: str | None = None,
    **mock_kwargs: Any,
) -> Iterator[MagicMock]:
    """Patch ``asyncio.create_subprocess_exec`` for CLI transport tests.

    The yielded ``MagicMock`` behaves exactly like a patched
    ``subprocess.run``: configure it with ``return_value`` or
    ``side_effect``, and read recorded argv back as
    ``mock.call_args.args[0]``. Only the spawn mechanism differs -- the
    transport is async, so a fake process replays the configured
    ``CompletedProcess``.

    Args:
        help_text: When given, a ``--help`` probe is answered with this text
            (exit 0) instead of the configured result, so a test that replays
            one canned completion can still advertise the contract's required
            flags (see :data:`CLAUDE_HELP`). ``None`` leaves probes to the mock.
        **mock_kwargs: Forwarded to the recording ``MagicMock`` (e.g.
            ``return_value=...`` or ``side_effect=...``). Returning
            :data:`HANG` makes that spawn hang so a timeout can be tested.

    Yields:
        MagicMock: The recording mock standing in for each spawn. Its extra
        ``transport_calls`` attribute records the ``CliTransport.run``
        arguments (``cmd``, ``input_text``, ``timeout``, ``cwd``,
        ``extra_env``) that the argv alone cannot show, since stdin and
        timeouts are applied after the spawn. Its ``processes`` attribute
        records every spawned :class:`_FakeProcess` so tests can assert on
        child lifecycle (for example that a cancelled call actually killed
        the child), and its ``spawn_envs`` attribute the ``env`` mapping each
        spawn received (#2549).
    """
    recorder = MagicMock(**mock_kwargs)
    transport_calls: list[SimpleNamespace] = []
    recorder.transport_calls = transport_calls
    processes: list[_FakeProcess] = []
    recorder.processes = processes
    spawn_envs: list[dict[str, str] | None] = []
    recorder.spawn_envs = spawn_envs
    original_run = CliTransport.run

    async def _recording_run(
        transport: CliTransport,
        cmd: list[str],
        *,
        input_text: str | None = None,
        timeout: float,
        cwd: str | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Record the transport-level call, then run the real implementation.

        Args:
            transport: The transport instance under test.
            cmd: Full argv including the binary path.
            input_text: Optional stdin payload.
            timeout: Subprocess timeout in seconds.
            cwd: Optional working directory.
            extra_env: Variables set on the child's environment only.

        Returns:
            Whatever the real ``CliTransport.run`` returns.
        """
        transport_calls.append(
            SimpleNamespace(
                cmd=list(cmd),
                input_text=input_text,
                timeout=timeout,
                cwd=cwd,
                extra_env=dict(extra_env) if extra_env is not None else None,
            ),
        )
        return await original_run(
            transport,
            cmd,
            input_text=input_text,
            timeout=timeout,
            cwd=cwd,
            extra_env=extra_env,
        )

    async def _fake_exec(*argv: str, **spawn_kwargs: Any) -> _FakeProcess:
        """Spawn a fake process, recording the argv.

        Args:
            *argv: The command argv.
            **spawn_kwargs: Ignored spawn keyword arguments.

        Returns:
            A fake process replaying the configured outcome.

        Raises:
            TypeError: When the configured result is not a CompletedProcess.
        """
        env = spawn_kwargs.get("env")
        spawn_envs.append(dict(env) if isinstance(env, dict) else None)
        if help_text is not None and "--help" in argv:
            help_process = _FakeProcess(
                subprocess.CompletedProcess(
                    args=list(argv),
                    returncode=0,
                    stdout=help_text,
                    stderr="",
                ),
            )
            processes.append(help_process)
            return help_process
        result = recorder(list(argv))
        if result is HANG:
            hung_process = _FakeProcess(None, hang=True)
            processes.append(hung_process)
            return hung_process
        if not isinstance(result, subprocess.CompletedProcess):
            raise TypeError(
                "patch_cli_exec needs a CompletedProcess result; "
                f"got {type(result).__name__}",
            )
        process = _FakeProcess(result)
        processes.append(process)
        return process

    with (
        patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
        patch.object(CliTransport, "run", _recording_run),
    ):
        yield recorder


class MockAIProvider(BaseAIProvider):
    """Thread-safe mock AI provider for testing."""

    def __init__(
        self,
        responses: list[AIResponse] | None = None,
        *,
        available: bool = True,
    ) -> None:
        """Initialize the mock AI provider.

        Args:
            responses: List of responses to return from complete() calls.
            available: Whether the provider reports as available.
        """
        super().__init__(
            provider_name="mock",
            has_sdk=True,
            sdk_package="mock",
            default_model="mock-model",
            default_api_key_env="MOCK_API_KEY",
        )
        self.responses: list[AIResponse] = responses or []
        self.calls: list[dict[str, Any]] = []
        self._available = available
        self._call_index = 0
        self._lock = threading.Lock()

    def _create_client(self, *, api_key: str) -> Any:
        """Return a mock client."""
        return None

    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = 1024,
        timeout: float = 60.0,
        repo_root: str | None = None,
        use_one_shot: bool = False,
        model: str | None = None,
        cli_schema: object | None = None,
    ) -> AIResponse:
        """Return the next queued response or a default.

        Args:
            prompt: The user prompt.
            system: Optional system prompt.
            max_tokens: Maximum tokens to generate.
            timeout: Request timeout in seconds.
            repo_root: Optional repository root.
            use_one_shot: When True, avoid durable sessions.
            model: Optional per-call model override.
            cli_schema: Optional native CLI JSON schema request.

        Returns:
            The next queued response, or a generic default.
        """
        with self._lock:
            self.calls.append(
                {
                    "prompt": prompt,
                    "system": system,
                    "max_tokens": max_tokens,
                    "timeout": timeout,
                    "repo_root": repo_root,
                    "use_one_shot": use_one_shot,
                    "model": model,
                },
            )
            if self._call_index < len(self.responses):
                response = self.responses[self._call_index]
                self._call_index += 1
                return response
        return AIResponse(
            content="{}",
            model="mock-model",
            input_tokens=10,
            output_tokens=5,
            cost_estimate=0.001,
            provider="mock",
        )

    def is_available(self) -> bool:
        """Check if the mock AI provider is available."""
        return self._available


@dataclass
class MockIssue(BaseIssue):
    """Mock issue with code and severity for testing."""

    code: str = ""
    severity: str = ""
    fixable: bool = False


def recheck_result(*issues: BaseIssue) -> ToolResult:
    """Build a completed lint check for validation tests.

    Args:
        *issues: Findings observed on the recheck.

    Returns:
        A clean check or a check with the supplied findings.
    """
    return ToolResult(
        name="ruff",
        success=not issues,
        inspected_paths=frozenset({"src/main.py"}),
        issues_count=len(issues),
        issues=issues,
    )


@pytest.fixture(autouse=True)
def _clear_provider_block_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset every env override that would skew an AI-suite assertion.

    All three layers a config parse reads from the environment are cleared,
    because one exported in the developer's shell outranks the project file
    and silently changes what an assertion observes (#2309):

    - every ``LINTRO_AI_PROVIDERS__*`` block override;
    - the flat ``LINTRO_AI_*`` overrides, of which ``LINTRO_AI_PROVIDER`` is
      the one that most skews this suite: it resolves a provider for tests
      that assert on there being none, and displaces the project's provider
      in the ``lintro config`` tests;
    - ``LINTRO_CLI_BARE``, which supersedes the resolved ``cli_bare`` inside
      ``should_send_bare()``, so an exported ``never`` would drop ``--bare``
      from the CLI completion tests.

    A test that wants one of these sets it with ``monkeypatch.setenv`` in its
    own body, which runs after this fixture and is undone before it.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    for name in [n for n in os.environ if n.startswith(ENV_PROVIDER_BLOCK_PREFIX)]:
        monkeypatch.delenv(name, raising=False)
    for name in (*FLAT_AI_OVERRIDE_ENV, BARE_MODE_ENV):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _run_from_scratch_cwd(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """Run every AI test from an empty working directory of its own.

    Two AI writers default to paths under the process working directory:
    :func:`lintro.ai.raw_response.persist_raw_response` captures unparsable
    answers under ``.lintro-cache/ai/raw-responses`` when no workspace root
    is given, and :func:`lintro.ai.audit.write_audit_log` appends
    ``.lintro-cache/ai/audit.jsonl`` under the root the orchestrator resolves
    from the cwd. Run from the repository root, provider, review and
    orchestrator tests therefore left captures and audit records in the
    developer's checkout (#3115). A fresh directory per test keeps those
    writes inside pytest's temp tree without changing either default.

    The directory is separate from ``tmp_path`` so a test that inspects its
    own ``tmp_path`` does not see these writes. A test that calls
    ``monkeypatch.chdir`` itself still wins, and monkeypatch restores the
    original cwd at teardown either way.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path_factory: Per-worker temporary directory factory.
    """
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))


@pytest.fixture
def oversized_json_integer() -> Iterator[str]:
    """Bound decoder regressions by lowering and restoring the digit limit.

    Yields:
        str: A decimal token one digit beyond the interpreter's minimum limit.
    """
    previous = sys.get_int_max_str_digits()
    limit = sys.int_info.str_digits_check_threshold
    try:
        sys.set_int_max_str_digits(limit)
        yield "9" * (limit + 1)
    finally:
        sys.set_int_max_str_digits(previous)


@pytest.fixture
def mock_provider() -> MockAIProvider:
    """Create a mock AI provider."""
    return MockAIProvider()


@pytest.fixture
def ai_config() -> AIConfig:
    """Create a default AI config for testing."""
    return AIConfig(
        enabled=True,
        provider=AIProvider.ANTHROPIC,
        transport=AITransport.API,
    )


@pytest.fixture
def ai_config_disabled() -> AIConfig:
    """Create a disabled AI config for testing."""
    return AIConfig(enabled=False)


@pytest.fixture
def sample_issues() -> list[MockIssue]:
    """Create sample issues for testing."""
    return [
        MockIssue(
            file="src/main.py",
            line=10,
            column=1,
            message="Use of assert detected",
            code="B101",
            severity="low",
        ),
        MockIssue(
            file="src/utils.py",
            line=25,
            column=5,
            message="Use of assert detected",
            code="B101",
            severity="low",
        ),
        MockIssue(
            file="src/main.py",
            line=42,
            column=1,
            message="Line too long",
            code="E501",
            severity="warning",
        ),
    ]


@pytest.fixture
def sample_fix_suggestions() -> list[AIFixSuggestion]:
    """Create sample fix suggestions for testing."""
    return [
        AIFixSuggestion(
            file="src/main.py",
            line=10,
            code="B101",
            tool_name="bandit",
            original_code="assert x > 0",
            suggested_code="if not x > 0:\n    raise ValueError",
            diff="--- a/src/main.py\n+++ b/src/main.py\n"
            "-assert x > 0\n"
            "+if not x > 0:\n"
            "+    raise ValueError",
            explanation="Replace assert with if/raise",
            confidence="high",
            input_tokens=150,
            output_tokens=80,
            cost_estimate=0.002,
        ),
    ]
