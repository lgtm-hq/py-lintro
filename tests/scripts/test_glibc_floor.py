"""Tests for the Linux binary's glibc floor and its gate (#3622)."""

from __future__ import annotations

import importlib.util
import os
import re
import shlex
import shutil
import signal
import struct
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "build" / "glibc_floor.py"

# Where the floor is documented for users; each must state the same version.
_FLOOR_DOCS = (
    _REPO_ROOT / "README.md",
    _REPO_ROOT / "docs" / "getting-started.md",
    _REPO_ROOT / "docs" / "npm-distribution.md",
)

# Scripts that must read the floor from glibc_floor.py instead of restating it.
_FLOOR_READERS = (
    _REPO_ROOT / "scripts" / "build" / "build_linux_in_manylinux.sh",
    _REPO_ROOT / "scripts" / "build" / "smoke_floor_distro.sh",
    _REPO_ROOT / "scripts" / "ci" / "npm" / "smoke_test.sh",
    _REPO_ROOT / ".github" / "workflows" / "build-binaries.yml",
    _REPO_ROOT / ".github" / "workflows" / "publish-npm.yml",
)

_BUILD_BINARIES = _REPO_ROOT / ".github" / "workflows" / "build-binaries.yml"

_NEEDS_PROC = pytest.mark.skipif(
    not Path("/proc/self/exe").exists(),
    reason="needs Linux /proc",
)

# Ceilings no host binary reaches, for tests about the gate's mechanics
# that gate the host's own executables, whatever its glibc.
_OPEN_CEILINGS = {"GLIBC": "99", "GLIBCXX": "99", "CXXABI": "99"}

_VADDR_BASE = 0x10000
_PT_LOAD = 1
_PT_DYNAMIC = 2
_PT_NOTE = 4
_DT_STRTAB = 5
_DT_VERNEED = 0x6FFFFFFE
_DT_VERNEEDNUM = 0x6FFFFFFF


@pytest.fixture(scope="module")
def floor() -> ModuleType:
    """Import glibc_floor without running its command line.

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location("glibc_floor_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None  # narrow type for mypy
    module = importlib.util.module_from_spec(spec)
    sys.modules["glibc_floor_under_test"] = module
    spec.loader.exec_module(module)
    return module


def _verneed_blob(
    *,
    endian: str,
    needs: dict[str, list[str]],
    names: dict[str, int],
) -> bytes:
    """Encode Verneed/Vernaux chains.

    Args:
        endian: ``<`` or ``>``.
        needs: Library to the version names it is needed for.
        names: String-table offset of every name used.

    Returns:
        The encoded chains.
    """
    blob = b""
    libraries = list(needs)
    for index, library in enumerate(libraries):
        versions = needs[library]
        is_last = index == len(libraries) - 1
        next_need = 0 if is_last else 16 + 16 * len(versions)
        need = (1, len(versions), names[library], 16, next_need)
        blob += struct.pack(endian + "HHIII", *need)
        for aux_index, version in enumerate(versions):
            next_aux = 0 if aux_index == len(versions) - 1 else 16
            blob += struct.pack(endian + "IHHII", 0, 0, 2, names[version], next_aux)
    return blob


def _elf(
    needs: dict[str, list[str]] | None,
    *,
    elf_class: int = 2,
    big_endian: bool = False,
) -> bytes:
    """Build a minimal shared object with the given version requirements.

    Args:
        needs: Library to version names, or None for no dynamic section.
        elf_class: 1 for ELF32, 2 for ELF64.
        big_endian: Encode big-endian instead of little-endian.

    Returns:
        The ELF file's bytes.
    """
    endian = ">" if big_endian else "<"
    wide = elf_class == 2
    header_size, phdr_size = (64, 56) if wide else (52, 32)
    dyn_format = endian + ("qQ" if wide else "iI")
    strtab = b"\0"
    names: dict[str, int] = {}
    for name in [*(needs or {}), *(v for vs in (needs or {}).values() for v in vs)]:
        if name not in names:
            names[name] = len(strtab)
            strtab += name.encode() + b"\0"
    strtab_off = header_size + 2 * phdr_size
    verneed_off = strtab_off + len(strtab)
    verneed = _verneed_blob(endian=endian, needs=needs or {}, names=names)
    dyn_off = verneed_off + len(verneed)
    dynamic = b"".join(
        struct.pack(dyn_format, tag, value)
        for tag, value in (
            (_DT_STRTAB, _VADDR_BASE + strtab_off),
            (_DT_VERNEED, _VADDR_BASE + verneed_off),
            (_DT_VERNEEDNUM, len(needs or {})),
            (0, 0),
        )
    )
    total = dyn_off + len(dynamic)
    # PT_NOTE stands in for PT_DYNAMIC when the object has no dynamic section.
    dyn_type = _PT_DYNAMIC if needs is not None else _PT_NOTE
    ident = b"\x7fELF" + bytes((elf_class, 2 if big_endian else 1, 1)) + bytes(9)
    # e_type, e_machine, e_version, e_entry, e_phoff, e_shoff, e_flags,
    # e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx
    header = (3, 62, 1, 0, header_size, 0, 0, header_size, phdr_size, 2, 0, 0, 0)
    dyn_size = len(dynamic)
    if wide:
        header_format, phdr_format = "HHIQQQIHHHHHH", "IIQQQQQQ"
        # p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align
        load = (_PT_LOAD, 5, 0, _VADDR_BASE, 0, total, total, 0)
        dyn = (dyn_type, 6, dyn_off, _VADDR_BASE + dyn_off, 0, dyn_size, dyn_size, 8)
    else:
        header_format, phdr_format = "HHIIIIIHHHHHH", "IIIIIIII"
        # p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, p_align
        load = (_PT_LOAD, 0, _VADDR_BASE, 0, total, total, 5, 0)
        dyn = (dyn_type, dyn_off, _VADDR_BASE + dyn_off, 0, dyn_size, dyn_size, 6, 4)
    return b"".join(
        (
            ident,
            struct.pack(endian + header_format, *header),
            struct.pack(endian + phdr_format, *load),
            struct.pack(endian + phdr_format, *dyn),
            strtab,
            verneed,
            dynamic,
        ),
    )


_LIBC_AND_LIBSTDCXX = {
    "libc.so.6": ["GLIBC_2.17", "GLIBC_2.28"],
    "libstdc++.so.6": ["GLIBCXX_3.4.25", "CXXABI_1.3.11"],
}


@pytest.mark.parametrize(
    ("elf_class", "big_endian"),
    [(2, False), (1, False), (2, True)],
    ids=["elf64-le", "elf32-le", "elf64-be"],
)
def test_version_requirements_reads_every_library_and_version(
    floor: ModuleType,
    elf_class: int,
    big_endian: bool,
) -> None:
    """Each (library, version) pair the loader checks is reported."""
    data = _elf(_LIBC_AND_LIBSTDCXX, elf_class=elf_class, big_endian=big_endian)

    pairs = floor.version_requirements(data)

    assert_that(pairs).contains_only(
        ("libc.so.6", "GLIBC_2.17"),
        ("libc.so.6", "GLIBC_2.28"),
        ("libstdc++.so.6", "GLIBCXX_3.4.25"),
        ("libstdc++.so.6", "CXXABI_1.3.11"),
    )


def test_version_requirements_is_empty_without_a_dynamic_section(
    floor: ModuleType,
) -> None:
    """A static executable or object file needs nothing from the system."""
    assert_that(floor.version_requirements(_elf(None))).is_empty()


@pytest.mark.parametrize(
    "data",
    [b"#!/bin/sh\n" + bytes(80), b"\x7fELF\x02\x01\x01" + bytes(20)],
    ids=["not-elf", "truncated"],
)
def test_version_requirements_rejects_malformed_input(
    floor: ModuleType,
    data: bytes,
) -> None:
    """Bytes the parser cannot read raise instead of passing as clean."""
    with pytest.raises(floor.FloorError):
        floor.version_requirements(data)


def test_real_interpreter_needs_glibc_versions(floor: ModuleType) -> None:
    """On a glibc host the parser reads a real dynamic executable."""
    executable = Path(sys.executable).resolve()
    if executable.read_bytes()[:4] != b"\x7fELF":
        pytest.skip("the test interpreter is not an ELF executable on this host")

    result = floor.scan([executable])
    families = floor.highest_by_family(result.requirements)

    assert_that(result.elf_files).is_equal_to(1)
    assert_that(families).contains_key("GLIBC")


def test_violations_hold_each_family_to_its_own_ceiling(floor: ModuleType) -> None:
    """GLIBC, GLIBCXX and CXXABI are capped separately; other names pass."""
    names = [
        "GLIBC_2.28",
        "GLIBC_2.29",
        "GLIBCXX_3.4.25",
        "GLIBCXX_3.4.26",
        "CXXABI_1.3.11",
        "CXXABI_1.3.12",
        "GLIBC_PRIVATE",
        "GCC_7.0.0",
    ]
    requirements = [floor.Requirement("lib.so", "libc.so.6", name) for name in names]

    over = [requirement.name for requirement in floor.violations(requirements)]

    assert_that(over).is_equal_to(["GLIBC_2.29", "GLIBCXX_3.4.26", "CXXABI_1.3.12"])


def test_ceilings_start_at_the_stated_floor(floor: ModuleType) -> None:
    """The GLIBC ceiling is the floor itself, not a second copy of it."""
    assert_that(floor.CEILINGS["GLIBC"]).is_equal_to(floor.GLIBC_FLOOR)
    assert_that(floor.CEILINGS).contains_only("GLIBC", "GLIBCXX", "CXXABI")


def test_scan_counts_elf_files_once_and_skips_the_rest(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """Non-ELF files and symlinks are not counted; nested ELF files are."""
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "libx.so").write_bytes(_elf({"libc.so.6": ["GLIBC_2.17"]}))
    (tmp_path / "lintro").write_bytes(_elf({"libc.so.6": ["GLIBC_2.14"]}))
    (tmp_path / "notes.txt").write_text("not an ELF file\n", encoding="utf-8")
    (tmp_path / "liby.so").symlink_to(tmp_path / "lib" / "libx.so")

    result = floor.scan([tmp_path], label_root=tmp_path)

    assert_that(result.elf_files).is_equal_to(2)
    assert_that([r.path for r in result.requirements]).contains_only(
        "lib/libx.so",
        "lintro",
    )


@pytest.mark.parametrize(
    ("version", "expected_exit", "expected_line"),
    [
        ("GLIBC_2.28", 0, "OK: within the glibc floor"),
        ("GLIBC_2.38", 1, "FAIL "),
    ],
    ids=["at-floor", "above-floor"],
)
def test_scan_command_exit_code_follows_the_ceiling(
    floor: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    version: str,
    expected_exit: int,
    expected_line: str,
) -> None:
    """The gate passes at the floor and names the file above it."""
    (tmp_path / "libz.so").write_bytes(_elf({"libc.so.6": [version]}))

    exit_code = floor.main(["scan", str(tmp_path)])

    output = capsys.readouterr().out
    assert_that(exit_code).is_equal_to(expected_exit)
    assert_that(output).contains(expected_line)
    assert_that(output).contains(f"max {version}")


def test_scan_command_fails_when_no_elf_file_was_checked(
    floor: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An empty payload is not a pass: nothing was checked."""
    (tmp_path / "readme.txt").write_text("text\n", encoding="utf-8")

    exit_code = floor.main(["scan", str(tmp_path)])

    assert_that(exit_code).is_equal_to(1)
    assert_that(capsys.readouterr().out).contains("no ELF file found")


def test_check_command_rejects_a_launcher_that_is_not_elf(
    floor: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A wrong path fails closed before anything is run."""
    script = tmp_path / "lintro"
    script.write_text("#!/bin/sh\n", encoding="utf-8")

    exit_code = floor.main(["check", str(script)])

    assert_that(exit_code).is_equal_to(1)
    assert_that(capsys.readouterr().out).contains("not an ELF file")


def test_find_running_payload_returns_the_unpacked_directory(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """The directory a running process's executable sits in is the payload."""
    temp_root = tmp_path / "tmp"
    payload = temp_root / "onefile_42_1_7"
    payload.mkdir(parents=True)
    proc = tmp_path / "proc"
    for pid, target in (("1", Path("/usr/bin/init")), ("42", payload / "lintro")):
        (proc / pid).mkdir(parents=True)
        (proc / pid / "exe").symlink_to(target)
    (proc / "self").mkdir()

    found = floor.find_running_payload(temp_root, proc_root=proc)

    assert_that(found).is_equal_to(payload.resolve())


def test_find_running_payload_is_none_before_the_program_starts(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """Files alone are not enough: the program must be running from them."""
    temp_root = tmp_path / "tmp"
    (temp_root / "onefile_42_1_7").mkdir(parents=True)
    (tmp_path / "proc" / "7").mkdir(parents=True)
    (tmp_path / "proc" / "7" / "exe").symlink_to("/usr/bin/bash")

    found = floor.find_running_payload(temp_root, proc_root=tmp_path / "proc")

    assert_that(found).is_none()


@_NEEDS_PROC
def test_unpacked_payload_yields_the_running_program_directory(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """A launcher that unpacks into $TMPDIR and starts from there is found."""
    launcher = _shell_launcher(tmp_path, _unpack_and_run())

    with floor.unpacked_payload(launcher, timeout=30, grace=5) as payload:
        unpacked = sorted(path.name for path in payload.iterdir())
        name = payload.name

    assert_that(name).is_equal_to("onefile_test")
    assert_that(unpacked).is_equal_to(["lintro"])


def test_unpacked_payload_fails_when_the_launcher_exits_first(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """A binary that dies before unpacking fails with its exit code and stderr."""
    launcher = tmp_path / "launcher"
    launcher.write_text("#!/bin/sh\necho boom >&2\nexit 3\n", encoding="utf-8")
    launcher.chmod(0o755)

    with (
        pytest.raises(floor.FloorError, match="exited 3.*boom"),
        floor.unpacked_payload(launcher, timeout=30, grace=0.1),
    ):
        pass


def _bash() -> Path:
    """Locate the host's bash, the one ELF executable the stand-ins copy.

    Copies of coreutils programs cannot stand in: where coreutils is one
    multi-call binary (ubuntu-26.04), a copy dispatches on its own file name
    and refuses to run as ``lintro``. bash runs under any name, waits on
    stdin with a builtin, and, given a script name it cannot find in the
    working directory, looks the script up on ``PATH``.

    Returns:
        bash's resolved path.
    """
    found = shutil.which("bash")
    assert found is not None, "bash not on PATH"
    return Path(found).resolve()


#: Keeps a stand-in program alive until stdin closes, as ``lintro mcp`` does.
_WAIT_FOR_STDIN = "-c 'while read -r _; do :; done'"


def _shell_launcher(tmp_path: Path, body: str) -> Path:
    """Write a stand-in onefile launcher that runs ``body`` under /bin/sh.

    Args:
        tmp_path: Directory to write it in.
        body: Shell commands; ``$TMPDIR`` is the gate's private temp root.

    Returns:
        The executable launcher.
    """
    launcher = tmp_path / "launcher"
    launcher.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


def _unpack_and_run(*, extra: str = "") -> str:
    """Shell body that unpacks a program and runs it from the payload.

    Args:
        extra: Commands run after the program is unpacked, before it starts.

    Returns:
        The shell commands.
    """
    return (
        'dir="$TMPDIR/onefile_test"\n'
        'mkdir -p "$dir"\n'
        f'cp "{_bash()}" "$dir/lintro"\n'
        f"{extra}"
        f'exec "$dir/lintro" {_WAIT_FOR_STDIN}\n'
    )


def _run_deleted(*, extra: str = "") -> str:
    """Shell body whose program runs from a payload file already deleted.

    ``/proc`` still points the process into the payload directory, so the
    gate finds the directory, but the file is no longer there to scan.

    Args:
        extra: Commands run after the program is unpacked, before it starts.

    Returns:
        The shell commands.
    """
    return (
        'dir="$TMPDIR/onefile_test"\n'
        'mkdir -p "$dir"\n'
        f'cp "{_bash()}" "$dir/lintro"\n'
        f"{extra}"
        'exec 3<"$dir/lintro"\n'
        'rm "$dir/lintro"\n'
        f"exec /proc/self/fd/3 {_WAIT_FOR_STDIN}\n"
    )


def _payload_pids(payload: Path) -> list[int]:
    """List the processes whose executable lives in ``payload``.

    Args:
        payload: An unpacked payload directory.

    Returns:
        Their process ids.
    """
    pids = []
    for exe_link in Path("/proc").glob("[0-9]*/exe"):
        try:
            target = Path(os.readlink(exe_link))
        except OSError:
            continue
        if target.is_relative_to(payload):
            pids.append(int(exe_link.parent.name))
    return pids


def _kill_and_wait_for_zombie(pid: int) -> None:
    """Kill a child process and wait until it has exited (but is not reaped).

    Args:
        pid: The process to kill.

    Raises:
        AssertionError: If the process is still running after ten seconds.
    """
    os.kill(pid, signal.SIGKILL)
    stat = Path(f"/proc/{pid}/stat")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
        if state == "Z":
            return
        time.sleep(0.02)
    raise AssertionError(f"process {pid} did not exit after SIGKILL")


@_NEEDS_PROC
def test_unpacked_payload_fails_when_a_file_vanishes_during_the_scan(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """A payload file deleted mid-scan makes the scan incomplete, not clean.

    This is the partial scan a review turned into exit 0 by deleting the one
    ELF file that needed GLIBC_2.38.
    """
    extra = f'cp "{_bash()}" "$dir/libneeds238.so"\n'
    launcher = _shell_launcher(tmp_path, _unpack_and_run(extra=extra))

    with (
        pytest.raises(
            floor.FloorError,
            match="vanished during the scan.*libneeds238.so",
        ),
        floor.unpacked_payload(launcher, timeout=30, grace=5) as payload,
    ):
        (payload / "libneeds238.so").unlink()


@_NEEDS_PROC
def test_unpacked_payload_fails_when_the_binary_exits_during_the_scan(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """The program must still be running when the scan ends.

    A real launcher deletes the payload when the program exits, so a scan
    that overlapped the exit may have skipped files.
    """
    launcher = _shell_launcher(tmp_path, _unpack_and_run())

    with (
        pytest.raises(floor.FloorError, match="exited -9 during the scan"),
        floor.unpacked_payload(launcher, timeout=30, grace=5) as payload,
    ):
        (pid,) = _payload_pids(payload)
        _kill_and_wait_for_zombie(pid)


@_NEEDS_PROC
def test_unpacked_payload_fails_when_no_payload_appears(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """A binary that keeps running without unpacking anything times out."""
    launcher = _shell_launcher(tmp_path, f'exec "{_bash()}" {_WAIT_FOR_STDIN}\n')

    with (
        pytest.raises(
            floor.FloorError,
            match="no process ran from an unpacked payload",
        ),
        floor.unpacked_payload(launcher, timeout=0.5, grace=5),
    ):
        pass


@_NEEDS_PROC
def test_unpacked_payload_fails_when_the_payload_holds_no_files(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """A payload directory found empty is not a pass: nothing was there."""
    launcher = _shell_launcher(tmp_path, _run_deleted())

    with (
        pytest.raises(floor.FloorError, match="holds no files"),
        floor.unpacked_payload(launcher, timeout=30, grace=5),
    ):
        pass


@pytest.fixture
def workflow_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[str], Path]:
    """Set up the release job's view: its argv and its working directory.

    The binary sits at the relative path the ``Check glibc floor`` step
    passes, under a stand-in checkout that becomes the working directory, as
    the workflow's steps run from the checkout root. The binary is a copy of
    bash (a real ELF executable), so ``<binary> mcp ...`` runs the ``mcp``
    script the test puts first on ``PATH``.

    Args:
        tmp_path: Stand-in checkout root.
        monkeypatch: Changes the working directory and ``PATH``.

    Returns:
        The step's arguments after ``glibc_floor.py``, and the directory
        first on ``PATH`` where the test writes its ``mcp`` script.
    """
    workflow = yaml.safe_load(_BUILD_BINARIES.read_text(encoding="utf-8"))
    caller = next(
        step
        for step in workflow["jobs"]["build-linux"]["steps"]
        if step.get("name") == "Check glibc floor"
    )
    # #3071: the step runs the shared glibc-floor action, which hands the
    # caller's binary to the script through env.
    action = yaml.safe_load(
        (_REPO_ROOT / caller["uses"] / "action.yml").read_text(encoding="utf-8"),
    )
    (step,) = action["runs"]["steps"]
    caller_binary = caller["with"]["binary"]
    assert_that(caller_binary).is_equal_to(
        "dist/nuitka/lintro-linux-${{ matrix.arch }}",
    )
    assert_that(step["env"]["BINARY"]).is_equal_to("${{ inputs.binary }}")
    argv = shlex.split(
        step["run"].replace(
            "$BINARY",
            caller_binary.replace("${{ matrix.arch }}", "x64"),
        ),
    )
    assert_that(argv[:3]).is_equal_to(
        ["python3", "scripts/build/glibc_floor.py", "check"],
    )
    binary = tmp_path / argv[3]
    binary.parent.mkdir(parents=True)
    shutil.copy2(_bash(), binary)
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{stub_bin}{os.pathsep}{os.environ['PATH']}")
    return argv[2:], stub_bin


def _write_mcp_script(stub_bin: Path, body: str) -> None:
    """Write the ``mcp`` script the bash stand-in launcher runs.

    Args:
        stub_bin: Directory first on ``PATH``.
        body: Shell commands; ``$TMPDIR`` is the gate's private temp root.
    """
    script = stub_bin / "mcp"
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)


@_NEEDS_PROC
def test_check_gates_the_binary_the_workflow_names_from_its_directory(
    floor: ModuleType,
    workflow_checkout: tuple[list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The relative path the release job passes reaches the launcher.

    The gate runs the binary from a scratch working directory, so a path
    left relative to the checkout was not found ([Errno 2]) on every run.
    """
    args, stub_bin = workflow_checkout
    _write_mcp_script(stub_bin, _unpack_and_run())
    monkeypatch.setattr(floor, "CEILINGS", _OPEN_CEILINGS)

    exit_code = floor.main(args)

    output = capsys.readouterr().out
    assert_that(output).does_not_contain("No such file")
    assert_that(output).contains("launcher: 1 ELF file(s)", "payload: 1 ELF file(s)")
    assert_that(exit_code).is_equal_to(0)


@_NEEDS_PROC
def test_check_fails_when_the_payload_holds_no_elf_file(
    floor: ModuleType,
    workflow_checkout: tuple[list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A payload with no ELF file left to read fails, even with a clean launcher."""
    args, stub_bin = workflow_checkout
    extra = 'echo "not an ELF file" >"$dir/notes.txt"\n'
    _write_mcp_script(stub_bin, _run_deleted(extra=extra))
    monkeypatch.setattr(floor, "CEILINGS", _OPEN_CEILINGS)

    exit_code = floor.main(args)

    output = capsys.readouterr().out
    assert_that(output).contains(
        "payload: 0 ELF file(s)",
        "FAIL payload: no ELF file found",
    )
    assert_that(exit_code).is_equal_to(1)


@_NEEDS_PROC
def test_check_prints_the_launcher_verdict_before_starting_it(
    floor: ModuleType,
    workflow_checkout: tuple[list[str], Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A launcher that cannot start still shows what it requires.

    On a host whose glibc is too old the loader refuses the launcher; the
    log must already name the symbol versions it needs.
    """
    args, stub_bin = workflow_checkout
    _write_mcp_script(stub_bin, "echo 'version GLIBC_2.38 not found' >&2\nexit 1\n")

    exit_code = floor.main(args)

    output = capsys.readouterr().out
    assert_that(exit_code).is_equal_to(1)
    assert_that(output).contains("launcher: 1 ELF file(s)", "  max GLIBC_")
    assert_that(output.index("  max GLIBC_")).is_less_than(
        output.index("FAIL: binary exited 1 before unpacking"),
    )


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["show", "glibc"], "2.28"),
        (["show", "builder-python"], "/opt/python/cp315-cp315/bin/python"),
        (["show", "builder-image", "--arch", "arm64"], "manylinux_2_28_aarch64:"),
        (["show", "floor-image"], "almalinux:8"),
    ],
    ids=["glibc", "builder-python", "builder-image", "floor-image"],
)
def test_show_prints_the_stated_values(
    floor: ModuleType,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    expected: str,
) -> None:
    """The shell scripts read every value through ``show``."""
    exit_code = floor.main(argv)

    assert_that(exit_code).is_equal_to(0)
    assert_that(capsys.readouterr().out).contains(expected)


def test_show_builder_image_requires_an_arch(
    floor: ModuleType,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Without --arch there is no single builder image to name."""
    exit_code = floor.main(["show", "builder-image"])

    assert_that(exit_code).is_equal_to(1)
    assert_that(capsys.readouterr().out).contains("needs --arch")


def test_images_are_digest_pinned_and_match_the_floor(floor: ModuleType) -> None:
    """Builder tags carry the floor; every image is pinned by digest."""
    manylinux = "manylinux_" + floor.GLIBC_FLOOR.replace(".", "_")
    digest = re.compile(r"@sha256:[0-9a-f]{64}$")

    assert_that(floor.BUILDER_IMAGES).contains_only("x64", "arm64")
    assert_that(floor.BUILDER_IMAGES["x64"]).contains(f"/{manylinux}_x86_64:")
    assert_that(floor.BUILDER_IMAGES["arm64"]).contains(f"/{manylinux}_aarch64:")
    for image in [*floor.BUILDER_IMAGES.values(), floor.FLOOR_IMAGE]:
        assert_that(digest.search(image)).described_as(image).is_not_none()


def test_docs_state_the_same_floor(floor: ModuleType) -> None:
    """README and install docs state the floor glibc_floor.py enforces."""
    for doc in _FLOOR_DOCS:
        text = doc.read_text(encoding="utf-8")
        stated = re.findall(r"glibc\W{0,2}(\d+\.\d+)", text)
        assert_that(stated).described_as(str(doc)).is_not_empty()
        assert_that(set(stated)).described_as(str(doc)).is_equal_to(
            {floor.GLIBC_FLOOR},
        )


def test_floor_readers_do_not_restate_the_floor(floor: ModuleType) -> None:
    """The scripts and workflow read the floor and images, never copy them."""
    for reader in _FLOOR_READERS:
        text = reader.read_text(encoding="utf-8")
        for literal in (
            floor.FLOOR_IMAGE,
            *floor.BUILDER_IMAGES.values(),
            floor.BUILDER_PYTHON,
            "sha256:" + floor.FLOOR_IMAGE.rsplit(":", 1)[-1],
        ):
            assert_that(text).described_as(str(reader)).does_not_contain(literal)
