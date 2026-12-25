"""Both report parsers frame JSON in surrounding text the same way (#3858)."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from assertpy import assert_that

from lintro.parsers.cargo_audit.cargo_audit_parser import extract_cargo_audit_payload
from lintro.parsers.json_report import NO_REPORT, decode_report
from lintro.parsers.oxlint.oxlint_parser import parse_oxlint_output_with_stats


def _cargo_audit_accepts(template: str) -> bool:
    """Report whether cargo-audit's parser accepts a framed clean report.

    Args:
        template: Text around the ``@`` placeholder for the report.

    Returns:
        Whether a usable report was extracted.
    """
    output = template.replace("@", '{"vulnerabilities": {"list": []}}')
    return extract_cargo_audit_payload(output) is not None


def _oxlint_accepts(template: str) -> bool:
    """Report whether Oxlint's parser accepts a framed clean report.

    Args:
        template: Text around the ``@`` placeholder for the report.

    Returns:
        Whether the report was read without a counted failure.
    """
    output = template.replace("@", '{"diagnostics": []}')
    return parse_oxlint_output_with_stats(output)[1] == 0


@pytest.mark.parametrize("accepts", [_cargo_audit_accepts, _oxlint_accepts])
@pytest.mark.parametrize(
    ("template", "accepted"),
    [
        ("@", True),
        ("  @\n", True),
        ("warning\n@\nDone.", True),
        ("[WARN]\n@", True),
        ("[INFO] fetching\n@", True),
        ("note [1]\n@", True),
        ("Using {config}\n@", True),
        ("@\n[WARN] slow", True),
        ("{", False),
        ("{broken @}", False),
        ("[@]", False),
        ("[\n@", False),
        ("@}", False),
        ("@\n@", False),
        ("@\n[]", False),
        ("[]\n@", False),
        ("[null] text\n@", False),
        ("[broken]\n@", False),
        ('["]", @]', False),
    ],
)
def test_report_framing(
    accepts: Callable[[str], bool],
    template: str,
    accepted: bool,
) -> None:
    """Prose may surround one report; malformed or ambiguous JSON is a failure.

    Args:
        accepts: Parser under test.
        template: Text around the report.
        accepted: Whether the report is unambiguous.
    """
    assert_that(accepts(template)).is_equal_to(accepted)


def test_prose_without_a_container_is_no_report() -> None:
    """Callers can tell missing JSON from malformed JSON."""
    assert_that(decode_report("just prose")).is_same_as(NO_REPORT)
