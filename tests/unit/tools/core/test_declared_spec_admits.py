"""Whether an installed version satisfies the spec a project declares (#3644).

Planning restores a declared companion whose installed version the
declaration does not allow, so a wrong "no" would run a project install on
every plan and a wrong "yes" would leave a drifted package in place.
"""

from __future__ import annotations

import pytest
from assertpy import assert_that

from lintro.tools.core.install_strategies.declared_spec import declared_spec_admits


@pytest.mark.parametrize(
    ("spec", "version", "expected"),
    [
        pytest.param("1.0.0", "1.0.0", True, id="exact-same"),
        pytest.param("1.0.0", "2.0.0", False, id="exact-other"),
        pytest.param("=v1.0.0", "1.0.0", True, id="exact-operator-and-v"),
        pytest.param("1.0.0+build.7", "1.0.0", True, id="exact-build-metadata"),
        pytest.param("^1.0.0", "1.9.3", True, id="caret-inside"),
        pytest.param("^1.0.0", "2.0.0", False, id="caret-past-ceiling"),
        pytest.param("^1.2.0", "1.1.9", False, id="caret-below-floor"),
        pytest.param("^0.2.0", "0.3.0", False, id="caret-zero-major"),
        pytest.param("~1.2.0", "1.2.9", True, id="tilde-inside"),
        pytest.param("~1.2.0", "1.3.0", False, id="tilde-past-ceiling"),
        pytest.param(">=1.0.0 <2.0.0", "2.0.0", False, id="bounded-exclusive"),
        pytest.param("<=2.0.0", "2.0.0", True, id="upper-inclusive"),
        pytest.param(">1.0.0", "1.0.0", False, id="lower-exclusive"),
        pytest.param("1.x || 3.x", "3.4.0", True, id="union-second"),
        pytest.param("1.x || 3.x", "2.4.0", False, id="union-neither"),
        pytest.param("1.0.0 - 1.4", "1.4.9", True, id="hyphen-partial-upper"),
        pytest.param("*", "9.9.9", True, id="any"),
        pytest.param("", "9.9.9", True, id="empty"),
    ],
)
def test_declared_spec_admits_reads_node_semver(
    spec: str,
    version: str,
    expected: bool,
) -> None:
    """Exact-compatible specs and ranges answer as node-semver would.

    Args:
        spec: Declared spec.
        version: Installed version.
        expected: Whether the spec allows the version.
    """
    assert_that(declared_spec_admits(spec, version)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("spec", "version"),
    [
        pytest.param("workspace:*", "1.0.0", id="workspace"),
        pytest.param("github:owner/repo", "1.0.0", id="git"),
        pytest.param("latest", "1.0.0", id="dist-tag"),
        pytest.param("^1.0.0", "1.2.0-rc.1", id="prerelease-installed"),
        pytest.param("^1.0.0", "not-a-version", id="unreadable-installed"),
        pytest.param("1.x.5", "1.0.5", id="unreadable-range"),
    ],
)
def test_declared_spec_admits_says_when_it_cannot_tell(
    spec: str,
    version: str,
) -> None:
    """Opaque specs and versions outside the release grammar give None.

    Args:
        spec: Declared spec.
        version: Installed version.
    """
    assert_that(declared_spec_admits(spec, version)).is_none()
