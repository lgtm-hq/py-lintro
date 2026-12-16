"""``install-tools.sh --replace`` and its post-install version check (#3567).

The installer runs as a subprocess on a hermetic ``PATH``, as in the hadolint
installer tests: ``curl`` and ``uname`` are stubs, every other command it
needs is a symlink to the real binary, and the ``curl`` stub serves a fake
osv-scanner release and logs each URL it is asked for. A second directory
holds the "existing" osv-scanner, and the order of the two directories on
``PATH`` decides which one the post-install check finds.

The check is lintro's own module, run under ``LINTRO_PYTHON``. The real
manifest has no known-bad entry for osv-scanner, so the real check is driven
with a version below the minimum; the known-bad path of the module has its
own tests, and a stub ``LINTRO_PYTHON`` covers how the script handles each
exit status.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess  # nosec B404 - fixed argv, shell=False, controlled test input
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro._tool_versions import get_tool_version
from lintro.tools.core.install_hints import SCRIPT_REPLACEABLE_TOOLS

_REPO_ROOT = Path(__file__).resolve().parents[4]
_INSTALL_TOOLS = _REPO_ROOT / "scripts" / "utils" / "install-tools.sh"
_VERSION = get_tool_version("osv_scanner") or ""
_RELEASE_URL = f"https://github.com/google/osv-scanner/releases/download/v{_VERSION}"
_ASSET = "osv-scanner_linux_amd64"
#: A synthetic version below any real minimum.
_TOO_OLD = "0.0.1"
_REAL_TOOLS = (
    "awk",
    "basename",
    "cat",
    "chmod",
    "cp",
    "dirname",
    "grep",
    "head",
    "mkdir",
    "mktemp",
    "mv",
    "rm",
    "sed",
    "sha256sum",
    "shasum",
    "sort",
    "tr",
)

_CURL_STUB = """#!/bin/sh
url=""
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
echo "curl $url" >> "$STUB_LOG"
name="${url##*/}"
[ -f "$FAKE_RELEASE/$name" ] || exit 22
cp "$FAKE_RELEASE/$name" "$out"
"""

_UNAME_STUB = """#!/bin/sh
case "$1" in
  -s) echo Linux ;;
  -m) echo x86_64 ;;
  *) echo Linux ;;
esac
"""


def _modern_bash() -> str | None:
    """Locate a bash new enough to run the installer.

    Returns:
        Path to a bash >= 4 interpreter, or None when only an older one exists.
    """
    bash = shutil.which("bash")
    if bash is None:
        return None
    probe = subprocess.run(  # nosec B603 - fixed argv in a controlled test
        [bash, "-c", "echo ${BASH_VERSINFO[0]}"],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    major = probe.stdout.strip()
    return bash if major.isdigit() and int(major) >= 4 else None


_BASH = _modern_bash()

#: install-tools.sh exit status for a refused version (see its header).
_EXIT_REFUSED = 42


@pytest.fixture
def bash() -> str:
    """Return a bash that can run the installer, or skip the test.

    Returns:
        Path to a bash >= 4 interpreter.
    """
    if _BASH is None:
        pytest.skip("install-tools.sh requires bash >= 4 (associative arrays)")
    return _BASH


@dataclass(frozen=True)
class _Run:
    """Outcome of one installer run.

    Attributes:
        returncode: Installer exit status.
        output: Combined stdout and stderr.
        calls: Lines logged by the stubs.
        installed: Where ``--local`` installs osv-scanner.
        existing: The osv-scanner that was on PATH before the run.
    """

    returncode: int
    output: str
    calls: list[str]
    installed: Path
    existing: Path


def _write_exe(path: Path, content: str) -> None:
    """Write an executable script.

    Args:
        path: Destination path.
        content: Script text.
    """
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _scanner(version: str) -> str:
    """Return an osv-scanner stand-in that reports ``version``.

    Args:
        version: Version to print.

    Returns:
        Script text.
    """
    return f'#!/bin/sh\necho "osv-scanner version: {version}"\n'


def _run(
    bash: str,
    tmp_path: Path,
    *args: str,
    existing: str,
    bin_dir_first: bool = True,
    include_bin_dir: bool = True,
    checker: str | None = None,
    sums: str | None = None,
) -> _Run:
    """Run ``install-tools.sh --local --tools osv-scanner`` hermetically.

    Args:
        bash: Bash interpreter to run the installer with.
        tmp_path: Per-test temporary directory.
        *args: Extra installer flags, such as ``--replace``.
        existing: Version the already-installed osv-scanner reports.
        bin_dir_first: Whether the install directory comes before the
            existing osv-scanner on PATH.
        include_bin_dir: Whether the install directory is present on the
            caller's incoming PATH at all.
        checker: Script text for a stub ``LINTRO_PYTHON``; the real Python
            runs lintro's check when None.
        sums: Contents of the release checksum file; a correct one when None.

    Returns:
        The installer outcome.
    """
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name in _REAL_TOOLS:
        real = shutil.which(name)
        if real is not None:
            (stubs / name).symlink_to(real)
    _write_exe(stubs / "python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    _write_exe(stubs / "curl", _CURL_STUB)
    _write_exe(stubs / "uname", _UNAME_STUB)
    _write_exe(stubs / "sleep", "#!/bin/sh\nexit 0\n")

    old = tmp_path / "old"
    old.mkdir()
    _write_exe(old / "osv-scanner", _scanner(existing))

    release = tmp_path / "release"
    release.mkdir()
    binary = _scanner(_VERSION)
    (release / _ASSET).write_text(binary, encoding="utf-8")
    digest = hashlib.sha256(binary.encode()).hexdigest()
    (release / "osv-scanner_SHA256SUMS").write_text(
        sums if sums is not None else f"{digest}  {_ASSET}\n",
        encoding="utf-8",
    )

    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    log = tmp_path / "calls.log"
    log.touch()
    python = sys.executable
    if checker is not None:
        python = str(tmp_path / "checker")
        _write_exe(Path(python), checker)
    if not include_bin_dir:
        order = [old]
    else:
        order = [bin_dir, old] if bin_dir_first else [old, bin_dir]

    result = subprocess.run(  # nosec B603 - fixed argv in a controlled test
        [bash, str(_INSTALL_TOOLS), "--local", *args, "--tools", "osv-scanner"],
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
        env={
            "HOME": str(home),
            "PATH": ":".join(str(p) for p in (*order, stubs)),
            "FAKE_RELEASE": str(release),
            "STUB_LOG": str(log),
            "LINTRO_PYTHON": python,
        },
    )
    return _Run(
        returncode=result.returncode,
        output=result.stdout + result.stderr,
        calls=log.read_text(encoding="utf-8").splitlines(),
        installed=bin_dir / "osv-scanner",
        existing=old / "osv-scanner",
    )


def test_default_mode_keeps_an_accepted_existing_install(
    bash: str,
    tmp_path: Path,
) -> None:
    """Without --replace a tool on PATH is kept and passes the check."""
    run = _run(bash, tmp_path, existing=_VERSION)

    assert_that(run.returncode).is_equal_to(0)
    assert_that(run.output).contains("osv-scanner already installed")
    assert_that(run.output).contains("Versions accepted")
    assert_that(run.calls).is_empty()
    assert_that(run.installed.exists()).is_false()


def test_default_mode_refuses_a_kept_version_lintro_refuses(
    bash: str,
    tmp_path: Path,
) -> None:
    """A kept install below the minimum fails the run instead of passing."""
    run = _run(bash, tmp_path, existing=_TOO_OLD)

    assert_that(run.returncode).is_equal_to(_EXIT_REFUSED)
    assert_that(run.output).contains("osv-scanner already installed")
    assert_that(run.output).contains(f"osv-scanner at {run.existing}")
    assert_that(run.output).contains(f"Version {_TOO_OLD} is below the minimum")
    assert_that(run.output).contains("lintro refuses the version found on PATH")


def test_replace_installs_the_checksummed_pin_over_an_existing_one(
    bash: str,
    tmp_path: Path,
) -> None:
    """--replace downloads and verifies the pinned release despite the old one."""
    run = _run(bash, tmp_path, "--replace", existing=_TOO_OLD)

    assert_that(run.returncode).is_equal_to(0)
    assert_that(run.calls).is_equal_to(
        [
            f"curl {_RELEASE_URL}/{_ASSET}",
            f"curl {_RELEASE_URL}/osv-scanner_SHA256SUMS",
        ],
    )
    assert_that(run.output).contains("Checksum verified", "Versions accepted")
    assert_that(run.output).does_not_contain("already installed")
    assert_that(run.installed.read_text(encoding="utf-8")).contains(_VERSION)


def test_replace_fails_while_another_install_shadows_the_pin(
    bash: str,
    tmp_path: Path,
) -> None:
    """The pin lands, but the old binary comes first on PATH: exit non-zero."""
    run = _run(bash, tmp_path, "--replace", existing=_TOO_OLD, bin_dir_first=False)

    assert_that(run.returncode).is_equal_to(_EXIT_REFUSED)
    assert_that(run.installed.exists()).is_true()
    assert_that(run.output).contains(
        f"osv-scanner at {run.existing}",
        f"Install osv-scanner {_VERSION} from its release page",
        "If another install comes first on PATH, remove it",
    )


def test_replace_refuses_a_shadowing_allowed_version_that_is_not_the_pin(
    bash: str,
    tmp_path: Path,
) -> None:
    """A newer, unlisted release first on PATH means the pin did not land."""
    newer = f"{_VERSION}.1"
    run = _run(bash, tmp_path, "--replace", existing=newer, bin_dir_first=False)

    assert_that(run.returncode).is_equal_to(_EXIT_REFUSED)
    assert_that(run.installed.exists()).is_true()
    assert_that(run.output).contains(
        f"osv-scanner at {run.existing}",
        f"Version {newer} is not the pinned {_VERSION}",
        f"Install osv-scanner {_VERSION} from its release page",
    )


def test_default_mode_keeps_an_allowed_version_that_is_not_the_pin(
    bash: str,
    tmp_path: Path,
) -> None:
    """Without --replace only the refusal rules apply, as for lintro check."""
    run = _run(bash, tmp_path, existing=f"{_VERSION}.1")

    assert_that(run.returncode).is_equal_to(0)
    assert_that(run.output).contains("Versions accepted")


def test_replace_keeps_the_checksum_requirement(bash: str, tmp_path: Path) -> None:
    """A checksum mismatch still stops the install under --replace."""
    run = _run(
        bash,
        tmp_path,
        "--replace",
        existing=_TOO_OLD,
        sums=f"{'0' * 64}  {_ASSET}\n",
    )

    assert_that(run.returncode).is_equal_to(1)
    assert_that(run.output).contains("Checksum mismatch for osv-scanner")
    assert_that(run.installed.exists()).is_false()


def test_replace_fails_on_a_refusal_from_the_check(bash: str, tmp_path: Path) -> None:
    """Exit 3 from lintro's check (a known-bad release) fails the run."""
    run = _run(
        bash,
        tmp_path,
        "--replace",
        existing=_TOO_OLD,
        checker=(
            "#!/bin/sh\n"
            'echo "check args: $*" >> "$STUB_LOG"\n'
            'echo "osv-scanner: known-bad release" >&2\n'
            f"exit {_EXIT_REFUSED}\n"
        ),
    )

    assert_that(run.returncode).is_equal_to(_EXIT_REFUSED)
    assert_that(run.calls).contains(
        "check args: -m lintro.tools.core.installed_version_check --strict osv-scanner",
    )
    assert_that(run.output).contains(
        "osv-scanner: known-bad release",
        "lintro refuses the version found on PATH",
    )


@pytest.mark.parametrize(
    ("flags", "returncode", "message"),
    [
        (("--replace",), 1, "Cannot check the replaced version"),
        ((), 0, "Skipped the version check"),
    ],
    ids=["replace-fails", "default-warns"],
)
def test_a_check_that_cannot_run(
    bash: str,
    tmp_path: Path,
    flags: tuple[str, ...],
    returncode: int,
    message: str,
) -> None:
    """Under --replace an unrunnable check fails closed; otherwise it warns.

    Args:
        bash: Bash interpreter to run the installer with.
        tmp_path: Per-test temporary directory.
        flags: Installer flags.
        returncode: Expected installer exit status.
        message: Expected message.
    """
    run = _run(
        bash,
        tmp_path,
        *flags,
        existing=_VERSION,
        checker="#!/bin/sh\nexit 1\n",
    )

    assert_that(run.returncode).is_equal_to(returncode)
    assert_that(run.output).contains(message)


def test_dry_run_replace_downloads_nothing(bash: str, tmp_path: Path) -> None:
    """A dry run with --replace says what it would do and touches nothing."""
    run = _run(bash, tmp_path, "--dry-run", "--replace", existing=_TOO_OLD)

    assert_that(run.returncode).is_equal_to(0)
    assert_that(run.calls).is_empty()
    assert_that(run.output).contains(
        f"Would install osv-scanner v{_VERSION}",
        "Would check osv-scanner against lintro's minimum versions",
    )


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--replace"], "--replace requires --tools"),
        (["--replace", "--tools", "cppcheck"], "cannot install a pinned release"),
    ],
    ids=["no-tools", "unpinned-tool"],
)
def test_replace_refuses_what_it_cannot_pin(
    bash: str,
    args: list[str],
    message: str,
) -> None:
    """--replace needs named tools whose install path pins the release.

    Args:
        bash: Bash interpreter to run the installer with.
        args: Installer arguments.
        message: Expected error.
    """
    result = subprocess.run(  # nosec B603 - fixed argv in a controlled test
        [bash, str(_INSTALL_TOOLS), *args],
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )

    assert_that(result.returncode).is_equal_to(1)
    assert_that(result.stderr).contains(message)


def test_replaceable_tools_match_the_planner() -> None:
    """The script's --replace allowlist is the set the planner sends to it."""
    script = _INSTALL_TOOLS.read_text(encoding="utf-8")
    start = script.index("REPLACEABLE_TOOLS=(")
    block = script[start : script.index(")", start)]
    names = set(re.findall(r'"([a-z0-9-]+)"', block))

    assert_that(names).is_equal_to(set(SCRIPT_REPLACEABLE_TOOLS))
    assert_that(names).does_not_contain("cppcheck")


def test_replace_checks_the_callers_original_path_when_bin_dir_is_absent(
    bash: str,
    tmp_path: Path,
) -> None:
    """With BIN_DIR absent from the caller's PATH, --replace refuses the old binary.

    Args:
        bash: Bash interpreter to run the installer with.
        tmp_path: Per-test temporary directory.
    """
    run = _run(
        bash,
        tmp_path,
        "--replace",
        existing=_TOO_OLD,
        include_bin_dir=False,
    )

    assert_that(run.returncode).is_equal_to(_EXIT_REFUSED)
    assert_that(run.installed.is_file()).is_true()
    assert_that(run.output).contains(
        str(run.existing),
        "lintro refuses the version found on PATH",
        str(run.installed.parent),
    )
