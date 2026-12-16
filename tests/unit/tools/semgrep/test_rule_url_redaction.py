"""Private rule URLs reach Semgrep's argv only, never reports or logs (#3614)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that
from loguru import logger

from lintro.enums.action import Action
from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.rules import resolve_rule_pack
from lintro.tools.semgrep.definition import SemgrepPlugin
from lintro.utils.json_output import serialize_tool_result
from lintro.utils.result_formatters import print_tool_result

PACK = "python/none-coercion"
# Synthetic secrets, assembled at runtime so no literal looks like one.
USER = "dummy" + "user"
PASSWORD = "-".join(["not", "a", "real", "pass"])
SIGNATURE = "sig" + "=" + "abc" + "123"
PATH = "/private/rules.yml"
URL = f"https://{USER}:{PASSWORD}@rules.example.test{PATH}?{SIGNATURE}"
SHOWN = "https://rules.example.test/…"


def _configs(cmd: list[str]) -> list[str]:
    """Return the ``--config`` values of a command line, in order.

    Args:
        cmd: Semgrep command line.

    Returns:
        Each value following a ``--config`` flag.
    """
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--config"]


def _failed_fetch(**_kwargs: object) -> SubprocessResult:
    """Answer as Semgrep does when it cannot fetch a rule URL.

    Its error repeats the whole URL and, separately, the path with query.

    Args:
        **_kwargs: Command line, timeout and working directory (unused).

    Returns:
        Exit 2 with an error that echoes the URL.
    """
    text = (
        f"Failed to download configuration from {URL}\n"
        f"Max retries exceeded with url: {PATH}?{SIGNATURE}"
    )
    return SubprocessResult(2, text, "", text)


@pytest.mark.parametrize(
    ("options", "env", "argv_configs"),
    [
        ({"config": URL}, None, [URL]),
        ({}, URL, []),
        ({"rule_packs": [PACK]}, URL, [URL, str(resolve_rule_pack(PACK))]),
    ],
    ids=["explicit-config", "semgrep-rules", "semgrep-rules-with-packs"],
)
def test_rule_url_secrets_stay_out_of_reports_and_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    options: dict[str, Any],
    env: str | None,
    argv_configs: list[str],
) -> None:
    """Semgrep gets the exact URL; notes, output, console and logs do not.

    Args:
        tmp_path: Directory Semgrep runs from.
        monkeypatch: Sets ``SEMGREP_RULES`` for the case.
        options: Plugin options.
        env: ``SEMGREP_RULES`` value, or None to leave it unset.
        argv_configs: The ``--config`` values Semgrep must receive.
    """
    if env is not None:
        monkeypatch.setenv("SEMGREP_RULES", env)
    (tmp_path / "a.py").write_text("value = 1\n")
    plugin = SemgrepPlugin()
    plugin.set_options(**options)
    logs: list[str] = []
    console: list[str] = []
    sink = logger.add(logs.append, level="DEBUG", format="{message}")
    try:
        with (
            patch.object(
                plugin,
                "_run_subprocess_result",
                side_effect=_failed_fetch,
            ) as semgrep,
            patch(
                "lintro.plugins.execution_preparation.verify_tool_version",
                return_value=None,
            ),
        ):
            result = plugin.check([str(tmp_path)], {})
    finally:
        logger.remove(sink)
    print_tool_result(
        console_output_func=lambda text="", **_kw: console.append(str(text)),
        success_func=lambda text="", **_kw: console.append(str(text)),
        tool_name="semgrep",
        output=result.output or "",
        issues_count=result.issues_count,
        success=result.success,
        metadata=result.metadata,
        result=result,
    )
    report = json.dumps(
        serialize_tool_result(result, action=Action.CHECK),
        ensure_ascii=False,
    )

    assert_that(_configs(semgrep.call_args.kwargs["cmd"])).is_equal_to(argv_configs)
    assert_that(result.success).is_false()
    for rendered in ("\n".join(logs), "\n".join(console), report):
        for secret in (USER, PASSWORD, SIGNATURE, PATH):
            assert_that(rendered).does_not_contain(secret)
    assert_that(report).contains(SHOWN, "(remote)")
    assert_that("\n".join(console)).contains(f"Remote rules in use: {SHOWN}.")


def test_url_part_matching_a_report_key_keeps_findings(tmp_path: Path) -> None:
    """A URL password equal to a report key does not corrupt the report.

    Semgrep's report is parsed as written; only displayed text is scrubbed.

    Args:
        tmp_path: Directory Semgrep runs from.
    """
    key = "pa" + "th"
    url = f"https://{USER}:{key}@rules.example.test/rules.yml"
    (tmp_path / "a.py").write_text("value = 1\n")
    report = {
        "results": [
            {
                "check_id": "remote.rule",
                key: "a.py",
                "start": {"line": 1, "col": 1},
                "end": {"line": 1, "col": 6},
                "extra": {"message": "remote finding", "severity": "WARNING"},
            },
        ],
        "errors": [],
        "paths": {"scanned": ["a.py"]},
    }
    text = json.dumps(report)
    plugin = SemgrepPlugin()
    plugin.set_options(config=url)
    logs: list[str] = []
    sink = logger.add(logs.append, level="DEBUG", format="{message}")
    try:
        with (
            patch.object(
                plugin,
                "_run_subprocess_result",
                return_value=SubprocessResult(0, text, "", text),
            ),
            patch(
                "lintro.plugins.execution_preparation.verify_tool_version",
                return_value=None,
            ),
        ):
            result = plugin.check([str(tmp_path)], {})
    finally:
        logger.remove(sink)
    shown = json.dumps(serialize_tool_result(result, action=Action.CHECK))

    assert_that(result.issues_count).is_equal_to(1)
    assert_that(result.parse_failures_count or 0).is_zero()
    assert_that([issue.file for issue in result.issues]).is_equal_to(["a.py"])
    for rendered in ("\n".join(logs), shown):
        assert_that(rendered).does_not_contain(USER).does_not_contain(f":{key}@")
