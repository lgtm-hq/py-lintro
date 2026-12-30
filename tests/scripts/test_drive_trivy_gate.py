"""Tests for scripts/build/drive_trivy_gate.py, the built-binary Trivy gate.

The gate runs against a compiled binary in the release jobs. Here it runs
against lintro under this interpreter, through a wrapper script standing in
for the binary, with the fake trivy fixture: the checks pass for a lintro
whose launcher works and fail for one whose scanner outlives the timeout.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest
from assertpy import assert_that

_REPO = Path(__file__).resolve().parents[2]
_DRIVER = _REPO / "scripts" / "build" / "drive_trivy_gate.py"

pytestmark = pytest.mark.skipif(not hasattr(os, "fchdir"), reason="POSIX only")


def _driver() -> ModuleType:
    """Load the driver module.

    Returns:
        The loaded ``drive_trivy_gate`` module.
    """
    spec = importlib.util.spec_from_file_location("drive_trivy_gate", _DRIVER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wrapper(tmp_path: Path, body: str) -> Path:
    """Write an executable standing in for the built binary.

    Args:
        tmp_path: Temporary directory.
        body: Shell lines after the shebang.

    Returns:
        The wrapper's path.
    """
    wrapper = tmp_path / "bin" / "lintro"
    wrapper.parent.mkdir()
    wrapper.write_text(f"#!/bin/sh\n{body}\n")
    wrapper.chmod(0o755)
    return wrapper


@pytest.fixture
def no_real_trivy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the gate to its fake trivy checks.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    path = [str(Path(sys.executable).parent), "/usr/bin", "/bin"]
    monkeypatch.setenv("PATH", os.pathsep.join(path))


def test_gate_passes_for_a_working_launcher(
    tmp_path: Path,
    no_real_trivy: None,
) -> None:
    """Lintro's launcher reports the secret and stops a hanging scanner.

    Args:
        tmp_path: Temporary directory.
        no_real_trivy: Keeps a host trivy out of the run.
    """
    binary = _wrapper(tmp_path, f'exec "{sys.executable}" -m lintro "$@"')

    passed = _driver().run_gate(str(binary))

    assert_that(passed[0]).contains("secret reported")
    assert_that(passed[1]).contains("stopped the scanner itself")


def test_gate_fails_when_the_scanner_outlives_the_timeout(
    tmp_path: Path,
    no_real_trivy: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A scanner in a session of its own survives the timeout: the gate fails.

    The stand-in trivy starts the hanging scanner and waits for it. lintro's
    timeout stops everything in the process group it holds, so only a scanner
    that left that group, as this one does, keeps running.

    Args:
        tmp_path: Temporary directory.
        no_real_trivy: Keeps a host trivy out of the run.
        monkeypatch: Pytest monkeypatch fixture.
    """
    driver = _driver()
    fake = tmp_path / "fake-trivy"
    fake.mkdir()
    real_fake = driver.FAKE_DIR / "trivy"
    escape = 'import os; os.setsid(); os.execlp("sleep", "sleep", "30")'
    (fake / "trivy").write_text(
        "#!/bin/sh\n"
        'if [ -z "$LINTRO_FAKE_TRIVY_HANG" ]; then exec "'
        + str(real_fake)
        + '" "$@"; fi\n'
        f"'{sys.executable}' -ISc '{escape}' &\n"
        'echo "$! $(pwd)" > "$LINTRO_FAKE_TRIVY_RECORD"\n'
        "wait\n",
    )
    (fake / "trivy").chmod(0o755)
    monkeypatch.setattr(driver, "FAKE_DIR", fake)
    binary = _wrapper(tmp_path, f'exec "{sys.executable}" -m lintro "$@"')

    # The gate itself then ends the scanner.
    with pytest.raises(driver.GateError, match="outlived lintro's timeout"):
        driver.run_gate(str(binary))


def test_missing_binary_fails(tmp_path: Path) -> None:
    """A missing binary is a failure, not a pass.

    Args:
        tmp_path: Temporary directory.
    """
    assert_that(_driver().main([str(tmp_path / "missing")])).is_equal_to(1)
