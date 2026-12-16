"""The agent CLI never receives lintro's GitHub tokens (#3663)."""

from __future__ import annotations

import json
import secrets
import sys
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.providers.cli_transport import (
    GITHUB_TOKEN_VARIABLES,
    CliTransport,
    provider_env,
)


class _EnvTransport(CliTransport):
    """Concrete transport whose stdout is returned as-is."""

    def parse_stdout(self, stdout: str, *, model: str) -> str:
        """Return stdout unchanged.

        Args:
            stdout: Raw stdout from the CLI.
            model: Ignored.

        Returns:
            The unmodified stdout.
        """
        del model
        return stdout


def _token() -> str:
    return f"gh-{secrets.token_hex(12)}"


def test_provider_env_drops_every_github_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tokens from the parent and from extra_env are both removed."""
    for name in GITHUB_TOKEN_VARIABLES:
        monkeypatch.setenv(name, _token())
    env = provider_env({"GH_TOKEN": _token(), "AGENT_SETTING": "kept"})
    for name in GITHUB_TOKEN_VARIABLES:
        assert_that(env).does_not_contain_key(name)
    assert_that(env).contains_entry({"AGENT_SETTING": "kept"})


async def test_spawned_agent_sees_no_github_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real child process started by the transport finds neither token."""
    posting, reading = _token(), _token()
    monkeypatch.setenv("GITHUB_TOKEN", posting)
    monkeypatch.setenv("GH_TOKEN", reading)
    script = tmp_path / "agent.py"
    script.write_text(
        "import json, os\n"
        "print(json.dumps({k: v for k, v in os.environ.items()"
        " if 'TOKEN' in k}))\n",
    )
    transport = _EnvTransport(
        binary_path=sys.executable,
        binary_name="python",
        install_hint="n/a",
    )
    result = await transport.run([sys.executable, str(script)], timeout=30.0)
    seen = json.loads(result.stdout)
    assert_that(json.dumps(seen)).does_not_contain(posting)
    assert_that(json.dumps(seen)).does_not_contain(reading)
    assert_that(seen).does_not_contain_key("GITHUB_TOKEN")
