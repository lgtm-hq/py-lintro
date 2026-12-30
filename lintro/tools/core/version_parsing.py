"""Version parsing utilities for tool version checking and validation."""

import json
import re
import shutil
import subprocess  # nosec B404 - used safely with shell disabled
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from loguru import logger
from packaging.version import InvalidVersion, Version

from lintro.enums.probe_failure import ProbeFailure
from lintro.enums.tool_name import ToolName, normalize_tool_name
from lintro.tools.core.manifest_models import KnownBadVersion
from lintro.tools.core.npm_package_version import (
    locate_executable,
    package_json_source,
    resolve_npm_package_version,
)

# Import actual implementations from version_checking with aliases
# to avoid name conflicts
from lintro.tools.core.update_channels import (
    VersionAdvisory,
    resolve_channel_binary_path,
)
from lintro.tools.core.version_checking import (
    build_outdated_version_advisory,
    get_version_check_timeout,
    version_probe_answered,
    version_probe_retry_timeout,
)
from lintro.tools.core.version_checking import (
    get_install_hints as _get_install_hints_impl,
)
from lintro.tools.core.version_checking import (
    get_minimum_versions as _get_minimum_versions_impl,
)
from lintro.utils.env import get_subprocess_env
from lintro.utils.npx_call import (
    child_timeout,
    npx_child_env,
    npx_shell_safe_command,
)
from lintro.utils.npx_integrity import NpxExit
from lintro.utils.tool_snapshots import known_bad_install_hint

# Sentinel value for unknown/unspecified version requirements
VERSION_UNKNOWN: str = "unknown"

#: A pre-release suffix in the forms tools print (#3566): semver style
#: (``-rc.1``, ``-rc1``, ``-beta.2``, ``-alpha``, ``-dev``) or PEP 440 style
#: (``rc1``, ``a1``, ``b2``, ``.dev0``). Extraction keeps only these, and
#: :func:`parse_version` accepts a hyphen only in front of one of them, so a
#: suffix extraction keeps is always one the parser can order. Every form is
#: one the PEP 440 normaliser in ``packaging`` reads (``-rc.1`` is ``rc1``,
#: ``-alpha`` is ``a0``, ``-preview`` and ``-pre`` are ``rc0``, ``-dev`` is
#: ``.dev0``), so the mapping is PEP 440's own. The lookahead stops a word
#: that merely starts with a tag (``-device``, ``-prefix``) from counting as
#: one. A release-channel or build tag such as ``-stable``, ``-nightly`` or
#: ``-5-gabc123`` is not in the list: extraction leaves it out, and
#: :func:`parse_version` refuses it. A pre-release may carry a dev part, as
#: PEP 440 allows (``rc1.dev2``, ``-rc.1.dev2``); it sorts below ``rc1``. The
#: dev part is tried first, so the longest valid suffix is the one kept.
PRERELEASE_SUFFIX_PATTERN: str = (
    r"(?i:(?:[-_.]?(?:alpha|beta|preview|pre|rc)(?:[-_.]?\d+)?|(?:a|b|c)\d+)"
    r"(?:[-_.]?dev(?:[-_.]?\d+)?)?"
    r"|[-_.]?dev(?:[-_.]?\d+)?)(?![A-Za-z0-9])"
)

#: A pre-release tag with a number, right after the text extraction kept.
#: When one is there, the suffix was not one extraction understands in full
#: (``2.7.0.dev1rc1``), and reading the release in front of it would drop the
#: pre-release; the output is reported as having no readable version instead.
_DANGLING_PRERELEASE_RE: re.Pattern[str] = re.compile(
    r"(?i:[-_.]?(?:alpha|beta|preview|pre|rc|dev|a|b|c)[-_.]?\d)",
)

# Common regex pattern for tools that output simple version numbers
# Matches version strings like "1.2.3", "0.14.0", "25.1", "2.7.0-rc.1", etc.
VERSION_NUMBER_PATTERN: str = rf"(\d+(?:\.\d+)*(?:{PRERELEASE_SUFFIX_PATTERN})?)"

#: Release segment only, for tools whose hyphenated tag is not a pre-release.
_RELEASE_ONLY_PATTERN: str = r"(\d+(?:\.\d+)*)"

#: The whole version text :func:`parse_version` accepts with a hyphen in it.
_VERSION_TEXT_RE: re.Pattern[str] = re.compile(
    rf"\d+(?:\.\d+)*(?:{PRERELEASE_SUFFIX_PATTERN})?",
)

#: CSI (``ESC [ ... final``) and OSC (``ESC ] ... BEL`` or ``ESC \``)
#: terminal escape sequences, plus any other two-byte ``ESC x`` escape.
#: Colour codes such as ``ESC[31m`` would otherwise read as version ``31``.
_TERMINAL_ESCAPE_RE: re.Pattern[str] = re.compile(
    "|".join(
        (
            r"\x1b\[[0-?]*[ -/]*[@-~]",
            r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?",
            r"\x1b[@-Z\\-_]",
        ),
    ),
)

#: Tools whose version carries a release-channel tag, not a pre-release:
#: ``rustfmt 1.8.0-beta`` is the rustfmt shipped on the beta toolchain, and
#: the same rustfmt number ships on every channel. Its suffix is left out.
TOOLS_WITH_CHANNEL_SUFFIX: frozenset[ToolName] = frozenset({ToolName.RUSTFMT})

# Tools that use the simple version number pattern
TOOLS_WITH_SIMPLE_VERSION_PATTERN: set[ToolName] = {
    ToolName.ACTIONLINT,
    ToolName.ASTRO_CHECK,
    ToolName.BANDIT,
    ToolName.BUF,
    ToolName.CARGO_AUDIT,
    ToolName.CARGO_DENY,
    ToolName.CHECKOV,
    ToolName.COMMITLINT,
    ToolName.CPPCHECK,
    ToolName.DOTENV_LINTER,
    ToolName.GITLEAKS,
    ToolName.GOLANGCI_LINT,
    ToolName.HADOLINT,
    ToolName.HTML_VALIDATE,
    ToolName.IMPORT_LINTER,
    ToolName.OSV_SCANNER,
    ToolName.OXFMT,
    ToolName.OXLINT,
    ToolName.PIP_AUDIT,
    ToolName.PRETTIER,
    ToolName.PYDOCLINT,
    ToolName.PYLINT,
    ToolName.RUSTC,
    ToolName.RUSTFMT,
    ToolName.SEMGREP,
    ToolName.SHELLCHECK,
    ToolName.SHFMT,
    ToolName.SPECTRAL,
    ToolName.SQLFLUFF,
    ToolName.STYLELINT,
    ToolName.SVELTE_CHECK,
    ToolName.TAPLO,
    ToolName.TRIVY,
    ToolName.TRUFFLEHOG,
    ToolName.TYPOS,
    ToolName.VALE,
    ToolName.VUE_TSC,
}


@lru_cache(maxsize=1)
def _get_minimum_versions_cached() -> dict[str, str]:
    """Get minimum version requirements (cached).

    Returns:
        dict[str, str]: Dictionary mapping tool names to minimum version strings.
    """
    # Call the imported implementation directly to avoid recursion
    return _get_minimum_versions_impl()


@lru_cache(maxsize=1)
def _get_install_hints_cached() -> dict[str, str]:
    """Get installation hints (cached).

    Returns:
        dict[str, str]: Dictionary mapping tool names to installation hint strings.
    """
    # Call the imported implementation directly to avoid recursion
    return _get_install_hints_impl()


def get_minimum_versions() -> dict[str, str]:
    """Get minimum version requirements for all tools.

    Returns:
        dict[str, str]: Dictionary mapping tool names to minimum version strings.
    """
    # Return a copy to avoid sharing mutable state
    return dict(_get_minimum_versions_cached())


def get_install_hints() -> dict[str, str]:
    """Get installation hints for tools that don't meet requirements.

    Returns:
        dict[str, str]: Dictionary mapping tool names to installation hint strings.
    """
    # Return a copy to avoid sharing mutable state
    return dict(_get_install_hints_cached())


class VersionProbeTimeoutError(subprocess.TimeoutExpired):
    """A version probe that timed out on its first attempt and on the retry.

    Subclasses :class:`subprocess.TimeoutExpired` so existing handlers still
    catch it; the message names both budgets so a skip report shows that the
    retry happened.

    Attributes:
        first_timeout: Budget, in seconds, of the first attempt.
        elapsed: Wall-clock seconds spent across both attempts.
    """

    first_timeout: float
    elapsed: float

    def __init__(
        self,
        cmd: Sequence[str],
        first_timeout: float,
        retry_timeout: float,
        *,
        elapsed: float,
    ) -> None:
        """Record the command, both budgets and the time spent probing.

        Args:
            cmd: The version probe argv.
            first_timeout: Budget, in seconds, of the first attempt.
            retry_timeout: Budget, in seconds, of the retry.
            elapsed: Wall-clock seconds spent across both attempts.
        """
        super().__init__(list(cmd), retry_timeout)
        self.first_timeout = first_timeout
        self.elapsed = elapsed

    @property
    def summary(self) -> str:
        """Describe the double timeout without the command line.

        Returns:
            str: For example ``version probe timed out twice (30 s, 60 s)``.
        """
        return (
            "version probe timed out twice "
            f"({self.first_timeout:g} s, {self.timeout:g} s)"
        )

    def __str__(self) -> str:
        """Describe both timed-out attempts.

        Returns:
            str: Message naming the command and both budgets.
        """
        return (
            f"Command '{self.cmd}' timed out after {self.first_timeout:g} seconds "
            f"and again after {self.timeout:g} seconds on retry"
        )


def _run_probe(
    cmd: list[str],
    *,
    timeout: float,
    env: Mapping[str, str] | None,
    cwd: str | Path | None,
) -> subprocess.CompletedProcess[str]:
    """Run one version probe attempt.

    An npx fallback goes through :func:`npx_shell_safe_command`, as every
    other npx spawn does, so its cache is verified before it runs and must
    be unchanged after (#3406); any other command is run as given. An
    ``NpxIntegrityError`` from that check propagates.

    Args:
        cmd: Probe command as an argv list; run with ``shell=False``.
        timeout: Budget, in seconds.
        env: Environment for the subprocess.
        cwd: Working directory for the subprocess.

    Returns:
        subprocess.CompletedProcess[str]: The finished probe.
    """
    npx_exit = NpxExit()
    started = time.monotonic()
    with npx_shell_safe_command(
        cmd,
        timeout=timeout,
        npx_exit=npx_exit,
    ) as spawn_cmd:
        result = subprocess.run(  # nosec B603 - args list, shell=False
            spawn_cmd,
            capture_output=True,
            text=True,
            timeout=child_timeout(cmd, timeout, started),
            env=env,
            cwd=cwd,
        )
        npx_exit.record(result.returncode, result.stderr)
    return result


def _run_probe_with_retry(
    argv: Sequence[str],
    timeout: float,
    *,
    env: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a version probe, retrying once if it times out.

    A cold container can make a tool's first ``--version`` call slow (#3083),
    so a timeout is retried once with the budget from
    :func:`~lintro.tools.core.version_checking.version_probe_retry_timeout`.
    A missing binary (``FileNotFoundError``) propagates without a retry.

    Args:
        argv: Probe command as an argv list; run with ``shell=False``.
        timeout: Budget, in seconds, for the first attempt.
        env: Environment for the subprocess.
        cwd: Working directory for the subprocess.

    Returns:
        subprocess.CompletedProcess[str]: Result of the attempt that finished.

    Raises:
        VersionProbeTimeoutError: When both attempts time out.
    """
    cmd = list(argv)
    started = time.monotonic()
    try:
        return _run_probe(cmd, timeout=timeout, env=env, cwd=cwd)
    except subprocess.TimeoutExpired:
        elapsed = time.monotonic() - started

    retry_timeout = version_probe_retry_timeout(timeout)
    logger.warning(
        f"[VersionCheck] {cmd} timed out after {elapsed:.1f}s "
        f"(budget {timeout:g}s); retrying once with {retry_timeout:g}s",
    )
    try:
        return _run_probe(cmd, timeout=retry_timeout, env=env, cwd=cwd)
    except subprocess.TimeoutExpired as exc:
        raise VersionProbeTimeoutError(
            cmd,
            timeout,
            retry_timeout,
            elapsed=time.monotonic() - started,
        ) from exc


@dataclass
class ToolVersionInfo:
    """Information about a tool's version requirements."""

    name: str = field(default="")
    min_version: str = field(default="")
    recommended_version: str = field(default="")
    install_hint: str = field(default="")
    current_version: str | None = field(default=None)
    version_check_passed: bool = field(default=False)
    below_recommended: bool = field(default=False)
    error_message: str | None = field(default=None)
    binary_path: str | None = field(default=None)
    advisory: VersionAdvisory | None = field(default=None)
    probe_failed: bool = field(default=False, kw_only=True)
    parse_failed: bool = field(default=False, kw_only=True)
    probe_failure: ProbeFailure | None = field(default=None, kw_only=True)
    probe_seconds: float | None = field(default=None, kw_only=True)
    known_bad: KnownBadVersion | None = field(default=None, kw_only=True)


def find_known_bad_version(
    version: str,
    known_bad: Sequence[KnownBadVersion],
) -> KnownBadVersion | None:
    """Return the known-bad entry that names ``version``, if any.

    Args:
        version: Installed version string as the tool reports it.
        known_bad: The tool's known-bad entries from the manifest.

    Returns:
        The first matching entry, or None when the version is not listed or
        cannot be parsed.
    """
    try:
        parsed = parse_version(version)
    except ValueError:
        return None
    for entry in known_bad:
        if entry.specifier.contains(parsed, prereleases=True):
            return entry
    return None


def _refuse_known_bad(
    info: ToolVersionInfo,
    known_bad: Sequence[KnownBadVersion],
) -> None:
    """Fail the version check when the installed release is known to be bad.

    Runs for every parsed version, whether or not it met the minimum: a
    release that is both below the minimum and listed must not look like an
    ordinary lagging one, which ``LINTRO_ALLOW_VERSION_LAG`` lets run (#3556).
    The known-bad reason replaces the below-minimum message.

    Args:
        info: Version check result with a parsed ``current_version``.
        known_bad: The tool's known-bad entries from the manifest.
    """
    if info.current_version is None:
        return
    entry = find_known_bad_version(info.current_version, known_bad)
    if entry is None:
        return
    info.known_bad = entry
    info.version_check_passed = False
    info.error_message = known_bad_refusal(info.current_version, entry)
    info.install_hint = known_bad_install_hint(info.recommended_version)


def known_bad_refusal(version: str, entry: KnownBadVersion) -> str:
    """Say that ``version`` is refused, why, and where that is recorded.

    Args:
        version: The installed version.
        entry: The known-bad entry that names it.

    Returns:
        The refusal message.
    """
    return (
        f"Version {version} is refused because it is known to give wrong "
        f"results: {entry.reason} (see {entry.reference})"
    )


def version_refusal(
    version: str,
    *,
    minimum: str,
    known_bad: Sequence[KnownBadVersion],
) -> str | None:
    """Say why a run would refuse an installed ``version``, if it would.

    The installers use this after an install, so they never report a
    version as installed that ``lintro check`` refuses (#3567). The
    known-bad list is checked first, as the run checks it: a release that
    is both listed and below the minimum gets the known-bad reason (#3556).

    Args:
        version: The installed version as the tool reports it.
        minimum: The tool's minimum version, or empty for none.
        known_bad: The tool's known-bad entries from the manifest.

    Returns:
        The refusal, or None when the version is accepted. A version that
        cannot be compared with the minimum is not refused here; the run
        reports it as unknown.
    """
    entry = find_known_bad_version(version, known_bad)
    if entry is not None:
        return known_bad_refusal(version, entry)
    if not minimum:
        return None
    try:
        below = compare_versions(version, minimum) < 0
    except ValueError:
        return None
    if below:
        return f"Version {version} is below the minimum {minimum}"
    return None


def printed_output_excerpt(output: str, *, limit: int = 200) -> str:
    """Quote what a tool printed as one short, escaped line for a message.

    Whitespace runs, newlines included, become single spaces; the text is cut
    at ``limit`` characters and quoted as a JSON string, so control and
    non-ASCII characters print as escapes rather than reaching the terminal.

    Args:
        output: Raw stdout and stderr of the tool.
        limit: Most characters of the output to keep.

    Returns:
        The quoted excerpt, or ``nothing`` when the tool printed nothing.
    """
    text = " ".join(output.split())
    if not text:
        return "nothing"
    if len(text) > limit:
        text = f"{text[:limit]}..."
    return json.dumps(text)


def parse_version(version_str: str) -> Version:
    """Parse a version string into a comparable Version object.

    Every version lintro compares goes through here, so the minimum check,
    the known-bad list and the upgrade advisory share one ordering: PEP 440
    as implemented by ``packaging``.

    A pre-release keeps its identity (#3566): the semver forms tools print
    (``-rc.1``, ``-rc1``, ``-beta.2``, ``-alpha``, ``-dev``) read as their
    PEP 440 equivalents (``rc1``, ``rc1``, ``b2``, ``a0``, ``.dev0``), so
    ``2.7.0-rc.1`` is a pre-release of 2.7.0 and sorts below it. Build
    metadata after ``+`` is dropped and never affects ordering. Any other
    hyphenated tag (``-nightly``, ``-5-gabc123``) raises instead of reading
    as the release it is attached to: an unknown version is never clean.

    Args:
        version_str: Version string like "1.2.3", "v0.14.0" or "2.7.0-rc.1".

    Returns:
        Version: Comparable Version object from packaging library.

    Raises:
        ValueError: If the version string cannot be parsed.

    Examples:
        >>> parse_version("1.2.3")
        <Version('1.2.3')>
        >>> parse_version("v0.14.0")
        <Version('0.14.0')>
        >>> parse_version("2.7.0-rc.1")
        <Version('2.7.0rc1')>
    """
    cleaned = version_str.strip()

    # Handle optional leading 'v' (e.g., "v1.2.3")
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:]

    # Build metadata ("+build.5") never orders a version.
    cleaned = cleaned.split("+", 1)[0]

    # A hyphen is accepted only in front of a known pre-release tag; anything
    # else (a channel or git-describe tag) is not a version lintro can order.
    if "-" in cleaned and _VERSION_TEXT_RE.fullmatch(cleaned) is None:
        raise ValueError(f"Unable to parse version string: {version_str!r}")

    try:
        return Version(cleaned)
    except InvalidVersion as e:
        raise ValueError(f"Unable to parse version string: {version_str!r}") from e


def compare_versions(version1: str, version2: str) -> int:
    """Compare two version strings.

    Uses the packaging library for robust version comparison that properly
    handles major/minor/patch versions, pre-release versions, and more.

    Args:
        version1: First version string
        version2: Second version string

    Returns:
        int: -1 if version1 < version2, 0 if equal, 1 if version1 > version2

    Examples:
        >>> compare_versions("1.2.3", "1.2.3")
        0
        >>> compare_versions("1.2.3", "1.2.4")
        -1
        >>> compare_versions("2.0.0", "1.9.9")
        1
    """
    v1 = parse_version(version1)
    v2 = parse_version(version2)
    return (v1 > v2) - (v1 < v2)


def _readable_version(version: str | None) -> str | None:
    """Keep an extracted version only when :func:`parse_version` can order it.

    A version the gate cannot order is reported as unreadable, through the
    same path as output with no version in it, rather than raising out of
    the comparison or reading as a release (#2996, #3566).

    Args:
        version: Version text extracted from the tool's output, or None.

    Returns:
        The version text unchanged, or None when it is missing or unparseable.
    """
    if not version:
        return None
    try:
        parse_version(version)
    except ValueError:
        return None
    return version


def _probe_current_version(
    info: ToolVersionInfo,
    command: list[str],
    *,
    parser_tool_name: str | ToolName,
    append_version: bool,
    cwd: str | Path | None,
) -> bool:
    """Run a tool's version command and record the version it prints.

    Args:
        info: Result being built; receives the version or the failure.
        command: Command prefix for the tool.
        parser_tool_name: Name selecting the tool's version parser.
        append_version: Whether to append ``--version`` to *command*.
        cwd: Execution directory for project-local resolution.

    Returns:
        True when a readable version was recorded.
    """
    tool_name = info.name
    flag = "--help" if parser_tool_name == ToolName.MARKDOWNLINT else "--version"
    version_cmd = command if not append_version else [*command, flag]

    # The npx fallback probe gets the same preload-free environment as the
    # real run, so a NODE_OPTIONS preload cannot fake the version (#3460).
    run_env = npx_child_env(version_cmd, get_subprocess_env())

    result = _run_probe_with_retry(
        version_cmd,
        get_version_check_timeout(),
        env=run_env,
        cwd=cwd,
    )

    if not version_probe_answered(version_cmd, result.returncode, result.stdout):
        info.probe_failed = True
        info.error_message = f"Command failed: {' '.join(version_cmd)}"
        logger.debug(
            f"[VersionCheck] Failed to get version for {tool_name}: "
            f"{info.error_message}",
        )
        return False

    output = result.stdout + result.stderr
    info.current_version = _readable_version(
        extract_version_from_output(output, parser_tool_name),
    )
    if info.current_version:
        return True
    info.parse_failed = True
    info.error_message = (
        f"Could not read a version from the output of "
        f"`{' '.join(version_cmd)}`, which printed "
        f"{printed_output_excerpt(output)}"
    )
    logger.debug(
        f"[VersionCheck] Failed to parse version for {tool_name}: "
        f"{info.error_message}",
    )
    return False


def _package_json_executable(
    command: list[str],
    *,
    cwd: str | Path | None,
) -> str | None:
    """Locate the executable whose ``package.json`` holds the version.

    A bare name resolves the way a run does, project ``node_modules/.bin``
    first and then ``PATH``, but never through ``bunx``/``npx``: a registry
    runner is not an install, and nothing is spawned to ask it.

    Args:
        command: Resolved command prefix, or the manifest's bare name.
        cwd: Execution directory for project-local resolution.

    Returns:
        The executable's path, or None when the tool is not installed.
    """
    if command and Path(command[0]).name == command[0]:
        from lintro.tools.core.command_builders import find_installed_node_command

        installed = find_installed_node_command(
            command[0],
            start=Path(cwd) if cwd is not None else None,
        )
        command = installed if installed is not None else command
    return locate_executable(command)


def _read_package_json_version(
    info: ToolVersionInfo,
    executable: str | None,
    *,
    package: str,
    spelled: str,
) -> bool:
    """Record the version an npm tool's own ``package.json`` declares (#3758).

    Args:
        info: Result being built; receives the version or the failure.
        executable: The executable already selected for this check, or None
            when the tool is not installed.
        package: npm package whose ``package.json`` is read.
        spelled: The command as requested, for the not-installed message.

    Returns:
        True when a readable version was recorded. A missing executable is
        a missing binary; metadata that cannot be read is an unreadable
        version, never a pass.
    """
    if executable is None:
        info.probe_failed = True
        info.probe_failure = ProbeFailure.BINARY_MISSING
        info.error_message = f"{spelled} is not installed"
        return False
    info.binary_path = executable
    info.current_version = _readable_version(
        resolve_npm_package_version(executable, package),
    )
    if info.current_version:
        return True
    info.parse_failed = True
    info.error_message = (
        f"Could not read the {package} version from the package.json of "
        f"{executable}; lintro does not ask `{package} --version`, which "
        f"reports another package's version"
    )
    logger.debug(f"[VersionCheck] {info.name}: {info.error_message}")
    return False


def check_tool_version(
    tool_name: str,
    command: list[str],
    *,
    append_version: bool = True,
    cwd: str | Path | None = None,
) -> ToolVersionInfo:
    """Check if a tool meets minimum version requirements.

    Args:
        tool_name: str: Name of the tool to check.
        command: list[str]: Command prefix for the tool.
        append_version: bool: Whether to append --version (default True).
            Set to False when command already includes a version subcommand.
        cwd: str | Path | None: Execution directory for project-local resolution.

    Returns:
        ToolVersionInfo: Version check results
    """
    minimum_versions = get_minimum_versions()
    install_hints = get_install_hints()

    normalized_tool_name: ToolName | None = None
    try:
        normalized_tool_name = normalize_tool_name(tool_name)
    except ValueError:
        normalized_tool_name = None

    lookup_names = [tool_name]
    if normalized_tool_name is not None:
        canonical_name = normalized_tool_name.value
        if canonical_name not in lookup_names:
            lookup_names.append(canonical_name)

    min_version = VERSION_UNKNOWN
    install_hint = f"Install {tool_name} and ensure it's in PATH"
    has_requirements = False
    for lookup_name in lookup_names:
        if lookup_name in minimum_versions:
            min_version = minimum_versions[lookup_name]
            has_requirements = True
            install_hint = install_hints.get(lookup_name, install_hint)
            break

    from lintro._tool_versions import get_recommended_version

    rec_version = get_recommended_version(tool_name) or ""
    if not rec_version and normalized_tool_name is not None:
        rec_version = get_recommended_version(normalized_tool_name) or ""

    info = ToolVersionInfo(
        name=tool_name,
        min_version=min_version,
        recommended_version=rec_version,
        install_hint=install_hint,
        # If no requirements, assume check passes
        version_check_passed=not has_requirements,
        binary_path=shutil.which(command[0]) if command else None,
    )

    install_type = None
    install_package = None
    install_bin = None
    install_component = None
    channel_override = None
    known_bad: tuple[KnownBadVersion, ...] = ()
    package_source: str | None = None
    from lintro.tools.core.tool_registry import ManifestRegistry

    # A manifest that does not load (for example a malformed known-bad entry)
    # is not swallowed: the known-bad list could not be applied, and passing
    # the version anyway would let a refused release run (#3556).
    registry = ManifestRegistry.load()
    try:
        for lookup_name in lookup_names:
            if lookup_name in registry:
                manifest_tool = registry.get(lookup_name)
                install_type = manifest_tool.install_type
                install_package = manifest_tool.install_package
                install_bin = manifest_tool.install_bin
                install_component = manifest_tool.install_component
                channel_override = manifest_tool.update_channel
                known_bad = manifest_tool.known_bad_versions
                package_source = package_json_source(manifest_tool)
                break
    except (OSError, KeyError, RuntimeError, ValueError):
        pass

    package_executable: str | None = None
    spelled = command[0] if command else tool_name
    if package_source is not None:
        # One executable for the version, the reported path and the upgrade
        # advice: a project-local install wins over a global one on PATH, as
        # it does when the tool runs (#3758).
        package_executable = _package_json_executable(command, cwd=cwd)
        if package_executable is not None:
            command = [package_executable]
            info.binary_path = package_executable

    channel_path = resolve_channel_binary_path(
        tool_name=tool_name,
        install_bin=install_bin,
        install_component=install_component,
        probe_path=info.binary_path,
        probe_argv0=command[0] if command else None,
        which=shutil.which,
    )
    info.binary_path = str(channel_path) if channel_path is not None else None

    try:
        if package_source is not None:
            # The tool's own package.json, never its --version (#3758).
            found = _read_package_json_version(
                info,
                package_executable,
                package=package_source,
                spelled=spelled,
            )
        else:
            found = _probe_current_version(
                info,
                command,
                parser_tool_name=(
                    normalized_tool_name
                    if normalized_tool_name is not None
                    else tool_name
                ),
                append_version=append_version,
                cwd=cwd,
            )
        if not found or not info.current_version:
            return info

        # Compare versions
        if min_version != VERSION_UNKNOWN:
            comparison = compare_versions(info.current_version, min_version)
            info.version_check_passed = comparison >= 0
        else:
            # If min_version is unknown, consider check passed since we got a version
            info.version_check_passed = True

        _refuse_known_bad(info, known_bad)
        if info.known_bad is not None:
            logger.debug(
                f"[VersionCheck] Known-bad version for {tool_name}: "
                f"{info.error_message}",
            )
        elif not info.version_check_passed:
            info.error_message = (
                f"Version {info.current_version} is below minimum requirement "
                f"{min_version}"
            )
            logger.debug(
                f"[VersionCheck] Version check failed for {tool_name}: "
                f"{info.error_message}",
            )
        elif rec_version and rec_version != VERSION_UNKNOWN:
            try:
                rec_cmp = compare_versions(info.current_version, rec_version)
                if rec_cmp < 0:
                    info.below_recommended = True
            except ValueError:
                pass

        latest_known = (
            rec_version
            if rec_version and rec_version != VERSION_UNKNOWN
            else min_version
        )
        if (
            info.current_version
            and latest_known
            and latest_known != VERSION_UNKNOWN
            and (not info.version_check_passed or info.below_recommended)
        ):
            info.advisory = build_outdated_version_advisory(
                tool=tool_name,
                installed=info.current_version,
                latest_known=latest_known,
                binary_path=channel_path,
                install_package=install_package,
                install_type=install_type,
                channel_override=channel_override,
            )

    except VersionProbeTimeoutError as e:
        # The executable exists but answered too slowly twice; reporting it
        # as a missing binary would read as an image bug (#2337).
        info.probe_failed = True
        info.probe_failure = ProbeFailure.PROBE_TIMEOUT
        info.probe_seconds = round(e.elapsed, 3)
        info.error_message = e.summary
        logger.debug(f"[VersionCheck] Exception checking version for {tool_name}: {e}")
    except (subprocess.TimeoutExpired, OSError) as e:
        info.probe_failed = True
        if isinstance(e, FileNotFoundError):
            info.probe_failure = ProbeFailure.BINARY_MISSING
        info.error_message = f"Failed to run version check: {e}"
        logger.debug(f"[VersionCheck] Exception checking version for {tool_name}: {e}")

    return info


def _whole_version(match: re.Match[str]) -> str | None:
    """Return the matched version unless a pre-release tag was left behind.

    The suffix pattern keeps the longest pre-release it understands. When a
    tag with a number still follows (``2.7.0.dev1rc1``), the kept text would
    read as an earlier or final release, so no version is returned and the
    output counts as unreadable (#3566).

    Args:
        match: A match whose group 1 is the version text.

    Returns:
        The version text, or None when a pre-release tag follows it.
    """
    if _DANGLING_PRERELEASE_RE.match(match.string, match.end(1)):
        return None
    return match.group(1)


def extract_version_from_output(output: str, tool_name: str | ToolName) -> str | None:
    """Extract version string from tool --version output.

    Terminal escape sequences are removed first, so a colour code is never
    read as a version. A pre-release suffix the tool prints (``2.7.0-rc.1``,
    ``2.6.5rc1``, ``2.0.0.dev0``) is kept, so :func:`parse_version` sees the
    pre-release rather than the final release (#3566); build metadata after
    ``+`` and channel or git-describe tags are left out.

    Args:
        output: Raw output from tool --version
        tool_name: Name of the tool (to handle tool-specific parsing)

    Returns:
        Optional[str]: Extracted version string, or None if not found
    """
    output = _TERMINAL_ESCAPE_RE.sub("", output).strip()
    tool_name = normalize_tool_name(tool_name)
    suffix = rf"(?:{PRERELEASE_SUFFIX_PATTERN})?"

    # Tool-specific patterns first (most reliable)
    if tool_name == ToolName.BLACK:
        # black: "black, 25.9.0 (compiled: yes)"
        match = re.search(rf"black,\s+(\d+(?:\.\d+)*{suffix})", output, re.IGNORECASE)
        if match:
            return _whole_version(match)

    elif tool_name in TOOLS_WITH_SIMPLE_VERSION_PATTERN:
        # Tools with simple version output (see TOOLS_WITH_SIMPLE_VERSION_PATTERN)
        pattern = (
            _RELEASE_ONLY_PATTERN
            if tool_name in TOOLS_WITH_CHANNEL_SUFFIX
            else VERSION_NUMBER_PATTERN
        )
        match = re.search(pattern, output)
        if match:
            return (
                match.group(1)
                if tool_name in TOOLS_WITH_CHANNEL_SUFFIX
                else _whole_version(match)
            )

    elif tool_name == ToolName.MARKDOWNLINT:
        # markdownlint-cli2: "markdownlint-cli2 v0.19.1 (markdownlint v0.39.0)"
        # Extract the cli2 version (first version number after "v")
        match = re.search(
            rf"markdownlint-cli2\s+v(\d+(?:\.\d+)*{suffix})",
            output,
            re.IGNORECASE,
        )
        if match:
            return _whole_version(match)
        # Fallback: look for any version pattern
        match = re.search(rf"v(\d+(?:\.\d+)+{suffix})", output)
        if match:
            return _whole_version(match)

    elif tool_name == ToolName.CLIPPY:
        # For clippy, we check Rust version instead (clippy is tied to Rust)
        # rustc --version outputs: "rustc 1.92.0 (ded5c06cf 2025-12-08)"
        # cargo clippy --version outputs: "clippy 0.1.92 (ded5c06cf2 2025-12-08)"
        # Extract Rust version from rustc output; a beta toolchain prints
        # "rustc 1.93.0-beta.3", a pre-release of 1.93.0.
        match = re.search(rf"rustc\s+(\d+(?:\.\d+)*{suffix})", output, re.IGNORECASE)
        if match:
            return _whole_version(match)
        # Fallback: try clippy version format (0.1.X -> 1.X.0)
        # Clippy uses 0.1.X where X is the Rust minor version
        match = re.search(r"clippy\s+0\.1\.(\d+)", output, re.IGNORECASE)
        if match:
            return f"1.{match.group(1)}.0"

    # Fallback: look for version-like pattern (more restrictive)
    # Match version numbers that look reasonable: 1.2.3, 0.14, 25.1, etc.
    match = re.search(rf"\b(\d+(?:\.\d+){{0,3}}{suffix})\b", output)
    if match:
        return _whole_version(match)

    return None
