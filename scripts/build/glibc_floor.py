#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""The glibc floor of the Linux release binaries, and the gate that holds it (#3622).

This module is the one place the floor is stated. The release workflow reads
the builder images, the builder Python and the floor-distro image from it
(``show``), the gate below enforces its ceilings, the floor-distro smoke test
runs on the image it names, and ``tests/scripts/test_glibc_floor.py`` fails
when the README or the install docs state a different glibc version.

The binaries are built in a manylinux_2_28 container, so everything Nuitka
links or bundles was built against glibc 2.28. The gate proves that on the
shipped bytes: it reads the ELF version requirements (``DT_VERNEED``, the
list the dynamic loader checks at start-up) of the onefile launcher and of
every ELF file in its payload, and fails when any of them needs a ``GLIBC``,
``GLIBCXX`` or ``CXXABI`` symbol version above the ceiling for that family.
``GLIBCXX`` and ``CXXABI`` have ceilings of their own: libstdc++ is versioned
apart from glibc, and the floor distro's libstdc++ (GCC 8 on AlmaLinux 8)
caps them.

The payload of a Nuitka onefile binary is embedded in the launcher and only
exists as files once the launcher unpacks it at start-up, into a fresh
directory under ``$TMPDIR`` that it deletes again on exit. ``check`` therefore
starts the binary as ``lintro mcp`` (which waits on stdin) with ``TMPDIR``
pointing at a directory of its own, waits until a process is running from
inside that directory (the launcher starts the program only after the whole
payload is written), scans the unpacked tree, and then closes stdin. The
scan only counts if the program was still running when it finished and no
file seen before it had gone: the launcher deletes the payload when the
program exits, and a scan overlapping that would pass on part of it. That
works the same on a fresh build and on a release asset reused by a rerun,
and needs nothing beyond the standard library and ``/proc``. The launcher's
own verdict is printed before the binary is started.

Stdlib only: it runs on the release runner's ``python3``, outside any lintro
environment.

Usage:
    python3 scripts/build/glibc_floor.py check <onefile-binary>
    python3 scripts/build/glibc_floor.py scan <file-or-directory>...
    python3 scripts/build/glibc_floor.py show glibc|floor-image|builder-python
    python3 scripts/build/glibc_floor.py show builder-image --arch x64|arm64
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import struct
import subprocess  # nosec B404 - the binary under test is spawned with shell=False
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

#: The oldest glibc the Linux binaries run on. RHEL/AlmaLinux 8 ship it.
GLIBC_FLOOR = "2.28"

#: Highest symbol version each family may require. GLIBCXX and CXXABI are the
#: newest versions the floor distro's libstdc++ (GCC 8.5, libstdc++.so.6.0.25)
#: defines, which is also what the manylinux_2_28 policy allows.
CEILINGS: dict[str, str] = {
    "GLIBC": GLIBC_FLOOR,
    "GLIBCXX": "3.4.25",
    "CXXABI": "1.3.11",
}

#: Build containers, one per release architecture. The manylinux tag must
#: match GLIBC_FLOOR; tests/scripts/test_glibc_floor.py asserts it. Renovate
#: bumps the tag and digest together (customManager in renovate.json).
BUILDER_IMAGES: dict[str, str] = {
    "x64": (
        "quay.io/pypa/manylinux_2_28_x86_64:2026.12.09-1"
        "@sha256:0f9ea13290d1f6b5c77cffbade29e127b0b1905a240afa4d79a18f5276c1a08d"
    ),
    "arm64": (
        "quay.io/pypa/manylinux_2_28_aarch64:2026.12.09-1"
        "@sha256:dfe4867a17a887bb249f5a293a001e063c4a2a28b063b1a3a6d72f479cada460"
    ),
}

#: The interpreter inside the builder image the binary embeds.
BUILDER_PYTHON = "/opt/python/cp315-cp315/bin/python"

#: A distribution whose glibc is exactly the floor; the smoke test runs the
#: built binary on it. Multi-arch index digest, so both legs pull the same pin.
#: AlmaLinux's own quay.io repository, so the job pulls from quay.io alone,
#: like the builder images, and needs no Docker Hub hosts.
FLOOR_IMAGE = (
    "quay.io/almalinuxorg/almalinux:8.10"
    "@sha256:e85b75cd6ce05cd1e7616d4b2590077e0acc395e7ee73a9f887b17d1591b6ef3"
)

#: Symbol-version families the gate checks, e.g. ``GLIBC_2.28``.
_VERSION_NAME_RE = re.compile(r"^(?P<family>GLIBC|GLIBCXX|CXXABI)_(?P<version>\d+(?:\.\d+)*)$")

_ELF_MAGIC = b"\x7fELF"
_PT_LOAD = 1
_PT_DYNAMIC = 2
_DT_NULL = 0
_DT_STRTAB = 5
_DT_VERNEED = 0x6FFFFFFE
_DT_VERNEEDNUM = 0x6FFFFFFF

#: How long ``check`` waits for the launcher to unpack its payload. A cold
#: onefile start on a release runner takes a few seconds; this is generous.
UNPACK_TIMEOUT_SECONDS = 120

#: How long the binary gets to exit after stdin closes before it is killed.
EXIT_GRACE_SECONDS = 15


class FloorError(Exception):
    """The gate could not produce a verdict (not an ELF, no payload, ...)."""


@dataclass(frozen=True)
class ElfLayout:
    """Field layout of one ELF class (32-bit or 64-bit)."""

    phoff: str
    phoff_at: int
    phentsize_at: int
    phnum_at: int
    phdr: str
    phdr_fields: tuple[str, ...]
    dyn: str


_LAYOUTS = {
    1: ElfLayout(
        phoff="I",
        phoff_at=0x1C,
        phentsize_at=0x2A,
        phnum_at=0x2C,
        phdr="IIIIIIII",
        phdr_fields=("type", "offset", "vaddr", "paddr", "filesz", "memsz", "flags", "align"),
        dyn="iI",
    ),
    2: ElfLayout(
        phoff="Q",
        phoff_at=0x20,
        phentsize_at=0x36,
        phnum_at=0x38,
        phdr="IIQQQQQQ",
        phdr_fields=("type", "flags", "offset", "vaddr", "paddr", "filesz", "memsz", "align"),
        dyn="qQ",
    ),
}


@dataclass(frozen=True)
class Requirement:
    """One symbol version a file needs from a shared library."""

    path: str
    library: str
    name: str


@dataclass(frozen=True)
class ScanResult:
    """What a scan found: how many ELF files, and everything they require."""

    elf_files: int
    requirements: tuple[Requirement, ...]


def parse_version(text: str) -> tuple[int, ...]:
    """Turn a dotted version into a comparable tuple.

    Args:
        text: Dotted version such as ``2.28``.

    Returns:
        The version as a tuple of integers.
    """
    return tuple(int(part) for part in text.split("."))


def _program_headers(
    data: bytes,
    *,
    endian: str,
    layout: ElfLayout,
) -> list[dict[str, int]]:
    """Read the program header table.

    Args:
        data: Whole ELF file.
        endian: ``<`` or ``>``.
        layout: Field layout for the file's ELF class.

    Returns:
        One mapping of field name to value per program header.
    """
    (phoff,) = struct.unpack_from(endian + layout.phoff, data, layout.phoff_at)
    (phentsize,) = struct.unpack_from(endian + "H", data, layout.phentsize_at)
    (phnum,) = struct.unpack_from(endian + "H", data, layout.phnum_at)
    headers = []
    for index in range(phnum):
        values = struct.unpack_from(endian + layout.phdr, data, phoff + index * phentsize)
        headers.append(dict(zip(layout.phdr_fields, values, strict=True)))
    return headers


def _file_offset(address: int, loads: list[dict[str, int]]) -> int:
    """Map a virtual address to a file offset through the PT_LOAD segments.

    Args:
        address: Virtual address from the dynamic section.
        loads: The file's PT_LOAD program headers.

    Returns:
        The file offset the address is stored at.

    Raises:
        FloorError: If no segment maps the address.
    """
    for load in loads:
        if load["vaddr"] <= address < load["vaddr"] + load["filesz"]:
            return load["offset"] + address - load["vaddr"]
    raise FloorError(f"address {address:#x} is not in any PT_LOAD segment")


def _dynamic_entries(
    data: bytes,
    *,
    endian: str,
    layout: ElfLayout,
    dynamic: dict[str, int],
) -> dict[int, int]:
    """Read the dynamic section up to DT_NULL.

    Args:
        data: Whole ELF file.
        endian: ``<`` or ``>``.
        layout: Field layout for the file's ELF class.
        dynamic: The PT_DYNAMIC program header.

    Returns:
        Mapping of tag to value (the first entry wins for repeated tags).
    """
    entry = struct.Struct(endian + layout.dyn)
    entries: dict[int, int] = {}
    end = dynamic["offset"] + dynamic["filesz"]
    for offset in range(dynamic["offset"], end - entry.size + 1, entry.size):
        tag, value = entry.unpack_from(data, offset)
        if tag == _DT_NULL:
            break
        entries.setdefault(tag, value)
    return entries


def _c_string(data: bytes, offset: int) -> str:
    """Read a NUL-terminated string.

    Args:
        data: Whole ELF file.
        offset: Where the string starts.

    Returns:
        The decoded string.

    Raises:
        FloorError: If the string runs off the end of the file.
    """
    end = data.find(b"\0", offset)
    if offset >= len(data) or end < 0:
        raise FloorError(f"string at {offset:#x} is not terminated")
    return data[offset:end].decode("utf-8", errors="replace")


def _walk_verneed(
    data: bytes,
    *,
    endian: str,
    start: int,
    count: int,
    strtab: int,
) -> list[tuple[str, str]]:
    """Walk the Verneed/Vernaux chains.

    Args:
        data: Whole ELF file.
        endian: ``<`` or ``>``.
        start: File offset of the first Verneed entry.
        count: DT_VERNEEDNUM.
        strtab: File offset of the dynamic string table.

    Returns:
        ``(library, version name)`` pairs, e.g. ``("libc.so.6", "GLIBC_2.28")``.
    """
    pairs: list[tuple[str, str]] = []
    need = start
    for _ in range(count):
        _, aux_count, file_name, aux, next_need = struct.unpack_from(endian + "HHIII", data, need)
        library = _c_string(data, strtab + file_name)
        vernaux = need + aux
        for _ in range(aux_count):
            _, _, _, name, next_aux = struct.unpack_from(endian + "IHHII", data, vernaux)
            pairs.append((library, _c_string(data, strtab + name)))
            if not next_aux:
                break
            vernaux += next_aux
        if not next_need:
            break
        need += next_need
    return pairs


def version_requirements(data: bytes) -> list[tuple[str, str]]:
    """List the symbol versions an ELF file needs, as the dynamic loader sees them.

    Args:
        data: Whole ELF file.

    Returns:
        ``(library, version name)`` pairs; empty for a file with no dynamic
        section or no version requirements (a static binary, an object file).

    Raises:
        FloorError: If ``data`` is not a well-formed ELF file.
    """
    if not data.startswith(_ELF_MAGIC) or len(data) < 0x40:
        raise FloorError("not an ELF file")
    layout = _LAYOUTS.get(data[4])
    endian = {1: "<", 2: ">"}.get(data[5])
    if layout is None or endian is None:
        raise FloorError(f"unsupported ELF class/data bytes {data[4]}/{data[5]}")
    try:
        headers = _program_headers(data, endian=endian, layout=layout)
        dynamic = next((h for h in headers if h["type"] == _PT_DYNAMIC), None)
        if dynamic is None:
            return []
        entries = _dynamic_entries(data, endian=endian, layout=layout, dynamic=dynamic)
        if _DT_VERNEED not in entries or _DT_STRTAB not in entries:
            return []
        loads = [h for h in headers if h["type"] == _PT_LOAD]
        return _walk_verneed(
            data,
            endian=endian,
            start=_file_offset(entries[_DT_VERNEED], loads),
            count=entries.get(_DT_VERNEEDNUM, 0),
            strtab=_file_offset(entries[_DT_STRTAB], loads),
        )
    except struct.error as exc:
        raise FloorError(f"truncated ELF file: {exc}") from exc


def _is_elf(path: Path) -> bool:
    """Tell whether a regular file starts with the ELF magic.

    Args:
        path: File to test.

    Returns:
        True for an ELF file.
    """
    with path.open("rb") as handle:
        return handle.read(len(_ELF_MAGIC)) == _ELF_MAGIC


def _candidate_files(root: Path) -> Iterator[Path]:
    """Yield the regular files under ``root`` (or ``root`` itself).

    Inside a directory, symlinks are skipped: their targets are scanned under
    their own name. A root given by name is followed even when it is a link.

    Args:
        root: File or directory.

    Yields:
        Regular files, in a stable order.
    """
    if root.is_file():
        yield root
        return
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            yield path


def scan(roots: Iterable[Path], *, label_root: Path | None = None) -> ScanResult:
    """Collect the version requirements of every ELF file under ``roots``.

    Args:
        roots: Files or directories to scan.
        label_root: When given, paths in the result are reported relative to it.

    Returns:
        How many ELF files were read and what they require.

    Raises:
        FloorError: If an ELF file cannot be parsed.
    """
    elf_files = 0
    requirements: list[Requirement] = []
    for root in roots:
        for path in _candidate_files(root):
            if not _is_elf(path):
                continue
            elf_files += 1
            label = str(path.relative_to(label_root)) if label_root else str(path)
            try:
                pairs = version_requirements(path.read_bytes())
            except FloorError as exc:
                raise FloorError(f"{label}: {exc}") from exc
            requirements.extend(Requirement(label, lib, name) for lib, name in pairs)
    return ScanResult(elf_files=elf_files, requirements=tuple(requirements))


def highest_by_family(
    requirements: Iterable[Requirement],
) -> dict[str, tuple[tuple[int, ...], Requirement]]:
    """Find the highest required version of each checked family.

    Args:
        requirements: Requirements from :func:`scan`.

    Returns:
        Family name mapped to its highest version and the requirement naming it.
    """
    highest: dict[str, tuple[tuple[int, ...], Requirement]] = {}
    for requirement in requirements:
        match = _VERSION_NAME_RE.match(requirement.name)
        if match is None:
            continue
        family = match.group("family")
        version = parse_version(match.group("version"))
        if family not in highest or version > highest[family][0]:
            highest[family] = (version, requirement)
    return highest


def violations(
    requirements: Iterable[Requirement],
    ceilings: dict[str, str] | None = None,
) -> list[Requirement]:
    """List the requirements above their family's ceiling.

    Args:
        requirements: Requirements from :func:`scan`.
        ceilings: Family to highest allowed version; defaults to CEILINGS.

    Returns:
        Every offending requirement, in scan order.
    """
    limits = {
        family: parse_version(version) for family, version in (ceilings or CEILINGS).items()
    }
    found = []
    for requirement in requirements:
        match = _VERSION_NAME_RE.match(requirement.name)
        if match is None or match.group("family") not in limits:
            continue
        if parse_version(match.group("version")) > limits[match.group("family")]:
            found.append(requirement)
    return found


def _report_header() -> None:
    """Print the floor and the ceilings the verdict is measured against."""
    ceilings = ", ".join(f"{family}_{version}" for family, version in CEILINGS.items())
    print(f"glibc floor {GLIBC_FLOOR}; ceilings: {ceilings}")


def _report_part(part: str, result: ScanResult) -> int:
    """Print the verdict for one scanned part.

    Args:
        part: Part name (``launcher``, ``payload``, a path).
        result: Its scan.

    Returns:
        ``0`` when the part has ELF files and none exceeds a ceiling.
    """
    status = 0
    print(f"{part}: {result.elf_files} ELF file(s)")
    if result.elf_files == 0:
        print(f"FAIL {part}: no ELF file found, nothing was checked")
        status = 1
    for family, (version, owner) in sorted(highest_by_family(result.requirements).items()):
        dotted = ".".join(str(piece) for piece in version)
        print(f"  max {family}_{dotted} (from {owner.path} via {owner.library})")
    for bad in violations(result.requirements):
        print(f"FAIL {part}: {bad.path} needs {bad.name} from {bad.library}")
        status = 1
    return status


def _report_verdict(status: int) -> None:
    """Print the overall verdict line.

    Args:
        status: Combined status of every part.
    """
    print("OK: within the glibc floor" if status == 0 else "FAIL: above the glibc floor")


def report(results: dict[str, ScanResult]) -> int:
    """Print the verdict for each scanned part and return the exit code.

    Args:
        results: Part name (``launcher``, ``payload``, a path) to its scan.

    Returns:
        ``0`` when every part has ELF files and none exceeds a ceiling.
    """
    _report_header()
    status = 0
    for part, result in results.items():
        status |= _report_part(part, result)
    _report_verdict(status)
    return status


def find_running_payload(temp_root: Path, *, proc_root: Path = Path("/proc")) -> Path | None:
    """Find the payload directory a running onefile binary unpacked.

    Args:
        temp_root: The ``TMPDIR`` the binary was started with.
        proc_root: The procfs mount; a parameter so tests can fake it.

    Returns:
        The top-level directory under ``temp_root`` that a running process's
        executable lives in, or None while no such process exists.
    """
    root = temp_root.resolve()
    try:
        entries = sorted(proc_root.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        # Read the link itself. Globbing for it would follow it on some
        # Python versions and skip a link whose target is gone.
        try:
            target = Path(os.readlink(entry / "exe"))
        except OSError:
            continue
        if target.is_relative_to(root) and target != root:
            return root / target.relative_to(root).parts[0]
    return None


def _wait_for_payload(
    child: subprocess.Popen[bytes],
    temp_root: Path,
    *,
    timeout: float,
) -> Path:
    """Poll until the launcher has started the program from its payload.

    Args:
        child: The running binary.
        temp_root: The ``TMPDIR`` it was started with.
        timeout: Seconds to wait.

    Returns:
        The unpacked payload directory.

    Raises:
        FloorError: If the binary exits first or the timeout passes.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = find_running_payload(temp_root)
        if payload is not None:
            return payload
        if child.poll() is not None:
            raise FloorError(f"binary exited {child.returncode} before unpacking its payload")
        time.sleep(0.2)
    raise FloorError(f"no process ran from an unpacked payload within {timeout:.0f}s")


def _stderr_tail(stderr_log: Path) -> str:
    """Return the end of the binary's stderr, for an error message.

    Args:
        stderr_log: File the binary's stderr goes to.

    Returns:
        The last 2000 characters, quoted.
    """
    return repr(stderr_log.read_text(encoding="utf-8", errors="replace")[-2000:])


def _confirm_scan_complete(
    child: subprocess.Popen[bytes],
    *,
    payload_dir: Path,
    files: tuple[Path, ...],
) -> None:
    """Prove the payload stayed on disk for the whole scan.

    The launcher deletes the payload when the program exits. A scan that
    overlapped that exit skipped whatever had already gone and would pass on
    part of the payload, so the program must still be running afterwards and
    every file seen before the scan must still be there.

    Args:
        child: The running binary.
        payload_dir: The unpacked payload directory.
        files: The payload's regular files, listed before the scan.

    Raises:
        FloorError: If the binary exited or a file vanished during the scan.
    """
    if child.poll() is not None:
        raise FloorError(
            f"binary exited {child.returncode} during the scan; the payload may "
            "have been deleted under it, so the scan is incomplete",
        )
    gone = [path for path in files if not path.is_file()]
    if gone:
        raise FloorError(
            f"{len(gone)} payload file(s) vanished during the scan, so it is "
            f"incomplete; first: {gone[0].relative_to(payload_dir)}",
        )


@contextlib.contextmanager
def unpacked_payload(
    binary: Path,
    *,
    timeout: float = UNPACK_TIMEOUT_SECONDS,
    grace: float = EXIT_GRACE_SECONDS,
) -> Iterator[Path]:
    """Run a onefile binary and yield its payload directory while it runs.

    When the ``with`` body finishes without an error, the binary must still
    be running and every payload file seen when the payload was found must
    still exist; otherwise the body's scan may have missed files.

    Args:
        binary: The onefile binary.
        timeout: Seconds to wait for the payload to appear.
        grace: Seconds the binary gets to exit after stdin closes.

    Yields:
        The directory the binary unpacked its payload into.

    Raises:
        FloorError: If no payload appears, it holds no files, or it did not
            stay intact until the body finished.
    """
    binary = binary.absolute()
    with tempfile.TemporaryDirectory(prefix="lintro-glibc-floor-") as scratch:
        temp_root = Path(scratch) / "tmp"
        workspace = Path(scratch) / "workspace"
        temp_root.mkdir()
        workspace.mkdir()
        env = {**os.environ, "TMPDIR": str(temp_root), "LINTRO_GLOBAL_CONFIG": "off"}
        stderr_log = Path(scratch) / "stderr.log"
        with stderr_log.open("wb") as stderr:
            # cwd is the scratch workspace, so the binary path must not be
            # relative to the caller's directory (the release job passes one).
            child = subprocess.Popen(  # nosec B603 - fixed argv, shell=False
                [str(binary), "mcp", "--workspace", str(workspace)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
                cwd=workspace,
                env=env,
            )
            try:
                try:
                    payload_dir = _wait_for_payload(child, temp_root, timeout=timeout)
                    files = tuple(_candidate_files(payload_dir))
                    if not files:
                        raise FloorError(f"payload directory {payload_dir.name} holds no files")
                except FloorError as exc:
                    raise FloorError(f"{exc}; stderr: {_stderr_tail(stderr_log)}") from exc
                yield payload_dir
                try:
                    _confirm_scan_complete(child, payload_dir=payload_dir, files=files)
                except FloorError as exc:
                    raise FloorError(f"{exc}; stderr: {_stderr_tail(stderr_log)}") from exc
            finally:
                _stop(child, grace=grace)


def _stop(child: subprocess.Popen[bytes], *, grace: float) -> None:
    """Close stdin and reap the binary, killing it if it does not exit.

    Args:
        child: The running binary.
        grace: Seconds to wait before terminating it.
    """
    if child.stdin is not None:
        with contextlib.suppress(OSError):
            child.stdin.close()
    try:
        child.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def check_binary(binary: Path) -> int:
    """Gate a onefile binary: its launcher and every ELF file in its payload.

    The launcher's verdict is printed before the binary is started, so a
    launcher that cannot start on the host still shows which symbol version
    is the cause.

    Args:
        binary: The onefile binary, absolute or relative to the current
            directory.

    Returns:
        ``0`` when the launcher and the payload are within every ceiling.

    Raises:
        FloorError: If the binary is missing or not an ELF file.
    """
    binary = binary.absolute()
    if not binary.is_file():
        raise FloorError(f"binary not found: {binary}")
    if not _is_elf(binary):
        raise FloorError(f"not an ELF file: {binary}")
    _report_header()
    status = _report_part("launcher", scan([binary]))
    sys.stdout.flush()
    with unpacked_payload(binary) as payload_dir:
        payload = scan([payload_dir], label_root=payload_dir)
    status |= _report_part("payload", payload)
    _report_verdict(status)
    return status


def show(key: str, *, arch: str | None) -> str:
    """Return one stated value of the floor.

    Args:
        key: ``glibc``, ``floor-image``, ``builder-python`` or ``builder-image``.
        arch: Release architecture, required for ``builder-image``.

    Returns:
        The value.

    Raises:
        FloorError: If ``builder-image`` is asked for without a known arch.
    """
    if key == "builder-image":
        if arch not in BUILDER_IMAGES:
            raise FloorError(f"builder-image needs --arch {'|'.join(BUILDER_IMAGES)}")
        return BUILDER_IMAGES[arch]
    return {"glibc": GLIBC_FLOOR, "floor-image": FLOOR_IMAGE, "builder-python": BUILDER_PYTHON}[
        key
    ]


def _parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="gate a onefile binary and its payload")
    check.add_argument("binary", type=Path)
    scan_cmd = commands.add_parser("scan", help="gate files or directories as they are")
    scan_cmd.add_argument("paths", type=Path, nargs="+")
    show_cmd = commands.add_parser("show", help="print one stated value of the floor")
    show_cmd.add_argument(
        "key",
        choices=("glibc", "floor-image", "builder-python", "builder-image"),
    )
    show_cmd.add_argument("--arch", choices=tuple(BUILDER_IMAGES))
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the command line.

    Args:
        argv: Arguments; defaults to ``sys.argv[1:]``.

    Returns:
        ``0`` on success, ``1`` on a failed gate or error.
    """
    args = _parser().parse_args(argv)
    try:
        if args.command == "show":
            print(show(args.key, arch=args.arch))
            return 0
        if args.command == "scan":
            return report({str(path): scan([path]) for path in args.paths})
        return check_binary(args.binary)
    except (FloorError, OSError) as exc:
        print(f"FAIL: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
