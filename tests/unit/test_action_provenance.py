"""Runtime provenance in job summaries and action outputs (#3757)."""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from actions._lib import provenance

_DIGEST = f"sha256:{'a' * 64}"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """Return a step environment with its two runner files."""
    return {
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "PROVENANCE_REF": "actions-v2.0.0",
    }


def _written(env: dict[str, str]) -> tuple[str, str]:
    summary = Path(env["GITHUB_STEP_SUMMARY"]).read_text(encoding="utf-8")
    return summary, Path(env["GITHUB_OUTPUT"]).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("source", "facts", "line", "version"),
    [
        (
            provenance.Source.MANIFEST,
            {"version": "1.2.3", "digest": _DIGEST, "observed": "1.2.3"},
            f"Lintro 1.2.3 · action manifest (`actions-v2.0.0`) · {_DIGEST}",
            "1.2.3",
        ),
        (
            provenance.Source.BARE,
            {"observed": "4.5.6"},
            "Lintro 4.5.6 · preprovisioned (bare)",
            "4.5.6",
        ),
        (
            provenance.Source.BARE,
            {},
            "Lintro (version unknown) · preprovisioned (bare)",
            "",
        ),
        (
            provenance.Source.CHECKOUT,
            {"observed": "4.5.6"},
            "Lintro 4.5.6 · source checkout",
            "4.5.6",
        ),
        (provenance.Source.SKIPPED, {}, "Lintro · not run (skipped)", ""),
        (
            provenance.Source.REJECTED,
            {"version": "0.1.0"},
            "Lintro 0.1.0 · rejected",
            "0.1.0",
        ),
    ],
)
def test_record(
    env: dict[str, str],
    source: provenance.Source,
    facts: dict[str, str],
    line: str,
    version: str,
) -> None:
    """Each source writes one summary line and both outputs."""
    provenance.Recorder(env)(source, **facts)
    summary, output = _written(env)
    assert_that(summary).is_equal_to(f"{line}\n\n")
    digest = f"lintro-digest={facts['digest']}\n" if "digest" in facts else ""
    assert_that(output).is_equal_to(
        f"lintro-version={version}\nlintro-source={source.value}\n{digest}",
    )


def test_mismatch_warns(
    env: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The version that ran is reported, with the pin it disagrees with."""
    provenance.Recorder(env)(
        provenance.Source.MANIFEST,
        version="1.2.3",
        observed="1.2.4",
    )
    summary, output = _written(env)
    assert_that(summary).starts_with("Lintro 1.2.4 · ")
    assert_that(summary).contains("**warning:** runtime.json pins lintro 1.2.3")
    assert_that(output).contains("lintro-version=1.2.4\n")
    assert_that(capsys.readouterr().out).starts_with("::warning ")


def test_unvalidated_values_are_dropped(env: dict[str, str]) -> None:
    """Nothing that is not a version, digest or ref reaches either file."""
    env["PROVENANCE_REF"] = "main`\n::error::x"
    provenance.Recorder(env)(
        provenance.Source.MANIFEST,
        version="1.2.3\nverdict=pass",
        digest="sha256:<img>",
        observed="[link](x)",
    )
    summary, output = _written(env)
    assert_that(summary).is_equal_to(
        "Lintro (version unknown) · action manifest\n\n",
    )
    assert_that(output).is_equal_to(
        "lintro-version=\nlintro-source=action manifest\n",
    )


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("lintro, version 0.194.0\n", "0.194.0"),
        ("python -m lintro, version 0.194.0\n", "0.194.0"),
        ("a warning\nlintro 1.2.3\r\n", "1.2.3"),
        ("Traceback: lintro, version 1.2.3 is broken", ""),
        ("", ""),
        ("lintro 0.0.0\n", "0.0.0"),
        ("lintro 999999.10.0\n", "999999.10.0"),
        ("lintro 01.2.3\n", ""),
        ("lintro 1.02.3\n", ""),
        ("lintro 1.2.03\n", ""),
        ("lintro 1000000.2.3\n", ""),
        (f"lintro 1.2.{'9' * 100_000}\n", ""),
    ],
)
def test_observed_version(output: str, expected: str) -> None:
    """Only a whole version line counts."""
    assert_that(provenance.observed_version(output)).is_equal_to(expected)


def test_write_failure_is_silent(env: dict[str, str], tmp_path: Path) -> None:
    """An unwritable summary neither raises nor stops the outputs."""
    env["GITHUB_STEP_SUMMARY"] = str(tmp_path)
    record = provenance.Recorder(env)
    record(provenance.Source.BARE, observed="1.2.3")
    assert_that(record.done).is_true()
    assert_that(Path(env["GITHUB_OUTPUT"]).read_text(encoding="utf-8")).contains(
        "lintro-version=1.2.3",
    )
    provenance.Recorder({})(provenance.Source.SKIPPED)


def test_shell_entry(env: dict[str, str], tmp_path: Path) -> None:
    """The commit-message script passes a source name and a file of raw output."""
    probe = tmp_path / "version.txt"
    probe.write_text("lintro, version 1.2.3\n", encoding="utf-8")
    arguments = ["manifest", "1.2.3", str(probe)]
    assert_that(provenance.main(arguments, env)).is_zero()
    summary, output = _written(env)
    assert_that(summary).starts_with("Lintro 1.2.3 · action manifest")
    assert_that(output).contains("lintro-source=action manifest\n")


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"\xff\nlintro 1.2.3\n", "1.2.3"),
        (b"x" * 70_000 + b"\nlintro 1.2.3\n", ""),
        (None, ""),
    ],
    ids=["undecodable", "past-the-bound", "missing"],
)
def test_probed_version(tmp_path: Path, content: bytes | None, expected: str) -> None:
    """Only a bounded prefix of the captured output is read."""
    probe = tmp_path / "version.txt"
    if content is not None:
        probe.write_bytes(content)
    assert_that(provenance.probed_version(probe)).is_equal_to(expected)
