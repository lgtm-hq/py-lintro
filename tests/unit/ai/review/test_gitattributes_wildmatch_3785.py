"""``.gitattributes`` patterns are matched the way git matches them (#3785).

A rule git applies and the review misses takes hand-written code out of the
review: a nested ``[[:alpha:]]*.py -linguist-generated`` that Python's
``fnmatch`` cannot read left the root's ``gen/**`` in charge of ``gen/core.py``,
and ``gen/**`` itself matched a file named ``gen``. The matcher is checked
against ``git check-attr`` so the two cannot drift.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.config import AIConfig
from lintro.ai.review.context import collect_review_context
from lintro.ai.review.diff_scope import scope_review_diff
from lintro.ai.review.enums.file_skip_reason import FileSkipReason
from lintro.ai.review.generated_files import generated_attribute_paths
from lintro.ai.review.git_wildmatch import compile_wildmatch
from lintro.ai.review.glob_utils import path_matches_glob
from tests.unit.ai.review.scratch_repo_fixtures import commit, git

_CONFIG = AIConfig(enabled=True, review=True)

#: Paths the patterns below are tried on. None has to exist: git reads the
#: attributes of a path, not of a file.
_PATHS = (
    "gen",
    "gen/api.py",
    "gen/1api.py",
    "gen/deep/api.py",
    "gen/deep/er/api.py",
    "src/gen",
    "src/gen/api.py",
    "core.py",
    "Core.py",
    "9.py",
    "_x.py",
    ".hidden.py",
    "ff.py",
    "zz.py",
    "ab",
    "aXb",
    "a/b",
    "a-b",
    "-x",
    "]x",
    "[x",
    "[:y",
    "g/n",
    "é.py",
    "src/é.py",
)

_PATTERNS = (
    "gen/**",
    "gen/***",
    "/gen/**",
    "**/gen",
    "**/gen/**",
    "**",
    "**/api.py",
    "***/api.py",
    "gen/**/api.py",
    "gen/**/er/*.py",
    "gen**/api.py",
    "**.py",
    "a**b",
    "*.py",
    "/*.py",
    "*/api.py",
    "gen/*",
    "gen/*.py",
    "g*n/**",
    "/gen",
    "gen/",
    "?en",
    "?.py",
    "??.py",
    "g?n",
    "g[e/]n",
    "[[:alpha:]]*.py",
    "[![:alpha:]]*.py",
    "[^[:alpha:]]*.py",
    "[[:digit:]]*",
    "[[:upper:][:digit:]]*",
    "[[:lower:]]*",
    "[[:alnum:]_]*.py",
    "[[:punct:]]*",
    "[[:xdigit:]][[:xdigit:]].py",
    "[[:space:]]*",
    "[[:blank:][:cntrl:]]*",
    "[[:graph:]]x",
    "[[:print:]]x",
    "gen/[[:digit:]]*.py",
    "[^a-f]*.py",
    "[!a-f]*.py",
    "[a-f][a-f].py",
    "[z-a]*",
    "[]]x",
    "[]-]x",
    "[a-]*",
    "[[:y]*",
    "[[:]y",
    "[[:nosuch:]]*",
    "[abc",
    "!core.py",
)


def _write(repo: Path, path: str, text: str) -> None:
    """Write one file in a scratch repository, creating its directory.

    Args:
        repo: The repository.
        path: Repository-relative path.
        text: The content.
    """
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a scratch repository on ``main`` and work inside it.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The repository root.
    """
    git(tmp_path, "init", "-q", "-b", "main")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _git_generated(repo: Path) -> frozenset[str]:
    """Ask git which of the paths its attributes mark ``linguist-generated``.

    Args:
        repo: A repository whose working tree holds the attributes files.

    Returns:
        The paths git reports the attribute set for.
    """
    # A case-insensitive filesystem makes git fold case; GitHub does not.
    fields = git(
        repo,
        "-c",
        "core.ignorecase=false",
        "check-attr",
        "-z",
        "linguist-generated",
        "--",
        *_PATHS,
    ).split("\0")
    return frozenset(
        path
        for path, value in zip(fields[0::3], fields[2::3], strict=False)
        if value == "set"
    )


@pytest.mark.parametrize("pattern", _PATTERNS)
def test_a_root_pattern_marks_what_git_marks(repo: Path, pattern: str) -> None:
    """Every path is marked exactly when ``git check-attr`` says it is."""
    rules = f"{pattern} linguist-generated\n"
    _write(repo, ".gitattributes", rules)

    marked = generated_attribute_paths(attributes={"": rules}, paths=_PATHS)

    assert_that(marked).is_equal_to(_git_generated(repo))


@pytest.mark.parametrize(
    "pattern",
    [
        "[[:alpha:]]*.py",
        "[^[:digit:]]*",
        "**/api.py",
        "deep/**",
        "/*.py",
        "*",
    ],
)
def test_a_nested_override_unsets_what_git_unsets(repo: Path, pattern: str) -> None:
    """A nested rule wins over the root's exactly where git lets it."""
    root = "gen/** linguist-generated\n*.py linguist-generated\n"
    nested = f"{pattern} -linguist-generated\n"
    _write(repo, ".gitattributes", root)
    _write(repo, "gen/.gitattributes", nested)

    marked = generated_attribute_paths(
        attributes={"": root, "gen": nested},
        paths=_PATHS,
    )

    assert_that(marked).is_equal_to(_git_generated(repo))


def test_a_posix_class_override_keeps_hand_written_code_in_the_review() -> None:
    """``[[:alpha:]]*.py -linguist-generated`` unsets what the root set."""
    marked = generated_attribute_paths(
        attributes={
            "": "gen/** linguist-generated\n",
            "gen": "[[:alpha:]]*.py -linguist-generated\n",
        },
        paths=["gen/core.py", "gen/1api.py", "gen/deep/core.py", "gen/schema.json"],
    )

    assert_that(marked).is_equal_to(frozenset({"gen/1api.py", "gen/schema.json"}))


def test_a_trailing_double_star_never_matches_the_bare_file() -> None:
    """``gen/**`` is what lies under ``gen/``, not a file named ``gen``."""
    marked = generated_attribute_paths(
        attributes={"": "gen/** linguist-generated\n"},
        paths=["gen", "gen/api.py", "gen/deep/api.py", "src/gen"],
    )

    assert_that(marked).is_equal_to(frozenset({"gen/api.py", "gen/deep/api.py"}))
    for pattern in ("gen/**", "src/**/gen/**", "**/gen/**"):
        assert_that(path_matches_glob(path="gen", pattern=pattern)).is_false()
        assert_that(path_matches_glob(path="src/gen", pattern=pattern)).is_false()
    assert_that(path_matches_glob(path="gen/api.py", pattern="gen/**")).is_true()
    assert_that(path_matches_glob(path="gen/a/b.py", pattern="gen/**")).is_true()


@pytest.mark.parametrize(
    "nested",
    [
        "[[:nosuch:]]*.py -linguist-generated\n",
        "[co]re[.py -linguist-generated\n",
    ],
    ids=["unknown-class", "unclosed-bracket"],
)
def test_a_bracket_git_cannot_read_leaves_its_directory_in_the_review(
    nested: str,
) -> None:
    """A pattern the matcher does not follow is unknown, never "no match"."""
    marked = generated_attribute_paths(
        attributes={"": "gen/** linguist-generated\n", "gen/hand": nested},
        paths=["gen/api.py", "gen/hand/core.py"],
    )

    assert_that(marked).is_equal_to(frozenset({"gen/api.py"}))


@pytest.mark.parametrize("pattern", ["co\\re.py", "[abc", "[[:nosuch:]]", "[a\\]]"])
def test_a_pattern_the_matcher_does_not_follow_does_not_compile(pattern: str) -> None:
    """The caller is told, instead of being handed a matcher that guesses."""
    assert_that(compile_wildmatch(pattern=pattern)).is_none()


def test_git_precedence_holds_for_posix_classes_in_a_real_tree(repo: Path) -> None:
    """End to end: the hand-written files are reviewed, the generated one is not."""
    _write(
        repo,
        ".gitattributes",
        "gen/** linguist-generated\nout/** linguist-generated\n",
    )
    _write(repo, "gen/.gitattributes", "[[:alpha:]]*.py -linguist-generated\n")
    for path in ("gen/core.py", "gen/1api.py", "out"):
        _write(repo, path, "value = 1\n")
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "feature")
    for path in ("gen/core.py", "gen/1api.py", "out"):
        _write(repo, path, "value = 2\n")
    commit(repo, "head")

    context = scope_review_diff(
        context=collect_review_context(base="main"),
        ai_config=_CONFIG,
    )

    assert_that({file.path for file in context.changed_files}).is_equal_to(
        {"gen/core.py", "out"},
    )
    assert_that(
        {
            entry.path
            for entry in context.skipped_files
            if entry.reason is FileSkipReason.GENERATED
        },
    ).is_equal_to({"gen/1api.py"})
