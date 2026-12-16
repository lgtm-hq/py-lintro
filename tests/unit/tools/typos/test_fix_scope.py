"""``typos`` fix writes prose only unless ``fix_code`` is set (#3581).

typos tokenises comments, string literals and regular expressions alike, so
under ``lintro fmt`` it rewrote ``vulnerabilit(?:y|ies)`` in a Python regex to
``vulnerability(?:y|ies)``. Source files are now report-only by default.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from assertpy import assert_that

from lintro.plugins.subprocess_executor import SubprocessResult
from lintro.tools.typos.definition import TyposPlugin, is_prose_file
from lintro.utils.execution.fix_retry import run_fix_with_retry

# The misspellings the fake typos knows, with the single correction it offers.
_DICTIONARY: dict[str, str] = {"vulnerabilit": "vulnerability", "teh": "the"}
_REGEX_SOURCE = (
    'import re\n\n_PATTERN = re.compile(r"(\\d+) vulnerabilit(?:y|ies) found")\n'
)
_HINT = (
    "typos cannot tell string literals and regular expressions from comments; "
    "set fix_code to write them"
)


def _fake_typos(commands: list[list[str]]) -> Callable[..., SubprocessResult]:
    """Stand in for the typos binary over the real files named in each call.

    A scan reports every dictionary word found in the named files; a
    ``--write-changes`` call replaces them on disk, as typos does.

    Args:
        commands: Receives every command line the plugin runs.

    Returns:
        A ``_run_subprocess_result`` replacement.
    """

    def _run(cmd: list[str], **kwargs: object) -> SubprocessResult:
        commands.append(cmd)
        base = Path(str(kwargs["cwd"]))
        records: list[str] = []
        for arg in cmd:
            path = base / arg
            if arg.startswith("-") or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            for number, line in enumerate(text.splitlines(), start=1):
                for typo, fixed in _DICTIONARY.items():
                    offset = line.find(typo)
                    if offset < 0 or line[offset:].startswith(fixed):
                        continue
                    records.append(
                        json.dumps(
                            {
                                "type": "typo",
                                "path": f"./{arg}",
                                "line_num": number,
                                "byte_offset": offset,
                                "typo": typo,
                                "corrections": [fixed],
                            },
                        ),
                    )
            if "--write-changes" in cmd:
                for typo, fixed in _DICTIONARY.items():
                    text = text.replace(f"{typo}(", f"{fixed}(")
                    text = text.replace(f"{typo} ", f"{fixed} ")
                path.write_text(text, encoding="utf-8")
        if "--write-changes" in cmd or not records:
            return SubprocessResult(returncode=0, stdout="", stderr="", output="")
        stdout = "\n".join(records) + "\n"
        return SubprocessResult(returncode=2, stdout=stdout, stderr="", output=stdout)

    return _run


def _write(tmp_path: Path, name: str, text: str) -> Path:
    """Create a file under ``tmp_path``.

    Args:
        tmp_path: Directory to create it in.
        name: File name.
        text: File content.

    Returns:
        The file's path.
    """
    target = tmp_path / name
    target.write_text(text, encoding="utf-8")
    return target


def _write_calls(commands: list[list[str]]) -> list[list[str]]:
    """Keep the ``--write-changes`` command lines.

    Args:
        commands: Every command line the plugin ran.

    Returns:
        The write-pass command lines, in call order.
    """
    return [cmd for cmd in commands if "--write-changes" in cmd]


def test_fix_leaves_a_regex_in_source_byte_identical_and_reports_it(
    typos_plugin: TyposPlugin,
    tmp_path: Path,
) -> None:
    """The #3581 reproduction: the regex line survives and is still reported.

    Args:
        typos_plugin: Plugin fixture with version checking mocked out.
        tmp_path: Pytest temporary directory fixture.
    """
    source = _write(tmp_path, "repro.py", _REGEX_SOURCE)
    commands: list[list[str]] = []

    with patch.object(
        typos_plugin,
        "_run_subprocess_result",
        side_effect=_fake_typos(commands),
    ):
        result = typos_plugin.fix([str(source)], {})

    assert_that(source.read_bytes()).is_equal_to(_REGEX_SOURCE.encode())
    assert_that(_write_calls(commands)).is_empty()
    assert_that(result.success).is_false()
    assert_that(result.fixed_issues_count).is_equal_to(0)
    assert_that(result.remaining_issues_count).is_equal_to(1)
    assert_that([getattr(i, "typo", None) for i in result.issues or []]).is_equal_to(
        ["vulnerabilit"],
    )
    assert_that(result.output).is_equal_to(
        f"1 typo(s) in source code reported, not written ({_HINT}).",
    )


def test_fix_writes_prose_and_reports_source_in_the_same_run(
    typos_plugin: TyposPlugin,
    tmp_path: Path,
) -> None:
    """Markdown is corrected while the Python file is only reported.

    Args:
        typos_plugin: Plugin fixture with version checking mocked out.
        tmp_path: Pytest temporary directory fixture.
    """
    source = _write(tmp_path, "repro.py", _REGEX_SOURCE)
    notes = _write(tmp_path, "notes.md", "teh notes\n")
    commands: list[list[str]] = []

    with patch.object(
        typos_plugin,
        "_run_subprocess_result",
        side_effect=_fake_typos(commands),
    ):
        result = typos_plugin.fix([str(source), str(notes)], {})

    writes = _write_calls(commands)
    assert_that(writes).is_length(1)
    assert_that(writes[0]).contains("notes.md").does_not_contain("repro.py")
    assert_that(notes.read_text(encoding="utf-8")).is_equal_to("the notes\n")
    assert_that(source.read_bytes()).is_equal_to(_REGEX_SOURCE.encode())
    assert_that(result.fixed_issues_count).is_equal_to(1)
    assert_that(result.remaining_issues_count).is_equal_to(1)
    assert_that(result.success).is_false()
    assert_that((result.output or "").splitlines()[0]).is_equal_to(
        f"Fixed 1 typo(s); 1 typo(s) in source code reported, not written ({_HINT}).",
    )


def test_fix_retries_never_write_a_report_only_source_file(
    typos_plugin: TyposPlugin,
    tmp_path: Path,
) -> None:
    """Convergence retries keep the finding remaining instead of fixing it.

    Args:
        typos_plugin: Plugin fixture with version checking mocked out.
        tmp_path: Pytest temporary directory fixture.
    """
    source = _write(tmp_path, "repro.py", _REGEX_SOURCE)
    commands: list[list[str]] = []

    with patch.object(
        typos_plugin,
        "_run_subprocess_result",
        side_effect=_fake_typos(commands),
    ):
        result = run_fix_with_retry(typos_plugin, [str(source)], {}, 3)

    assert_that(source.read_bytes()).is_equal_to(_REGEX_SOURCE.encode())
    assert_that(_write_calls(commands)).is_empty()
    assert_that(result.remaining_issues_count).is_equal_to(1)
    assert_that(result.success).is_false()


@pytest.mark.parametrize(
    "via_runtime_options",
    [False, True],
    ids=["set_options", "runtime_options"],
)
def test_fix_code_option_writes_source_files(
    typos_plugin: TyposPlugin,
    tmp_path: Path,
    via_runtime_options: bool,
) -> None:
    """With ``fix_code`` on, source files are written as before #3581.

    Args:
        typos_plugin: Plugin fixture with version checking mocked out.
        tmp_path: Pytest temporary directory fixture.
        via_runtime_options: Pass the option to ``fix`` instead of
            ``set_options``.
    """
    source = _write(tmp_path, "repro.py", _REGEX_SOURCE)
    commands: list[list[str]] = []
    options: dict[str, object] = {"fix_code": True} if via_runtime_options else {}
    if not via_runtime_options:
        typos_plugin.set_options(fix_code=True)

    with patch.object(
        typos_plugin,
        "_run_subprocess_result",
        side_effect=_fake_typos(commands),
    ):
        result = typos_plugin.fix([str(source)], options)

    assert_that(source.read_text(encoding="utf-8")).contains(
        "vulnerability(?:y|ies)",
    )
    assert_that(_write_calls(commands)).is_length(1)
    assert_that(result.fixed_issues_count).is_equal_to(1)
    assert_that(result.remaining_issues_count).is_equal_to(0)
    assert_that(result.success).is_true()


def test_fix_code_rejects_a_non_boolean(typos_plugin: TyposPlugin) -> None:
    """``fix_code`` must be a real boolean, not a truthy string.

    Args:
        typos_plugin: Plugin fixture with version checking mocked out.
    """
    assert_that(typos_plugin.set_options).raises(ValueError).when_called_with(
        fix_code="yes",
    ).is_equal_to("fix_code must be a boolean")


def test_fix_code_is_a_yaml_run_option_and_off_by_default(
    typos_plugin: TyposPlugin,
) -> None:
    """``tools.typos.fix_code`` is applied from YAML and defaults to False.

    Args:
        typos_plugin: Plugin fixture with version checking mocked out.
    """
    definition = typos_plugin.definition

    assert_that(definition.run_options).contains("fix_code", "timeout")
    assert_that(definition.default_options).contains_entry({"fix_code": False})


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("docs/guide.md", True),
        ("README.MD", True),
        ("notes.markdown", True),
        ("docs/index.rst", True),
        ("manual.adoc", True),
        ("CHANGES.txt", True),
        ("lintro/tools/cargo_audit/definition.py", False),
        ("app.ts", False),
        ("page.mdx", False),
        ("config.toml", False),
        ("Makefile", False),
        ("README", False),
        ("CMakeLists.txt", False),
        ("requirements.txt", False),
        ("requirements-dev.txt", False),
        ("constraints.txt", False),
        ("notes.Txt", True),
        ("docs/Guide.Md", True),
        ("cmakelists.TXT", False),
        ("CMAKELISTS.txt", False),
        ("Requirements-dev.txt", False),
        ("REQUIREMENTS.TXT", False),
        ("Constraints-ci.Txt", False),
    ],
)
def test_is_prose_file_classifies_paths(path: str, expected: bool) -> None:
    """Only documentation formats are written by default.

    Args:
        path: Path to classify.
        expected: Whether ``fix`` may write it without ``fix_code``.
    """
    assert_that(is_prose_file(path)).is_equal_to(expected)


def test_fix_reports_but_never_writes_a_path_it_cannot_inspect(
    typos_plugin: TyposPlugin,
    tmp_path: Path,
) -> None:
    """A prose path whose ``lstat`` fails stays out of the write pass.

    Args:
        typos_plugin: Plugin fixture with version checking mocked out.
        tmp_path: Pytest temporary directory fixture.
    """
    notes = _write(tmp_path, "notes.md", "teh notes\n")
    commands: list[list[str]] = []
    real_lstat = Path.lstat

    def _failing_lstat(self: Path) -> object:
        if self.name == "notes.md":
            raise PermissionError("lstat denied")
        return real_lstat(self)

    with (
        patch.object(
            typos_plugin,
            "_run_subprocess_result",
            side_effect=_fake_typos(commands),
        ),
        patch.object(Path, "lstat", _failing_lstat),
    ):
        result = typos_plugin.fix([str(notes)], {})

    assert_that(_write_calls(commands)).is_empty()
    assert_that(notes.read_text(encoding="utf-8")).is_equal_to("teh notes\n")
    assert_that(result.remaining_issues_count).is_equal_to(1)
    assert_that(result.success).is_false()
