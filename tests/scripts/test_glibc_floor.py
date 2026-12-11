"""Tests for the Linux binary's glibc floor and its gate (#3622)."""

from __future__ import annotations

import importlib.util
import re
import shutil
import struct
import sys
from pathlib import Path
from types import ModuleType

import pytest
from assertpy import assert_that

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "build" / "glibc_floor.py"

# Where the floor is documented for users; each must state the same version.
_FLOOR_DOCS = (
    _REPO_ROOT / "README.md",
    _REPO_ROOT / "docs" / "getting-started.md",
)

# Scripts that must read the floor from glibc_floor.py instead of restating it.
_FLOOR_READERS = (
    _REPO_ROOT / "scripts" / "build" / "build_linux_in_manylinux.sh",
    _REPO_ROOT / "scripts" / "build" / "smoke_floor_distro.sh",
    _REPO_ROOT / ".github" / "workflows" / "build-binaries.yml",
)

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


@pytest.mark.skipif(not Path("/proc/self/exe").exists(), reason="needs Linux /proc")
def test_unpacked_payload_yields_the_running_program_directory(
    floor: ModuleType,
    tmp_path: Path,
) -> None:
    """A launcher that unpacks into $TMPDIR and starts from there is found."""
    sleep = shutil.which("sleep")
    assert sleep is not None
    launcher = tmp_path / "launcher"
    launcher.write_text(
        "#!/bin/sh\n"
        'dir="$TMPDIR/onefile_test"\n'
        'mkdir -p "$dir"\n'
        f'cp "{sleep}" "$dir/lintro"\n'
        'exec "$dir/lintro" 60\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)

    with floor.unpacked_payload(launcher, timeout=30, grace=0.1) as payload:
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
