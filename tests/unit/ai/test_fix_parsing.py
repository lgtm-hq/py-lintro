"""Tests for parse_fix_response, parse_batch_response, and generate_diff."""

from __future__ import annotations

import json
import sys

import pytest
from assertpy import assert_that

from lintro.ai.cli_schemas import FIX_BATCH_KEY
from lintro.ai.enums import ConfidenceLevel, RiskLevel
from lintro.ai.fix_parsing import (
    AIFixParseError,
    generate_diff,
    parse_batch_response,
    parse_fix_response,
)
from lintro.ai.metadata import suggestion_to_payload
from lintro.ai.models import AIFixSuggestion

#: One batch entry in the shape the CLI fix schema requires (#2573).
_BATCH_ENTRY = {
    "line": 5,
    "code": "E501",
    "original_code": "old",
    "suggested_code": "new",
    "explanation": "Fix",
    "confidence": "high",
    "risk_level": "safe-style",
}


@pytest.mark.parametrize("shape", ["single", "bare-batch", "wrapped-batch"])
def test_json_integer_decode_errors_keep_context_and_cause(
    shape: str,
    oversized_json_integer: str,
) -> None:
    """Real decoder failures are contextual; ordinary integers still parse."""
    template = json.dumps(
        {**_BATCH_ENTRY, "line": "INTEGER", "explanation": "private-response-marker"},
    )
    if shape != "single":
        template = "[" + template + "]"
    if shape == "wrapped-batch":
        template = '{"fixes": ' + template + "}"
    content = template.replace('"INTEGER"', oversized_json_integer)
    limit = sys.get_int_max_str_digits()

    def parse(content: str) -> AIFixSuggestion | None:
        if shape == "single":
            return parse_fix_response(content, "integer.py", 10, "E501")
        return parse_batch_response(content, "integer.py")[0]

    context = (
        "Invalid JSON in AI fix response for integer.py:10"
        if shape == "single"
        else "Invalid JSON in batch AI response for integer.py"
    )
    with pytest.raises(AIFixParseError) as error:
        parse(content)

    assert_that(error.value.__cause__).is_type_of(ValueError)
    (
        assert_that(str(error.value))
        .is_equal_to(context)
        .does_not_contain(oversized_json_integer)
        .does_not_contain("private-response-marker")
    )
    assert_that(sys.get_int_max_str_digits()).is_equal_to(limit)

    suggestion = parse(template.replace('"INTEGER"', "17"))
    if suggestion is None:
        pytest.fail("Expected a suggestion with an ordinary JSON integer")
    assert_that(suggestion.line).is_equal_to(10 if shape == "single" else 17)
    assert_that(suggestion.suggested_code).is_equal_to("new")

    with pytest.raises(AIFixParseError) as malformed:
        parse(template.replace('"INTEGER"', "?"))
    assert_that(malformed.value.__cause__).is_type_of(json.JSONDecodeError)
    assert_that(str(malformed.value)).is_equal_to(context)


# ---------------------------------------------------------------------------
# generate_diff
# ---------------------------------------------------------------------------


def test_generate_diff_generates_unified_diff():
    """Verify unified diff output contains expected file headers and change markers."""
    diff = generate_diff("test.py", "old code\n", "new code\n")
    assert_that(diff).contains("a/test.py")
    assert_that(diff).contains("b/test.py")
    assert_that(diff).contains("-old code")
    assert_that(diff).contains("+new code")


def test_generate_diff_no_diff_for_identical():
    """Verify that identical content produces an empty diff string."""
    diff = generate_diff("test.py", "same\n", "same\n")
    assert_that(diff).is_equal_to("")


# ---------------------------------------------------------------------------
# parse_fix_response
# ---------------------------------------------------------------------------


def test_parse_fix_response_valid_response():
    """Valid JSON is parsed into a fix suggestion with correct fields."""
    content = json.dumps(
        {
            "original_code": "assert x > 0",
            "suggested_code": "if not x > 0:\n    raise ValueError",
            "explanation": "Replace assert",
            "confidence": "high",
        },
    )
    result = parse_fix_response(content, "main.py", 10, "B101")
    if result is None:
        pytest.fail("Expected a suggestion for a non-empty patch")
    assert_that(result.file).is_equal_to("main.py")
    assert_that(result.confidence).is_equal_to("high")
    assert_that(result.diff).is_not_empty()


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[1, 2]",
        '"just a string"',
        "42",
        "null",
        "{}",
        '{"original_code": "old"}',
        '{"original_code": null, "suggested_code": "new"}',
        '{"original_code": "old", "suggested_code": []}',
    ],
)
def test_parse_fix_response_rejects_malformed_responses(content):
    """Broken JSON, wrong shapes, and missing or non-string code raise."""
    with pytest.raises(AIFixParseError) as exc_info:
        parse_fix_response(content, "main.py", 10, "B101")
    assert_that(str(exc_info.value)).contains("main.py:10")


@pytest.mark.parametrize(
    "value",
    [{}, {"text": "same"}, [], ["same"]],
    ids=["empty-mapping", "mapping", "empty-list", "list"],
)
@pytest.mark.parametrize("pairing", ["empty-original", "empty-suggested", "identical"])
def test_single_validates_snippets_before_empty_or_noop_filtering(value, pairing):
    """Structured lookalikes fail the response; matched string controls are absent."""
    fields = {
        "original_code": "" if pairing == "empty-original" else value,
        "suggested_code": "" if pairing == "empty-suggested" else value,
    }

    with pytest.raises(AIFixParseError) as error:
        parse_fix_response(json.dumps(fields), "single.py", 17, "B101")

    assert_that(str(error.value)).is_equal_to(
        "AI fix code fields must be strings for single.py:17",
    )
    string_control = {
        "original_code": "" if pairing == "empty-original" else "same",
        "suggested_code": "" if pairing == "empty-suggested" else "same",
    }
    assert_that(
        parse_fix_response(json.dumps(string_control), "single.py", 17, "B101"),
    ).is_none()


def test_parse_fix_response_identical_code():
    """Verify that identical original and suggested code returns None."""
    content = json.dumps(
        {
            "original_code": "x = 1",
            "suggested_code": "x = 1",
            "explanation": "No change",
            "confidence": "high",
        },
    )
    result = parse_fix_response(content, "main.py", 10, "B101")
    assert_that(result).is_none()


def test_parse_fix_response_empty_original():
    """Verify that an empty original_code field returns None."""
    content = json.dumps(
        {
            "original_code": "",
            "suggested_code": "new code",
            "explanation": "Fix",
            "confidence": "medium",
        },
    )
    result = parse_fix_response(content, "main.py", 10, "B101")
    assert_that(result).is_none()


def test_parse_fix_response_empty_suggested():
    """Verify that an empty suggested_code field returns None."""
    content = json.dumps(
        {
            "original_code": "old code",
            "suggested_code": "",
            "explanation": "Fix",
            "confidence": "medium",
        },
    )
    result = parse_fix_response(content, "main.py", 10, "B101")
    assert_that(result).is_none()


def test_parse_fix_response_extracts_risk_level():
    """parse_fix_response should populate risk_level from the JSON payload."""
    content = json.dumps(
        {
            "original_code": "assert x > 0",
            "suggested_code": "if not x > 0:\n    raise ValueError",
            "explanation": "Replace assert",
            "confidence": "high",
            "risk_level": "safe-style",
        },
    )
    result = parse_fix_response(content, "main.py", 10, "B101")
    if result is None:
        pytest.fail("Expected a suggestion for a non-empty patch")
    assert_that(result.risk_level).is_same_as(RiskLevel.SAFE_STYLE)


def test_parse_fix_response_risk_level_defaults_to_empty():
    """When risk_level is absent from the JSON, the field should default to ''."""
    content = json.dumps(
        {
            "original_code": "assert x > 0",
            "suggested_code": "if not x > 0:\n    raise ValueError",
            "explanation": "Replace assert",
            "confidence": "high",
        },
    )
    result = parse_fix_response(content, "main.py", 10, "B101")
    if result is None:
        pytest.fail("Expected a suggestion for a non-empty patch")
    assert_that(result.risk_level).is_equal_to("")


def test_parse_fix_response_confidence_defaults_to_medium():
    """When confidence is absent from the JSON, the field should default to 'medium'."""
    content = json.dumps(
        {
            "original_code": "assert x > 0",
            "suggested_code": "if not x > 0:\n    raise ValueError",
            "explanation": "Replace assert",
        },
    )
    result = parse_fix_response(content, "main.py", 10, "B101")
    if result is None:
        pytest.fail("Expected a suggestion for a non-empty patch")
    assert_that(result.confidence).is_equal_to("medium")


@pytest.mark.parametrize("shape", ["single", "batch", "wrapped"])
@pytest.mark.parametrize("metadata", [None, 42, False, [], {}])
def test_fix_metadata_defaults_survive_serialization(shape, metadata):
    """Null and non-string metadata use the same defaults as omitted fields."""
    entry = {
        "original_code": "x = 1",
        "suggested_code": "x = 2",
        "confidence": metadata,
        "explanation": metadata,
        "risk_level": metadata,
    }
    suggestions: list[AIFixSuggestion | None] = []
    if shape == "single":
        suggestions.append(parse_fix_response(json.dumps(entry), "main.py", 1, "B101"))
    else:
        payload = [entry] if shape == "batch" else {FIX_BATCH_KEY: [entry]}
        suggestions.extend(parse_batch_response(json.dumps(payload), "main.py"))

    assert_that(suggestions).is_length(1)
    suggestion = suggestions[0]
    if suggestion is None:
        pytest.fail("Expected a suggestion for a non-empty patch")
    assert_that(suggestion.confidence).is_same_as(ConfidenceLevel.MEDIUM)
    assert_that(suggestion.explanation).is_equal_to("")
    assert_that(suggestion.risk_level).is_equal_to("")
    payload = suggestion_to_payload(suggestion).to_dict()
    assert_that(list(payload.values())).does_not_contain(None)
    assert_that(json.loads(json.dumps(payload))).contains_entry(
        {"confidence": "medium"},
        {"explanation": ""},
        {"risk_level": ""},
    )


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("padded_uppercase", [False, True])
@pytest.mark.parametrize("confidence", list(ConfidenceLevel))
@pytest.mark.parametrize("risk", list(RiskLevel))
def test_fix_metadata_uses_existing_enums(batch, padded_uppercase, confidence, risk):
    """Recognized labels normalize case and whitespace, preserving explanation."""
    entry = {
        "original_code": "x = 1",
        "suggested_code": "x = 2",
        "confidence": (
            f" {confidence.value.upper()} " if padded_uppercase else confidence
        ),
        "risk_level": f" {risk.value.upper()} " if padded_uppercase else risk,
        "explanation": "Change the value",
    }
    result: AIFixSuggestion | None
    if batch:
        result = parse_batch_response(json.dumps([entry]), "main.py")[0]
    else:
        result = parse_fix_response(json.dumps(entry), "main.py", 1, "B101")
    if result is None:
        pytest.fail("Expected a suggestion for a non-empty patch")
    assert_that(result.confidence).is_same_as(confidence)
    assert_that(result.risk_level).is_same_as(risk)
    assert_that(result.explanation).is_equal_to("Change the value")


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("label", ["", "unknown", "garbage", " \t "])
def test_unknown_metadata_labels_stay_low_confidence_and_unclassified(batch, label):
    """Unrecognized strings cannot become medium-confidence or safe-risk claims."""
    entry = {
        "original_code": "old",
        "suggested_code": "new",
        "confidence": label,
        "risk_level": label,
    }
    suggestion: AIFixSuggestion | None
    if batch:
        suggestion = parse_batch_response(json.dumps([entry]), "main.py")[0]
    else:
        suggestion = parse_fix_response(json.dumps(entry), "main.py", 1, "B101")
    if suggestion is None:
        pytest.fail("Expected a suggestion for a non-empty patch")
    assert_that(suggestion.confidence).is_same_as(ConfidenceLevel.LOW)
    assert_that(suggestion.risk_level).is_equal_to("")
    assert_that(suggestion_to_payload(suggestion).to_dict()).contains_entry(
        {"confidence": "low"},
        {"risk_level": ""},
    )


# ---------------------------------------------------------------------------
# parse_batch_response
# ---------------------------------------------------------------------------


def test_parse_batch_response_valid():
    """Valid batch JSON array is parsed into suggestions."""
    content = json.dumps(
        [
            {
                "line": 5,
                "code": "E501",
                "original_code": "old",
                "suggested_code": "new",
                "explanation": "Fix",
                "confidence": "high",
                "risk_level": "safe-style",
            },
        ],
    )
    result = parse_batch_response(content, "test.py")
    assert_that(result).is_length(1)
    assert_that(result[0].line).is_equal_to(5)
    assert_that(result[0].code).is_equal_to("E501")
    assert_that(result[0].risk_level).is_equal_to("safe-style")


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        '{"key": "value"}',
        "null",
        "42",
        '{"fixes": null}',
        '{"fixes": {"line": 5}}',
    ],
)
def test_parse_batch_response_rejects_malformed_containers(content):
    """Malformed containers raise rather than reporting measured absence."""
    assert_that(parse_batch_response).raises(AIFixParseError).when_called_with(
        content,
        "test.py",
    )


@pytest.mark.parametrize(
    "item",
    [
        "not a dict",
        None,
        {},
        {"original_code": "code"},
        {"original_code": 123, "suggested_code": ["list"]},
    ],
)
def test_parse_batch_response_rejects_malformed_entries(item):
    """A malformed entry fails even a batch containing another valid fix."""
    content = json.dumps([_BATCH_ENTRY, item])
    assert_that(parse_batch_response).raises(AIFixParseError).when_called_with(
        content,
        "test.py",
    )


@pytest.mark.parametrize(
    "original,suggested",
    [
        ("same", "same"),
        ("", "new"),
        ("old", ""),
        ("", ""),
    ],
)
def test_parse_batch_response_skips_empty_or_identical_code(original, suggested):
    """Empty and no-op patches are valid but offer no useful suggestion."""
    content = json.dumps(
        [
            {
                "line": 1,
                "code": "E501",
                "original_code": original,
                "suggested_code": suggested,
                "explanation": "No change",
                "confidence": "high",
            },
        ],
    )
    result = parse_batch_response(content, "test.py")
    assert_that(result).is_empty()


def test_parse_batch_response_coerces_line_and_code():
    """Coerce numeric codes while defaulting null codes and invalid lines."""
    content = json.dumps(
        [
            {
                "line": "7",
                "code": 123,
                "original_code": "old",
                "suggested_code": "new",
            },
            {
                "line": "notanint",
                "code": None,
                "original_code": "old2",
                "suggested_code": "new2",
            },
        ],
    )
    result = parse_batch_response(content, "test.py")
    assert_that(result).is_length(2)
    # Numeric string coerced to int
    assert_that(result[0].line).is_equal_to(7)
    assert_that(result[0].code).is_equal_to("123")
    # Non-numeric string falls back to 0
    assert_that(result[1].line).is_equal_to(0)
    assert_that(result[1].code).is_equal_to("")
    assert_that(suggestion_to_payload(result[1]).to_dict()).contains_entry({"code": ""})


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(
    "line,expected",
    [
        pytest.param(True, True, id="true-stays-bool"),
        pytest.param(False, False, id="false-stays-bool"),
        pytest.param(7.9, 7, id="positive-fraction"),
        pytest.param(-7.9, -7, id="negative-fraction"),
        pytest.param(0.9, 0, id="positive-fraction-below-one"),
        pytest.param(-0.9, 0, id="negative-fraction-above-minus-one"),
    ],
)
def test_batch_legacy_line_conversion_preserves_type_and_value(wrapped, line, expected):
    """Keep bool identity and truncation toward zero as compatibility behavior."""
    entries = [{**_BATCH_ENTRY, "line": line}]
    payload = {FIX_BATCH_KEY: entries} if wrapped else entries

    result = parse_batch_response(json.dumps(payload), "legacy.py")

    assert_that(result).is_length(1)
    assert_that(result[0].line).is_type_of(type(expected)).is_equal_to(expected)
    assert_that(result[0].suggested_code).is_equal_to("new")
    assert_that(result[0].diff).contains("-old", "+new")


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(
    "code,expected",
    [
        pytest.param(True, "True", id="true"),
        pytest.param(False, "False", id="false"),
        pytest.param(1.25, "1.25", id="fraction"),
        pytest.param(float("nan"), "nan", id="nan"),
        pytest.param(float("inf"), "inf", id="infinity"),
        pytest.param(float("-inf"), "-inf", id="negative-infinity"),
        pytest.param("", "", id="blank-string"),
        pytest.param(" E501 ", " E501 ", id="padded-string"),
    ],
)
def test_batch_legacy_scalar_rule_codes_survive_serialization(wrapped, code, expected):
    """Legacy scalar codes use Python spelling and preserve string whitespace."""
    entries = [{**_BATCH_ENTRY, "code": code}]
    payload = {FIX_BATCH_KEY: entries} if wrapped else entries

    result = parse_batch_response(json.dumps(payload), "scalar.py")

    assert_that(result).is_length(1)
    assert_that(result[0].code).is_type_of(str).is_equal_to(expected)
    serialized = json.loads(json.dumps(suggestion_to_payload(result[0]).to_dict()))
    assert_that(serialized).contains_entry({"code": expected})


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("invalid_first", [False, True])
@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e309", "-1e309"])
def test_batch_nonfinite_line_rejects_every_entry(wrapped, invalid_first, number):
    """Non-finite JSON numbers fail the batch with a contextual parse error."""
    invalid = json.dumps({**_BATCH_ENTRY, "line": "NONFINITE"}).replace(
        '"NONFINITE"',
        number,
    )
    entries = [invalid, json.dumps(_BATCH_ENTRY)]
    if not invalid_first:
        entries.reverse()
    content = "[" + ",".join(entries) + "]"
    if wrapped:
        content = '{"fixes": ' + content + "}"

    with pytest.raises(AIFixParseError) as error:
        parse_batch_response(content, "nonfinite.py")

    assert_that(str(error.value)).contains("line", "nonfinite.py")


@pytest.mark.parametrize("field", ["code", "original_code", "suggested_code"])
@pytest.mark.parametrize("value", [{}, {"text": "E501"}, [], ["E501"]])
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("invalid_first", [False, True])
def test_batch_structured_codes_and_snippets_reject_every_entry(
    field,
    value,
    wrapped,
    invalid_first,
):
    """Structured fields reject the whole batch in either entry order or wrapper."""
    entries = [{**_BATCH_ENTRY, field: value}, _BATCH_ENTRY]
    if not invalid_first:
        entries.reverse()
    payload = {FIX_BATCH_KEY: entries} if wrapped else entries

    with pytest.raises(AIFixParseError) as error:
        parse_batch_response(json.dumps(payload), "structured.py")

    assert_that(str(error.value)).contains("code", "structured.py")


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("candidate_first", [False, True])
@pytest.mark.parametrize("value", [{}, {"text": "same"}, [], ["same"]])
@pytest.mark.parametrize("pairing", ["empty-original", "empty-suggested", "identical"])
def test_batch_validates_snippet_types_before_empty_or_noop_filtering(
    wrapped,
    candidate_first,
    value,
    pairing,
):
    """Reject structured absence lookalikes while preserving string controls."""
    original = "" if pairing == "empty-original" else value
    suggested = "" if pairing == "empty-suggested" else value
    candidate = {
        **_BATCH_ENTRY,
        "line": 17,
        "original_code": original,
        "suggested_code": suggested,
    }
    entries = [candidate, _BATCH_ENTRY]
    if not candidate_first:
        entries.reverse()
    payload = {FIX_BATCH_KEY: entries} if wrapped else entries

    with pytest.raises(AIFixParseError) as error:
        parse_batch_response(json.dumps(payload), "ordering.py")

    assert_that(str(error.value)).contains(
        "code fields must be strings",
        "ordering.py:17",
    )

    # Build a separate payload: string absence is skipped, and the valid fix survives.
    string_candidate = {
        **candidate,
        "original_code": "" if pairing == "empty-original" else "same",
        "suggested_code": "" if pairing == "empty-suggested" else "same",
    }
    string_entries = [string_candidate, _BATCH_ENTRY]
    if not candidate_first:
        string_entries.reverse()
    string_payload = {FIX_BATCH_KEY: string_entries} if wrapped else string_entries
    result = parse_batch_response(json.dumps(string_payload), "ordering.py")

    assert_that(result).is_length(1)
    assert_that(result[0].original_code).is_equal_to("old")
    assert_that(result[0].suggested_code).is_equal_to("new")
    assert_that(result[0].diff).contains("-old", "+new")


def test_parse_batch_response_accepts_the_wrapped_cli_schema_object():
    """The object the CLI schema now requests is unwrapped (#2573).

    ``FIX_BATCH_CLI_SCHEMA`` wraps the array in an object because the CLI
    transport rejects an array at the root, so this is the shape every CLI
    ``--fix`` response now arrives in.
    """
    content = json.dumps({FIX_BATCH_KEY: [_BATCH_ENTRY]})

    result = parse_batch_response(content, "test.py")

    assert_that(result).is_length(1)
    assert_that(result[0].line).is_equal_to(5)
    assert_that(result[0].suggested_code).is_equal_to("new")


def test_parse_batch_response_still_accepts_a_bare_array():
    """Older transcripts and caches hold a bare array and must still parse."""
    content = json.dumps([_BATCH_ENTRY])

    result = parse_batch_response(content, "test.py")

    assert_that(result).is_length(1)
    assert_that(result[0].line).is_equal_to(5)


@pytest.mark.parametrize("content", ["[]", '{"fixes": []}'])
def test_parse_batch_response_accepts_empty_arrays(content):
    """Explicit empty arrays remain a valid measured absence of fixes."""
    assert_that(parse_batch_response(content, "test.py")).is_empty()
