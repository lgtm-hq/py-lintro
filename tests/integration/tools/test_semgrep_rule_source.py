"""Real Semgrep loads the rules lintro's precedence picks (#3614).

Every case runs without registry rules, so none needs the network.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from assertpy import assert_that
from click.testing import CliRunner

from lintro.cli import cli
from lintro.tools.core.argv_batching import argv_cost
from lintro.tools.semgrep.definition import SemgrepPlugin
from tests.integration._tools import require_tool

pytestmark = require_tool("semgrep")


def _rule(rule_id: str, call: str) -> str:
    """Build a one-rule Semgrep config matching a bare call.

    Args:
        rule_id: The rule's id.
        call: Function whose call the rule matches.

    Returns:
        The config's YAML text.
    """
    return (
        f"rules:\n  - id: {rule_id}\n    languages: [python]\n"
        f"    severity: WARNING\n    message: {rule_id} hit\n"
        f"    pattern: {call}()\n"
    )


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build a project with a local config, an env config and a lintro config.

    Each config matches a different call, so the findings name the rules
    Semgrep loaded.

    Args:
        tmp_path: Project root.
        monkeypatch: Runs from the project and keeps Semgrep's state in it.

    Returns:
        The project root, which is also the working directory.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SEMGREP_RULES", raising=False)
    monkeypatch.setenv("SEMGREP_SETTINGS_FILE", str(tmp_path / "settings.yml"))
    monkeypatch.setenv("SEMGREP_LOG_FILE", str(tmp_path / "semgrep.log"))
    monkeypatch.setenv("SEMGREP_SEND_METRICS", "off")
    monkeypatch.setenv("SEMGREP_ENABLE_VERSION_CHECK", "0")
    (tmp_path / ".semgrep.yml").write_text(_rule("local-rule", "local_call"))
    (tmp_path / "env_rules.yml").write_text(_rule("env-rule", "env_call"))
    (tmp_path / "lintro_rules.yml").write_text(_rule("lintro-rule", "lintro_call"))
    (tmp_path / "sample.py").write_text("local_call()\nenv_call()\nlintro_call()\n")
    return tmp_path


def _check(root: Path, *tool_options: str) -> dict[str, Any]:
    """Run ``lintro check`` and return Semgrep's JSON result.

    Args:
        root: Project root and working directory.
        *tool_options: Extra ``--tool-options`` entries for Semgrep.

    Returns:
        Semgrep's entry in the JSON report.
    """
    output = root / "findings.json"
    options = ",".join(["semgrep:jobs=1", *tool_options])
    result = CliRunner().invoke(
        cli,
        [
            "check",
            "sample.py",
            "--tools",
            "semgrep",
            "--tool-options",
            options,
            "--output-format",
            "json",
            "--output",
            str(output),
        ],
    )
    assert_that(result.exit_code).described_as(result.output).is_in(0, 1)
    report = json.loads(output.read_text(encoding="utf-8"))
    assert_that(report["results"]).is_length(1)
    semgrep: dict[str, Any] = report["results"][0]
    return semgrep


@pytest.mark.parametrize(
    ("env", "tool_options", "rule_id", "summary"),
    [
        (None, (), "local-rule", "rules: .semgrep.yml"),
        ("env_rules.yml", (), "env-rule", "rules: SEMGREP_RULES"),
        (
            "env_rules.yml",
            ("semgrep:config=lintro_rules.yml",),
            "lintro-rule",
            "rules: lintro config",
        ),
    ],
    ids=["local-config", "env-beats-local", "lintro-config-beats-env"],
)
def test_semgrep_runs_the_highest_precedence_rules(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: str | None,
    tool_options: tuple[str, ...],
    rule_id: str,
    summary: str,
) -> None:
    """Only the winning source's rules run, and the JSON report names it.

    Args:
        project: Project with three competing rule sources.
        monkeypatch: Sets ``SEMGREP_RULES`` for the case.
        env: ``SEMGREP_RULES`` value, or None to leave it unset.
        tool_options: Extra ``--tool-options`` entries.
        rule_id: The only rule id expected in the findings.
        summary: The rule-source note's summary.
    """
    if env is not None:
        monkeypatch.setenv("SEMGREP_RULES", env)

    semgrep = _check(project, *tool_options)

    assert_that(semgrep["timed_out"]).is_false()
    assert_that(semgrep).does_not_contain_key("execution_failed")
    assert_that([issue["code"] for issue in semgrep["issues"]]).is_equal_to([rule_id])
    notes = semgrep["metadata"]["notes"]
    assert_that([note["summary"] for note in notes]).contains(summary)


def test_invalid_local_config_fails_instead_of_passing(project: Path) -> None:
    """A local config Semgrep rejects fails the run with Semgrep's reason.

    Args:
        project: Project whose local config is replaced by an invalid one.
    """
    (project / ".semgrep.yml").write_text("not_rules: 1\n")

    semgrep = _check(project)

    assert_that(semgrep["success"]).is_false()
    assert_that(semgrep["execution_failed"]).is_true()
    assert_that(semgrep["issues_count"]).is_zero()
    assert_that(json.dumps(semgrep)).contains("missing `rules`")


def test_missing_explicit_config_fails_instead_of_passing(project: Path) -> None:
    """A configured rule file that does not exist fails the run.

    Args:
        project: Project with valid local rules the explicit config overrides.
    """
    semgrep = _check(project, "semgrep:config=absent.yml")

    assert_that(semgrep["success"]).is_false()
    assert_that(semgrep["execution_failed"]).is_true()
    assert_that(semgrep["issues_count"]).is_zero()


def test_every_batch_runs_the_local_rules(project: Path) -> None:
    """A scan split across batches applies the local rules to every file.

    Args:
        project: Project whose local config matches ``local_call()``.
    """
    names = [f"f{index}.py" for index in range(4)]
    for name in names:
        (project / name).write_text("local_call()\n")
    plugin = SemgrepPlugin()
    plugin.set_options(jobs=1)
    prefix = plugin._build_check_command(files=[], cwd=str(project))
    budget = argv_cost(prefix) + 2 * argv_cost(["./f0.py"])

    with patch(
        "lintro.tools.core.argv_batching.argv_byte_budget",
        return_value=budget,
    ):
        result = plugin.check([str(project / name) for name in names], {})

    assert_that(result.execution_failed).is_false()
    assert_that(sorted(Path(issue.file).name for issue in result.issues)).is_equal_to(
        names,
    )
    assert_that(
        {getattr(issue, "check_id", "") for issue in result.issues},
    ).is_equal_to({"local-rule"})
