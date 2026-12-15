"""URLs in tool arguments are shown without their access-granting parts."""

from __future__ import annotations

import sys

import pytest
from assertpy import assert_that
from loguru import logger

from lintro.plugins.subprocess_executor import (
    run_subprocess,
    run_subprocess_streaming,
)
from lintro.plugins.subprocess_failure import format_subprocess_failure
from lintro.utils.url_redaction import (
    REDACTED,
    display_url,
    redact_argv,
    scrub_urls,
)

# Synthetic secrets, assembled at runtime so no literal looks like one.
USER = "dummy" + "user"
PASSWORD = "-".join(["not", "a", "real", "pass"])
SIGNATURE = "sig" + "=" + "abc" + "123"
FRAGMENT = "anchor" + "-two"
URL = (
    f"https://{USER}:{PASSWORD}@rules.example.test:8443"
    f"/private/rules.yml?{SIGNATURE}#{FRAGMENT}"
)
SECRETS = (USER, PASSWORD, SIGNATURE, FRAGMENT, "/private/rules.yml")


def _assert_no_secret(text: str) -> None:
    """Fail when any synthetic secret part appears in ``text``.

    Args:
        text: Rendered output under inspection.
    """
    for secret in SECRETS:
        assert_that(text).does_not_contain(secret)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (URL, "https://rules.example.test:8443/…"),
        ("https://rules.example.test", "https://rules.example.test"),
        ("https://rules.example.test/", "https://rules.example.test"),
        ("p/python", "p/python"),
        ("rules/local.yml", "rules/local.yml"),
        ("https://[bad", "<url>"),
        ("file:///etc/rules.yml", "<url>"),
    ],
    ids=[
        "secret-parts",
        "bare-host",
        "trailing-slash",
        "ruleset",
        "path",
        "bad",
        "no-host",
    ],
)
def test_display_url_keeps_only_scheme_and_host(value: str, expected: str) -> None:
    """A URL is reduced to scheme, host and port; other text is unchanged.

    Args:
        value: Argument or configuration entry.
        expected: Its display form.
    """
    assert_that(display_url(value)).is_equal_to(expected)


def test_redact_argv_shortens_url_arguments_and_flag_values() -> None:
    """Bare URL arguments and ``--flag=URL`` values are both shortened."""
    cmd = ["semgrep", "--config", URL, f"--config={URL}", "--x=y", "a.py"]

    shown = redact_argv(cmd)

    assert_that(shown).is_equal_to(
        [
            "semgrep",
            "--config",
            "https://rules.example.test:8443/…",
            "--config=https://rules.example.test:8443/…",
            "--x=y",
            "a.py",
        ],
    )
    assert_that(cmd[2]).is_equal_to(URL)


def test_scrub_urls_removes_whole_urls_and_echoed_parts() -> None:
    """An HTTP error that echoes only the path and query is scrubbed too."""
    text = (
        f"failed to fetch {URL}\n"
        f"Max retries exceeded with url: /private/rules.yml?{SIGNATURE}\n"
        f"auth {USER}:{PASSWORD} rejected"
    )

    scrubbed = scrub_urls(text, [URL, "p/python"])

    _assert_no_secret(scrubbed)
    assert_that(scrubbed).contains("https://rules.example.test:8443/…", REDACTED)


def test_subprocess_log_and_failure_message_redact_urls() -> None:
    """The shared subprocess runner logs and reports commands without secrets."""
    messages: list[str] = []
    sink = logger.add(messages.append, level="DEBUG", format="{message}")
    try:
        result = run_subprocess(
            [sys.executable, "-c", "import sys; sys.exit(3)", URL],
            timeout=60,
        )
    finally:
        logger.remove(sink)
    failure = format_subprocess_failure(
        tool_name="tool",
        cmd=["tool", "--config", URL],
        returncode=3,
    )

    assert_that(result.returncode).is_equal_to(3)
    assert_that("".join(messages)).contains("Running subprocess")
    _assert_no_secret("".join(messages))
    _assert_no_secret(failure)
    assert_that(failure).contains("https://rules.example.test:8443/…")


# The URL straddles the runners' 500-character preview, so a scrub after the
# cut would leave a prefix of it behind.
_ECHO_URL = (
    "import os, sys\n"
    "line = 'x' * 470 + os.environ['DUMMY_RULE_URL']\n"
    "print(line)\n"
    "print(line, file=sys.stderr)\n"
    "sys.exit(2)\n"
)


@pytest.mark.parametrize("on_argv", [True, False], ids=["argv", "environment"])
@pytest.mark.parametrize("runner", ["standard", "streaming"])
def test_runner_failure_log_never_shows_url_parts(
    monkeypatch: pytest.MonkeyPatch,
    runner: str,
    on_argv: bool,
) -> None:
    """A failed command's logged output preview is scrubbed, then cut.

    Args:
        monkeypatch: Gives the child the URL in its environment.
        runner: Which shared runner runs the command.
        on_argv: Pass the URL as an argument, or only name it to the runner
            as one the tool reads from its environment.
    """
    monkeypatch.setenv("DUMMY_RULE_URL", URL)
    cmd = [sys.executable, "-c", _ECHO_URL, *([URL] if on_argv else [])]
    redact = () if on_argv else (URL,)
    messages: list[str] = []
    sink = logger.add(messages.append, level="DEBUG", format="{message}")
    try:
        if runner == "standard":
            result = run_subprocess(cmd, timeout=60, redact_urls=redact)
        else:
            result = run_subprocess_streaming(cmd, timeout=60, redact_urls=redact)
    finally:
        logger.remove(sink)
    logged = "".join(messages)

    assert_that(result.returncode).is_equal_to(2)
    assert_that(logged).contains("exited with code 2", "https://rules.example.test")
    for stem in ("dummy", "not-a", "/private", "sig=", "anchor"):
        assert_that(logged).does_not_contain(stem)
