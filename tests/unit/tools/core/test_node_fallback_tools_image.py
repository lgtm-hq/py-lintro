"""The lintro image never fetches a Node tool from the registry (#3619).

Inside the lintro tools image and the images built on it
(``LINTRO_TOOLS_IMAGE=1``) every Node tool is installed, so the ``bunx``/``npx``
registry fallback of :class:`NodeJSBuilder` would only ever download a package
at lint time to paper over an image regression. It is refused there: the tool
is reported unavailable, the run fails whatever the missing-tool policy says,
and an error naming the regression is logged once. Outside the image the
fallback is unchanged.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from assertpy import assert_that
from loguru import logger

from lintro.enums.probe_failure import ProbeFailure
from lintro.enums.tool_name import ToolName
from lintro.tools.core.command_builders import NodeJSBuilder, pinned_npm_spec
from lintro.tools.core.node_fallback import (
    TOOLS_IMAGE_ENV,
    is_registry_fallback_command,
    registry_fallback_disabled,
    reset_registry_fallback_notices,
)
from lintro.tools.core.snapshots import probe_tool, snapshot_to_unavailable_result


def _which_only(*available: str) -> Callable[..., str | None]:
    """Build a ``shutil.which`` stub that only finds the named executables.

    Args:
        *available: Executable names that should resolve.

    Returns:
        Callable usable as a ``shutil.which`` replacement.
    """

    def _which(name: str, *_args: object, **_kwargs: object) -> str | None:
        return f"/usr/local/bin/{name}" if name in available else None

    return _which


@pytest.fixture
def error_messages() -> Iterator[list[str]]:
    """Collect the ERROR-level messages lintro logs, with notices reset.

    Yields:
        list[str]: Messages logged at ERROR, appended as they arrive.
    """
    reset_registry_fallback_notices()
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), level="ERROR")
    try:
        yield messages
    finally:
        logger.remove(sink)
        reset_registry_fallback_notices()


@pytest.fixture
def in_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as if inside the lintro tools image.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv(TOOLS_IMAGE_ENV, "1")


@pytest.mark.parametrize(
    ("value", "disabled"),
    [("1", True), ("0", False), ("", False), ("true", False), (None, False)],
)
def test_only_the_image_switch_disables_the_fallback(
    value: str | None,
    disabled: bool,
) -> None:
    """``LINTRO_TOOLS_IMAGE=1``, exactly as the image sets it, is the only switch.

    Args:
        value: Value of ``LINTRO_TOOLS_IMAGE``, or None when it is unset.
        disabled: Whether the fallback must be refused.
    """
    env = {} if value is None else {TOOLS_IMAGE_ENV: value}

    assert_that(registry_fallback_disabled(env)).is_equal_to(disabled)


@pytest.mark.usefixtures("in_image", "no_local_node_install")
@pytest.mark.parametrize("runner", ["bunx", "npx"])
def test_image_resolves_the_bare_binary_instead_of_a_runner(
    monkeypatch: pytest.MonkeyPatch,
    error_messages: list[str],
    runner: str,
) -> None:
    """With only a package runner available, the image does not use it.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        error_messages: ERROR-level messages logged during the test.
        runner: The package runner that is on PATH.
    """
    monkeypatch.setattr("shutil.which", _which_only(runner))

    command = NodeJSBuilder().get_command("commitlint", ToolName.COMMITLINT)

    assert_that(command).is_equal_to(["commitlint"])
    assert_that(is_registry_fallback_command(command)).is_false()
    assert_that(error_messages).is_length(1)
    assert_that(error_messages[0]).contains(
        pinned_npm_spec("@commitlint/cli"),
        f"{TOOLS_IMAGE_ENV}=1",
        "image regression",
    )


@pytest.mark.usefixtures("in_image", "no_local_node_install")
def test_image_refusal_is_logged_once_per_binary(
    monkeypatch: pytest.MonkeyPatch,
    error_messages: list[str],
) -> None:
    """A run resolving the same missing tool many times logs one error.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        error_messages: ERROR-level messages logged during the test.
    """
    monkeypatch.setattr("shutil.which", _which_only("bunx"))
    builder = NodeJSBuilder()

    for _ in range(3):
        builder.get_command("prettier", ToolName.PRETTIER)
    builder.get_command("tsc", ToolName.TSC)

    assert_that(error_messages).is_length(2)
    assert_that(error_messages[1]).contains(pinned_npm_spec("typescript"))


@pytest.mark.usefixtures("in_image", "no_local_node_install")
def test_image_still_runs_an_installed_binary(
    monkeypatch: pytest.MonkeyPatch,
    error_messages: list[str],
) -> None:
    """The refusal only replaces the fetch; an installed tool runs as before.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        error_messages: ERROR-level messages logged during the test.
    """
    monkeypatch.setattr("shutil.which", _which_only("bunx", "spectral"))

    command = NodeJSBuilder().get_command("spectral", ToolName.SPECTRAL)

    assert_that(command).is_equal_to(["/usr/local/bin/spectral"])
    assert_that(error_messages).is_empty()


@pytest.mark.usefixtures("no_local_node_install")
@pytest.mark.parametrize("value", ["0", ""])
def test_outside_the_image_the_pinned_runner_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    """Without the image switch the pinned ``bunx`` fallback still applies.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        value: A value of ``LINTRO_TOOLS_IMAGE`` that is not the image's.
    """
    monkeypatch.setenv(TOOLS_IMAGE_ENV, value)
    monkeypatch.setattr("shutil.which", _which_only("bunx"))

    command = NodeJSBuilder().get_command("prettier", ToolName.PRETTIER)

    assert_that(command).is_equal_to(["bunx", pinned_npm_spec("prettier")])


@pytest.mark.usefixtures("no_local_node_install")
def test_refusal_names_no_non_node_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only Node tools have a registry fallback to refuse.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv(TOOLS_IMAGE_ENV, "1")
    builder = NodeJSBuilder()

    assert_that(builder.registry_refusal(ToolName.RUFF)).is_none()
    assert_that(builder.registry_refusal(None)).is_none()
    assert_that(builder.registry_refusal(ToolName.SPECTRAL)).contains(
        "spectral is not installed",
    )


@pytest.mark.usefixtures("in_image", "no_local_node_install")
def test_missing_node_tool_in_the_image_fails_the_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    error_messages: list[str],
) -> None:
    """In the image a missing Node tool fails even with the default policy.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Empty project without ``node_modules``.
        error_messages: ERROR-level messages logged during the test.
    """
    monkeypatch.setattr("shutil.which", _which_only("bunx", "npx"))

    snapshot = probe_tool("prettier", search_root=tmp_path)
    result = snapshot_to_unavailable_result(snapshot, strict=False)

    assert_that(snapshot.available).is_false()
    assert_that(snapshot.probe_failure).is_equal_to(ProbeFailure.BINARY_MISSING)
    assert_that(snapshot.probe_error).contains("image regression")
    assert_that(result.unavailable).is_true()
    assert_that(result.success).is_false()
    assert_that(result.output).contains(pinned_npm_spec("prettier"))
    assert_that(error_messages).is_not_empty()


@pytest.mark.usefixtures("in_image", "no_local_node_install")
def test_missing_node_tool_outside_the_image_keeps_the_policy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The same unavailable tool is skipped, not failed, once off the image.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Empty project without ``node_modules``.
    """
    monkeypatch.setattr("shutil.which", _which_only())
    snapshot = probe_tool("stylelint", search_root=tmp_path)
    monkeypatch.delenv(TOOLS_IMAGE_ENV)

    result = snapshot_to_unavailable_result(snapshot, strict=False)

    assert_that(result.unavailable).is_true()
    assert_that(result.success).is_true()
