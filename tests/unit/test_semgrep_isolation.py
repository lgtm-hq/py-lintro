"""Tests that semgrep is isolated from lintro's shared Python resolver."""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404 - drives install-semgrep.sh with a fixed argv
import tomllib
from pathlib import Path

import pytest
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]
_REQUIREMENTS = _REPO_ROOT / "requirements-semgrep.txt"
_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_UV_LOCK = _REPO_ROOT / "uv.lock"
_INSTALL_SCRIPT = _REPO_ROOT / "scripts" / "utils" / "install-semgrep.sh"
_INSTALL_TOOLS = _REPO_ROOT / "scripts" / "utils" / "install-tools.sh"
_COMPILE_SCRIPT = _REPO_ROOT / "scripts" / "ci" / "compile-semgrep-lock.sh"
_COMPILE_LIB = _REPO_ROOT / "scripts" / "ci" / "semgrep-lock-lib.sh"
_CHECK_SCRIPT = _REPO_ROOT / "scripts" / "ci" / "check-semgrep-lock.sh"
_DOCKER_CI = _REPO_ROOT / ".github" / "workflows" / "docker-ci.yml"
_IN_FILE = _REPO_ROOT / "requirements-semgrep.in"
_TOOLS_PUBLISH = _REPO_ROOT / ".github" / "workflows" / "docker-tools-publish.yml"
_PIN_RE = re.compile(r"^semgrep==([0-9][^\s\\]+)", re.MULTILINE)
_IN_PIN_RE = re.compile(r"^semgrep==([0-9][^\s]+)\s*$", re.MULTILINE)


def _semgrep_pin() -> str:
    """Return the exact semgrep pin from the isolated requirements file.

    Returns:
        Pinned semgrep version string.
    """
    text = _REQUIREMENTS.read_text(encoding="utf-8")
    match = _PIN_RE.search(text)
    assert_that(match).is_not_none()
    assert match is not None
    return match.group(1)


def test_semgrep_requirements_file_exists_and_is_fully_pinned() -> None:
    """The isolated lockfile exists, pins every package, and includes hashes."""
    text = _REQUIREMENTS.read_text(encoding="utf-8")
    assert_that(text).is_not_empty()
    assert_that(text).contains("--hash=sha256:")
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip().rstrip("\\").strip()
        if not line or line.startswith("--"):
            continue
        assert_that(line).contains("==")


def test_semgrep_in_pin_matches_compiled_lockfile() -> None:
    """The committed .in pin and the compiled lockfile agree on semgrep."""
    in_text = _IN_FILE.read_text(encoding="utf-8")
    in_match = _IN_PIN_RE.search(in_text)
    assert_that(in_match).is_not_none()
    assert in_match is not None
    assert_that(in_match.group(1)).is_equal_to(_semgrep_pin())
    compile_script = _COMPILE_SCRIPT.read_text(encoding="utf-8")
    # The resolver invocation lives in the shared library since #2436 so the
    # recompile script and the CI drift gate cannot diverge.
    assert_that(compile_script).contains("semgrep-lock-lib.sh")
    library = _COMPILE_LIB.read_text(encoding="utf-8")
    assert_that(library).contains("--generate-hashes")
    assert_that(library).contains("requirements-semgrep.in")
    assert_that(_COMPILE_SCRIPT.stat().st_mode & 0o111).is_not_equal_to(0)


def test_semgrep_lockfile_drift_is_gated_in_ci() -> None:
    """A stale lockfile fails its own CI check, not the whole pipeline (#2436).

    Nothing recompiles the lockfile automatically — the Mend-hosted Renovate
    app never executed post-upgrade commands — so the gate is the enforcement.
    """
    assert_that(_CHECK_SCRIPT.exists()).is_true()
    assert_that(_CHECK_SCRIPT.stat().st_mode & 0o111).is_not_equal_to(0)
    check_script = _CHECK_SCRIPT.read_text(encoding="utf-8")
    assert_that(check_script).contains("semgrep-lock-lib.sh")
    assert_that(check_script).contains("Run: scripts/ci/compile-semgrep-lock.sh")

    workflow = _DOCKER_CI.read_text(encoding="utf-8")
    assert_that(workflow).contains("scripts/ci/check-semgrep-lock.sh")


def test_semgrep_requirements_pin_matches_manifest(
    generated_version_artifacts: Path,
) -> None:
    """The requirements pin and the rendered artifacts agree on semgrep.

    Cross-checks against freshly generated outputs (#2179) rather than the
    checkout's committed copies, so the check keeps working once the
    artifacts stop being committed.

    Args:
        generated_version_artifacts: Session dir with the rendered outputs.
    """
    pin = _semgrep_pin()
    manifest = json.loads(
        (generated_version_artifacts / "manifest.json").read_text(encoding="utf-8"),
    )
    entry = next(tool for tool in manifest["tools"] if tool["name"] == "semgrep")
    assert_that(entry["version"]).is_equal_to(pin)
    generated = (generated_version_artifacts / "_generated_versions.py").read_text(
        encoding="utf-8",
    )
    assert_that(generated).contains(f'"semgrep": "{pin}"')


def test_tools_extra_does_not_include_semgrep() -> None:
    """``lintro[tools]`` must not pull semgrep into the shared resolver."""
    pyproject = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    extras = pyproject["project"]["optional-dependencies"]
    tools = extras["tools"]
    assert_that(any(item.startswith("semgrep") for item in tools)).is_false()
    assert_that(any(item.startswith("sqlfluff") for item in tools)).is_true()
    assert_that(any(item.startswith("pip-audit") for item in tools)).is_true()
    uv = pyproject["tool"]["uv"]
    # The guard is that no uv override re-introduces semgrep into the shared
    # resolver, not that the table is empty: #2378 added an unrelated
    # `docstring-parser` override, checked by
    # tests/unit/test_docstring_parser_override.py.
    overrides = uv.get("override-dependencies", [])
    assert_that(any(item.startswith("semgrep") for item in overrides)).is_false()


def test_semgrep_lockfile_overrides_the_vulnerable_wcmatch_pin() -> None:
    """The compiled lock carries a wcmatch release with both ReDoS fixes."""
    match = re.search(
        r"^wcmatch==([0-9]+)\.",
        _REQUIREMENTS.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert match is not None
    assert_that(int(match.group(1))).is_greater_than_or_equal_to(13)


def test_uv_lock_has_no_semgrep_package() -> None:
    """The shared lockfile must not retain a semgrep package entry."""
    text = _UV_LOCK.read_text(encoding="utf-8")
    assert_that(text).does_not_contain('name = "semgrep"')


def test_install_semgrep_script_uses_locked_sync() -> None:
    """The install script syncs the committed lockfile into a dedicated venv."""
    text = _INSTALL_SCRIPT.read_text(encoding="utf-8")
    assert_that(text).contains("uv venv")
    assert_that(text).contains("uv pip sync")
    assert_that(text).contains("uv pip check")
    assert_that(text).contains("requirements-semgrep.txt")
    assert_that(text).contains("pysemgrep")
    assert_that(text).contains("semgrep-core")
    executable_lines = [
        line
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert_that("\n".join(executable_lines)).does_not_contain("uv tool install")
    assert_that(_INSTALL_SCRIPT.stat().st_mode & 0o111).is_not_equal_to(0)
    tools_installer = _INSTALL_TOOLS.read_text(encoding="utf-8")
    assert_that(tools_installer).contains("install-semgrep.sh")
    assert_that(tools_installer).does_not_contain(
        'install_python_package "semgrep"',
    )


def test_tools_dockerfile_copies_semgrep_lockfile() -> None:
    """The tools image must copy the isolated lockfile into the build context."""
    dockerfile = _REPO_ROOT / "docker" / "tools.Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")
    assert_that(text).contains("COPY requirements-semgrep.txt")
    assert_that(text).contains("/opt/semgrep-venv")


def test_ci_dockerfile_installs_isolated_semgrep() -> None:
    """The CI image must re-sync isolated semgrep from this build's lockfile.

    The root image is FROM a digest-pinned tools base, so a lockfile bump
    would otherwise dogfood the previous binary and skip on version lag
    until the tools digest is republished.
    """
    dockerfile = _REPO_ROOT / "Dockerfile"
    text = dockerfile.read_text(encoding="utf-8")
    assert_that(text).contains("COPY requirements-semgrep.txt")
    assert_that(text).contains("COPY scripts/utils/install-semgrep.sh")
    uninstall_at = text.find("uv pip uninstall --system")
    install_at = text.find("install-semgrep.sh --docker")
    assert_that(uninstall_at).is_not_equal_to(-1)
    assert_that(install_at).is_not_equal_to(-1)
    assert_that(uninstall_at).is_less_than(install_at)
    assert_that(text).contains("/opt/semgrep-venv")
    assert_that(text).contains("semgrep --version")


def test_tools_publish_workflow_rebuilds_on_semgrep_isolation_changes() -> None:
    """Lockfile or installer edits must rebuild the tools image."""
    text = _TOOLS_PUBLISH.read_text(encoding="utf-8")
    assert_that(text).contains("scripts/utils/install-semgrep.sh")
    assert_that(text).contains("requirements-semgrep.txt")


def test_docker_ci_full_lint_includes_semgrep_lockfile() -> None:
    """A semgrep lockfile bump must force full-repo dogfood, not changed-files."""
    docker_ci = (_REPO_ROOT / ".github" / "workflows" / "docker-ci.yml").read_text(
        encoding="utf-8",
    )
    assert_that(docker_ci).contains("requirements-semgrep.in")
    assert_that(docker_ci).contains("requirements-semgrep.txt")


def test_install_semgrep_script_help_and_dry_run() -> None:
    """The installer documents usage and dry-run does not mutate the system."""
    help_result = subprocess.run(  # nosec B603 - fixed argv, shell=False
        [str(_INSTALL_SCRIPT), "--help"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert_that(help_result.returncode).is_equal_to(0)
    assert_that(help_result.stdout).contains("requirements-semgrep.txt")

    dry_run = subprocess.run(  # nosec B603 - fixed argv, shell=False
        [str(_INSTALL_SCRIPT), "--dry-run", "--local"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert_that(dry_run.returncode).is_equal_to(0)
    assert_that(dry_run.stdout).contains("[DRY-RUN]")
    assert_that(dry_run.stdout).contains("uv pip sync")


_STUB_UV = """#!/bin/sh
# Stand-in for uv: `venv DIR` fabricates a venv with the semgrep entry points;
# `pip sync` is a no-op and `pip check` replays $STUB_CHECK_OUTPUT as a failure.
if [ "$1 $2" = "pip check" ] && [ -n "$STUB_CHECK_OUTPUT" ]; then
	printf '%s\\n' "$STUB_CHECK_OUTPUT" >&2
	exit 1
fi
if [ "$1" = venv ]; then
	mkdir -p "$2/bin"
	for n in python semgrep pysemgrep semgrep-core; do
		printf '#!/bin/sh\\necho "$0"\\n' > "$2/bin/$n"
		chmod 0755 "$2/bin/$n"
	done
fi
"""


def _install_with_stub_uv(
    tmp_path: Path,
    check_output: str = "",
    expected_returncode: int = 0,
) -> tuple[Path, Path]:
    """Run the installer against a stub uv and return its venv and bin dirs.

    Args:
        tmp_path: Scratch directory holding the stub, venv and bin dir.
        check_output: What the stubbed ``uv pip check`` fails with, if anything.
        expected_returncode: Exit status the installer must finish with.

    Returns:
        The fabricated venv directory and the directory that received symlinks.
    """
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    stub = stub_dir / "uv"
    stub.write_text(_STUB_UV, encoding="utf-8")
    stub.chmod(0o755)
    venv, bin_dir = tmp_path / "venv", tmp_path / "bin"
    # Prime bin_dir with what older installs left behind: a symlink into the
    # venv and a launcher script. The installer must replace both, not write
    # through them into the venv.
    (venv / "bin").mkdir(parents=True)
    bin_dir.mkdir()
    for name in ("python", "semgrep", "pysemgrep", "semgrep-core"):
        (venv / "bin" / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (venv / "bin" / name).chmod(0o755)
    (bin_dir / "semgrep").symlink_to(venv / "bin" / "semgrep")
    (bin_dir / "pysemgrep").write_text(
        "#!/bin/sh\n# launcher from semgrep/semgrep#11979\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # nosec B603 - fixed argv, shell=False, stub uv
        [str(_INSTALL_SCRIPT), "--venv", str(venv), "--bin-dir", str(bin_dir)],
        cwd=_REPO_ROOT,
        env={
            "PATH": f"{stub_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "STUB_CHECK_OUTPUT": check_output,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert_that(result.returncode).described_as(result.stderr).is_equal_to(
        expected_returncode,
    )
    return venv, bin_dir


def test_install_semgrep_symlinks_the_venv_entry_points(tmp_path: Path) -> None:
    """semgrep, pysemgrep and semgrep-core are symlinks into the venv.

    Semgrep 1.189.0 fixes the CPython 3.15 stack-limit crash (#11979), so the
    stack-capping launchers earlier releases needed are gone. A launcher or
    symlink an older install left behind is replaced, never written through.

    Args:
        tmp_path: Scratch directory for the stubbed install.
    """
    venv, bin_dir = _install_with_stub_uv(tmp_path)

    for name in ("semgrep", "pysemgrep", "semgrep-core"):
        link = bin_dir / name
        assert_that(link.is_symlink()).described_as(name).is_true()
        assert_that(link.resolve()).is_equal_to((venv / "bin" / name).resolve())
        text = (venv / "bin" / name).read_text(encoding="utf-8")
        assert_that(text).described_as(f"{name} venv script").is_equal_to(
            "#!/bin/sh\n",
        )


_OVERRIDDEN_PIN = (
    "The package `semgrep` requires `wcmatch~=8.3`, but `13.0.2` is installed"
)
_OTHER_CONFLICT = (
    "The package `semgrep` requires `mcp==1.29.0`, but `1.30.0` is installed"
)


@pytest.mark.parametrize(
    ("check_output", "returncode"),
    [
        (f"Found 1 incompatibility\n{_OVERRIDDEN_PIN}", 0),
        (f"Found 1 incompatibility\n{_OTHER_CONFLICT}", 1),
        (f"Found 2 incompatibilities\n{_OVERRIDDEN_PIN}\n{_OTHER_CONFLICT}", 1),
        ("error: no interpreter found", 1),
    ],
    ids=["overridden-pin", "other-conflict", "extra-conflict", "check-broken"],
)
def test_install_semgrep_tolerates_only_the_overridden_pin(
    tmp_path: Path,
    check_output: str,
    returncode: int,
) -> None:
    """``uv pip check`` may report the wcmatch override and nothing else.

    Args:
        tmp_path: Scratch directory for the stubbed install.
        check_output: What the stubbed ``uv pip check`` reports.
        returncode: Exit status the installer must finish with.
    """
    _, bin_dir = _install_with_stub_uv(tmp_path, check_output, returncode)

    installed = (bin_dir / "semgrep-core").is_symlink()
    assert_that(installed).is_equal_to(returncode == 0)
