"""Semgrep's rule path filters select the same files under the wcmatch override.

The isolated lock holds ``wcmatch`` past Semgrep's declared range
(``semgrep-overrides.txt``). Semgrep matches rule ``paths`` with it, so a
change in matching would silently skip files. The real binary scans a fixture
tree and the reported paths are compared exactly.
"""

from __future__ import annotations

import json
import shutil
import subprocess  # nosec B404 - runs the real semgrep binary, shell disabled
from pathlib import Path

from assertpy import assert_that

from tests.integration._tools import require_tool

pytestmark = require_tool("semgrep")

_RULES = """rules:
  - id: included
    pattern: eval(...)
    message: avoid eval
    languages: [python]
    severity: WARNING
    paths:
      include: ["**/spec/**/*.py", "docs", "*.dot/*.py"]
  - id: not-excluded
    pattern: eval(...)
    message: avoid eval
    languages: [python]
    severity: WARNING
    paths:
      exclude: ["src/**", "/docs", "**/deep/**"]
"""

_SOURCES = (
    ".hidden/m.py",
    "a.dot/m.py",
    "docs/m.py",
    "lib/spec/deep/er/m.py",
    "plain/m.py",
    "src/a/spec/m.py",
)


def test_rule_path_filters_report_exactly_the_selected_files(tmp_path: Path) -> None:
    """``include`` and ``exclude`` globs keep their meaning.

    Args:
        tmp_path: Directory for the fixture tree and rules.
    """
    root = tmp_path / "tree"
    for name in _SOURCES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("eval(x)\n")
    (tmp_path / "rules.yml").write_text(_RULES)
    semgrep = shutil.which("semgrep")
    assert semgrep is not None

    result = subprocess.run(  # nosec B603 - fixed argv, shell=False
        [
            semgrep,
            "scan",
            "--metrics=off",
            "--disable-version-check",
            "--config",
            str(tmp_path / "rules.yml"),
            "--json",
            ".",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert_that(result.returncode).described_as(result.stderr).is_equal_to(0)
    findings = sorted(
        (item["check_id"].rsplit(".", 1)[-1], item["path"])
        for item in json.loads(result.stdout)["results"]
    )
    assert_that(findings).is_equal_to(
        [
            ("included", "a.dot/m.py"),
            ("included", "docs/m.py"),
            ("included", "lib/spec/deep/er/m.py"),
            ("included", "src/a/spec/m.py"),
            ("not-excluded", ".hidden/m.py"),
            ("not-excluded", "a.dot/m.py"),
            ("not-excluded", "plain/m.py"),
        ],
    )
