"""Round 10 of #1159: lintro runs Trivy as the user would, with real Trivy.

Trivy starts in the directory that holds the user's Trivy config and scans
the requested directory by its relative path, so every relative path inside
the config resolves exactly as in a native ``trivy fs`` run from there. Each
parity test compares lintro's findings with that native run.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess  # nosec B404 - runs native trivy for comparison; shell=False
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from assertpy import assert_that

from lintro.enums.action import Action
from lintro.utils.async_tool_executor import AsyncToolExecutor
from tests.integration._tools import require_tool

from .conftest import FAKE_GITHUB_TOKEN

if TYPE_CHECKING:
    from lintro.models.core.tool_result import ToolResult
    from lintro.plugins.base import BaseToolPlugin

pytestmark = [require_tool("trivy"), pytest.mark.usefixtures("offline_trivy")]

#: A custom secret rule no builtin rule matches.
CUSTOM_RULES = """\
rules:
  - id: demo-custom
    category: general
    title: Demo
    severity: HIGH
    regex: DEMO_UNIQUE_KEY_[0-9]+
"""

#: A value only :data:`CUSTOM_RULES` detects.
CUSTOM_SECRET = "token = DEMO_UNIQUE_KEY_987654321\n"  # nosec B105 - test value


def _native(config_dir: Path, target: str) -> set[tuple[str, str]]:
    """Return what native ``trivy fs`` reports, run from ``config_dir``.

    Args:
        config_dir: Directory holding the Trivy config, the working directory.
        target: Scan target relative to it.

    Returns:
        ``(path relative to config_dir, rule id)`` of every finding.
    """
    trivy = shutil.which("trivy")
    assert trivy is not None
    proc = subprocess.run(  # nosec B603 - fixed argv, shell=False
        [trivy, "fs", "--format", "json", "--quiet", "--", target],
        cwd=config_dir,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert_that(proc.returncode).described_as(proc.stderr).is_equal_to(0)
    found: set[tuple[str, str]] = set()
    for result in json.loads(proc.stdout).get("Results") or []:
        path = os.path.normpath(os.path.join(target, result["Target"]))
        for secret in result.get("Secrets") or []:
            found.add((path, secret["RuleID"]))
    return found


def _lintro(
    plugin: BaseToolPlugin,
    target: str,
) -> tuple[ToolResult, set[tuple[str, str]]]:
    """Return what lintro reports for ``target`` from the current directory.

    Args:
        plugin: The Trivy plugin.
        target: Input relative to the current directory.

    Returns:
        The result and ``(file, rule id)`` of every finding.
    """
    result = plugin.check([target], {})
    found = {
        (str(issue.file), str(getattr(issue, "rule_id", ""))) for issue in result.issues
    }
    return result, found


@pytest.fixture
def parent_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stage a git root whose config sits above the scanned ``service``.

    Args:
        tmp_path: Temporary directory.
        monkeypatch: Changes into the root and clears ``TRIVY_IGNOREFILE``.

    Returns:
        The root, the current directory.
    """
    root = tmp_path.resolve() / "repo"
    (root / "service" / "vendor").mkdir(parents=True)
    (root / ".git").mkdir()
    monkeypatch.chdir(root)
    monkeypatch.delenv("TRIVY_IGNOREFILE", raising=False)
    return root


def _secret_config(root: Path, extra: str = "") -> None:
    """Write a secret-only ``trivy.yaml`` in ``root``.

    Args:
        root: Directory for the config.
        extra: More YAML appended to it.
    """
    (root / "trivy.yaml").write_text(f"scan:\n  scanners: [secret]\n{extra}")


def test_default_secret_rules_beside_a_parent_config(
    get_plugin: Callable[[str], BaseToolPlugin],
    parent_config: Path,
) -> None:
    """Astra's Round 9 P1: ``trivy-secret.yaml`` beside the parent config.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        parent_config: The staged root.
    """
    _secret_config(parent_config)
    (parent_config / "trivy-secret.yaml").write_text(CUSTOM_RULES)
    (parent_config / "service" / "vendor" / "settings.ini").write_text(CUSTOM_SECRET)

    result, found = _lintro(get_plugin("trivy"), "service")

    native = _native(parent_config, "service")
    assert_that(native).is_equal_to(
        {("service/vendor/settings.ini", "demo-custom")},
    )
    assert_that(result.execution_failed).is_false()
    assert_that(found).is_equal_to(native)


def test_directory_named_like_an_option_is_scanned(
    get_plugin: Callable[[str], BaseToolPlugin],
    parent_config: Path,
) -> None:
    """Astra's Round 10 P2: ``./--help`` is a directory, not Trivy's help flag.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        parent_config: The staged root.
    """
    _secret_config(parent_config)
    vendor = parent_config / "--help" / "vendor"
    vendor.mkdir(parents=True)
    (vendor / "settings.ini").write_text(f"[github]\ntoken = {FAKE_GITHUB_TOKEN}\n")

    result, found = _lintro(get_plugin("trivy"), "./--help")

    native = _native(parent_config, "./--help")
    assert_that(native).is_equal_to(
        {("--help/vendor/settings.ini", "github-pat")},
    )
    assert_that(result.execution_failed).is_false()
    assert_that(found).is_equal_to(native)


def test_custom_secret_config_by_relative_path(
    get_plugin: Callable[[str], BaseToolPlugin],
    parent_config: Path,
) -> None:
    """A ``secret.config`` relative to the config resolves as natively.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        parent_config: The staged root.
    """
    _secret_config(parent_config, "secret:\n  config: ./custom.yaml\n")
    (parent_config / "custom.yaml").write_text(CUSTOM_RULES)
    (parent_config / "service" / "vendor" / "settings.ini").write_text(CUSTOM_SECRET)

    result, found = _lintro(get_plugin("trivy"), "service")

    native = _native(parent_config, "service")
    assert_that(native).contains(("service/vendor/settings.ini", "demo-custom"))
    assert_that(result.execution_failed).is_false()
    assert_that(found).is_equal_to(native)


def test_relative_skip_dirs_and_skip_files(
    get_plugin: Callable[[str], BaseToolPlugin],
    parent_config: Path,
) -> None:
    """Path-qualified ``skip-dirs`` and ``skip-files`` match as natively.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        parent_config: The staged root.
    """
    _secret_config(
        parent_config,
        "  skip-dirs: [service/vendor]\n  skip-files: [service/skipped.ini]\n",
    )
    token = f"token = {FAKE_GITHUB_TOKEN}\n"
    service = parent_config / "service"
    (service / "vendor" / "settings.ini").write_text(token)
    (service / "skipped.ini").write_text(token)
    (service / "kept.ini").write_text(token)

    result, found = _lintro(get_plugin("trivy"), "service")

    native = _native(parent_config, "service")
    assert_that(native).is_equal_to({("service/kept.ini", "github-pat")})
    assert_that(result.execution_failed).is_false()
    assert_that(found).is_equal_to(native)


def test_relative_ignorefile_in_a_parent_config(
    get_plugin: Callable[[str], BaseToolPlugin],
    parent_config: Path,
) -> None:
    """``ignorefile: ./ignore.txt`` suppresses as natively and is reported.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        parent_config: The staged root.
    """
    _secret_config(parent_config, "ignorefile: ./ignore.txt\n")
    (parent_config / "ignore.txt").write_text("github-pat\n")
    service = parent_config / "service"
    (service / "settings.ini").write_text(f"token = {FAKE_GITHUB_TOKEN}\n")

    result, found = _lintro(get_plugin("trivy"), "service")

    assert_that(_native(parent_config, "service")).is_empty()
    assert_that(result.execution_failed).is_false()
    assert_that(found).is_empty()
    rows = result.metadata.get("suppressions", [])
    assert_that([(r["id"], r["status"]) for r in rows]).is_equal_to(
        [("github-pat", "active")],
    )


def test_explicitly_named_missing_default_ignore_file_is_incomplete(
    get_plugin: Callable[[str], BaseToolPlugin],
    parent_config: Path,
) -> None:
    """Astra's Round 9 P3: ``ignorefile: .trivyignore`` that is missing.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        parent_config: The staged root.
    """
    _secret_config(parent_config, "ignorefile: .trivyignore\n")

    result, _ = _lintro(get_plugin("trivy"), "service")

    assert_that(result.execution_failed).is_true()
    assert_that(result.output).contains(
        f"the ignore file {parent_config / '.trivyignore'} that the Trivy "
        "settings name is missing",
    )


def test_scan_directory_renamed_below_the_policy_root_is_incomplete(
    get_plugin: Callable[[str], BaseToolPlugin],
    parent_config: Path,
) -> None:
    """``service`` renamed and replaced right before Trivy starts.

    Trivy scans ``service`` by name from the held policy root, so it reads
    the replacement; the identity check after the run catches that, and the
    run is incomplete instead of a pass.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        parent_config: The staged root.
    """
    _secret_config(parent_config)
    service = parent_config / "service"
    (service / "settings.ini").write_text(f"token = {FAKE_GITHUB_TOKEN}\n")
    plugin = get_plugin("trivy")
    real_run = getattr(plugin, "_run_in_held_directory")  # noqa: B009 - Trivy only

    def _run(cmd: list[str], **kwargs: Any) -> Any:
        service.rename(parent_config / "service-old")
        service.mkdir()
        return real_run(cmd, **kwargs)

    with pytest.MonkeyPatch.context() as patcher:
        patcher.setattr(plugin, "_run_in_held_directory", _run)
        result = plugin.check(["service"], {})

    assert_that(result.execution_failed).is_true()
    assert_that(result.issues).is_empty()
    assert_that(result.output).contains("was moved or replaced while Trivy scanned")


def test_no_policy_copies_in_the_temporary_directory(
    get_plugin: Callable[[str], BaseToolPlugin],
    parent_config: Path,
) -> None:
    """A real scan writes nothing to the temporary directory for its policy.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        parent_config: The staged root.
    """
    _secret_config(parent_config)
    (parent_config / ".trivyignore").write_text("github-pat\n")
    before = set(os.listdir(tempfile.gettempdir()))

    get_plugin("trivy").check(["service"], {})

    created = set(os.listdir(tempfile.gettempdir())) - before
    assert_that([name for name in created if "lintro-trivy" in name]).is_empty()


def test_trivy_beside_other_tools_in_the_threaded_executor_never_hangs(
    get_plugin: Callable[[str], BaseToolPlugin],
    parent_config: Path,
) -> None:
    """Trivy runs in lintro's thread pool beside other tools, many times.

    The launcher starts Trivy without running Python between fork and exec
    in this threaded process; every round finishes with the finding.

    Args:
        get_plugin: Fixture factory to get plugin instances.
        parent_config: The staged root.
    """
    _secret_config(parent_config)
    service = parent_config / "service"
    (service / "settings.ini").write_text(f"token = {FAKE_GITHUB_TOKEN}\n")
    (service / "app.py").write_text("import os\n")
    tools = [("trivy", get_plugin("trivy")), ("ruff", get_plugin("ruff"))]

    async def _round() -> list[tuple[str, ToolResult]]:
        with AsyncToolExecutor(max_workers=4) as executor:
            return await asyncio.wait_for(
                executor.run_tools_parallel(tools, ["service"], Action.CHECK),
                timeout=120,
            )

    for _ in range(8):
        results = dict(asyncio.run(_round()))
        trivy = results["trivy"]
        assert_that(trivy.execution_failed).is_false()
        assert_that([str(i.file) for i in trivy.issues]).is_equal_to(
            ["service/settings.ini"],
        )
        assert_that(results).contains_key("ruff")
