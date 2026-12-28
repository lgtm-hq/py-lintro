"""Tests for AI secrets scanning and redaction."""

from __future__ import annotations

import pytest
from assertpy import assert_that

from lintro.ai.secrets import (
    count_redactions,
    redact_secrets,
    redact_secrets_with_position,
    redacted_line_indices,
    scan_for_secrets,
)

# -- scan_for_secrets: no secrets ---------------------------------------------


def test_no_secrets_in_clean_code() -> None:
    """Clean code with no secrets returns empty list."""
    text = "def hello():\n    return 'world'\n"
    assert_that(scan_for_secrets(text)).is_empty()


def test_empty_string_no_secrets() -> None:
    """Empty string returns no secrets."""
    assert_that(scan_for_secrets("")).is_empty()


def test_normal_variable_assignments() -> None:
    """Normal variable assignments are not flagged."""
    text = "name = 'Alice'\ncount = 42\npath = '/usr/local'\n"
    assert_that(scan_for_secrets(text)).is_empty()


# -- scan_for_secrets: pattern detection (parametrized) -----------------------


#: A segmented Anthropic-style key, assembled at runtime so no credential-shaped
#: literal is committed (secret scanners flag the literal form).
_SEGMENTED_ANTHROPIC_KEY = "sk-" + "ant-" + "api03-" + "A" * 24


@pytest.mark.parametrize(
    ("description", "text", "expected_pattern"),
    [
        (
            "api_key assignment",
            "api_key = 'ABCDEFGHIJKLMNOPQRST1234567890'\n",
            "api",
        ),
        (
            "apikey no separator",
            "apikey = 'ABCDEFGHIJKLMNOPQRST1234567890'\n",
            "api",
        ),
        (
            "api-key header",
            "api-key: ABCDEFGHIJKLMNOPQRST1234567890\n",
            "api",
        ),
        (
            "API_KEY uppercase",
            "API_KEY = 'ABCDEFGHIJKLMNOPQRST1234567890'\n",
            "api",
        ),
        (
            "password assignment",
            "password = 'super_secret_password_123'\n",
            "secret",
        ),
        (
            "PASSWORD uppercase",
            "PASSWORD = 'super_secret_password_123'\n",
            "secret",
        ),
        (
            "passwd assignment",
            "passwd = 'my_password_here'\n",
            "secret",
        ),
        (
            "secret assignment",
            "secret = 'a_very_secret_value'\n",
            "secret",
        ),
        (
            "token assignment",
            "token = 'abcdefghijklmnopqrst1234567890'\n",
            "secret",
        ),
        (
            "AWS access key ID",
            "aws_access_key_id = 'AKIAIOSFODNN7EXAMPLE'\n",
            "AWS",
        ),
        (
            "AWS secret access key",
            "aws_secret_access_key = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'\n",
            "AWS",
        ),
        (
            "GitHub PAT",
            "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij\n",
            "ghp_",
        ),
        (
            "OpenAI key",
            "sk-abcdefghijklmnopqrstuvwxyz\n",
            "sk-",
        ),
        (
            "segmented Anthropic key",
            f"{_SEGMENTED_ANTHROPIC_KEY}\n",
            "sk-",
        ),
        (
            "RSA private key",
            (
                "-----BEGIN RSA PRIVATE KEY-----\n"
                "MIIEpAIBAAKCAQEA...\n"
                "-----END RSA PRIVATE KEY-----\n"
            ),
            "private key",
        ),
        (
            "EC private key",
            (
                "-----BEGIN EC PRIVATE KEY-----\n"
                "MIIEpAIBAAKCAQEA...\n"
                "-----END EC PRIVATE KEY-----\n"
            ),
            "private key",
        ),
        (
            "generic private key",
            (
                "-----BEGIN PRIVATE KEY-----\n"
                "MIIEpAIBAAKCAQEA...\n"
                "-----END PRIVATE KEY-----\n"
            ),
            "private key",
        ),
    ],
    ids=[
        "api_key",
        "apikey",
        "api-key",
        "API_KEY",
        "password",
        "PASSWORD",
        "passwd",
        "secret",
        "token",
        "aws-access-key",
        "aws-secret-key",
        "github-pat",
        "openai-key",
        "segmented-anthropic-key",
        "rsa-private-key",
        "ec-private-key",
        "generic-private-key",
    ],
)
def test_detects_secret_pattern(
    description: str,
    text: str,
    expected_pattern: str,
) -> None:
    """Detects {description} and description mentions pattern type."""
    result = scan_for_secrets(text)
    assert_that(result).is_not_empty()
    assert_that(result[0].lower()).contains(expected_pattern.lower())


# -- scan_for_secrets: negative cases -----------------------------------------


@pytest.mark.parametrize(
    ("description", "text"),
    [
        ("short password", "password = 'short'\n"),
        ("short ghp_ prefix", "ghp_short\n"),
        ("short sk- prefix", "sk-short\n"),
        ("short segmented sk- prefix", "sk-ant-api03-short\n"),
    ],
    ids=["short-password", "short-ghp", "short-sk", "short-segmented-sk"],
)
def test_does_not_detect_short_values(description: str, text: str) -> None:
    """Short values ({description}) are not flagged as secrets."""
    assert_that(scan_for_secrets(text)).is_empty()


# -- scan_for_secrets: multiple detections -------------------------------------


def test_detects_multiple_secrets() -> None:
    """Multiple different secret types are all detected."""
    text = (
        "api_key = 'ABCDEFGHIJKLMNOPQRST1234567890'\n"
        "password = 'super_secret_password_123'\n"
        "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij\n"
    )
    result = scan_for_secrets(text)
    assert_that(result).is_length(3)


# -- redact_secrets ------------------------------------------------------------


def test_redact_clean_text_unchanged() -> None:
    """Text without secrets is returned unchanged."""
    text = "def hello():\n    return 'world'\n"
    assert_that(redact_secrets(text)).is_equal_to(text)


@pytest.mark.parametrize(
    ("description", "text", "forbidden_substring"),
    [
        (
            "API key",
            "api_key = 'ABCDEFGHIJKLMNOPQRST1234567890'\n",
            "ABCDEFGHIJKLMNOPQRST",
        ),
        (
            "password",
            "password = 'super_secret_password_123'\n",
            "super_secret_password_123",
        ),
        (
            "GitHub PAT",
            # nosemgrep: detected-github-token
            "token = ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij\n",
            "ghp_ABCDEFGHIJ",
        ),
        (
            "OpenAI key",
            "key = sk-abcdefghijklmnopqrstuvwxyz\n",
            "sk-abcdefghij",
        ),
        (
            "segmented Anthropic key",
            f"key = {_SEGMENTED_ANTHROPIC_KEY}\n",
            "api03",
        ),
        (
            "RSA private key",
            (
                "-----BEGIN RSA PRIVATE KEY-----\n"
                "MIIEpAIBAAKCAQEA...\n"
                "-----END RSA PRIVATE KEY-----\n"
            ),
            "BEGIN RSA PRIVATE KEY",
        ),
    ],
    ids=[
        "api-key",
        "password",
        "github-pat",
        "openai-key",
        "segmented-anthropic-key",
        "private-key",
    ],
)
def test_redact_replaces_secret(
    description: str,
    text: str,
    forbidden_substring: str,
) -> None:
    """Redaction of {description} replaces value with [REDACTED]."""
    result = redact_secrets(text)
    assert_that(result).contains("[REDACTED]")
    assert_that(result).does_not_contain(forbidden_substring)


def test_redact_multiple_secrets() -> None:
    """Multiple secrets are all redacted."""
    text = (
        "api_key = 'ABCDEFGHIJKLMNOPQRST1234567890'\n"
        "password = 'super_secret_password_123'\n"
        "normal_var = 42\n"
    )
    result = redact_secrets(text)
    assert_that(result).contains("[REDACTED]")
    assert_that(result).contains("normal_var = 42")
    assert_that(result).does_not_contain("ABCDEFGHIJKLMNOPQRST")
    assert_that(result).does_not_contain("super_secret_password_123")


def test_redact_preserves_surrounding_text() -> None:
    """Redaction preserves non-secret text around the match."""
    text = "# config\napi_key = 'ABCDEFGHIJKLMNOPQRST1234567890'\n# end\n"
    result = redact_secrets(text)
    assert_that(result).contains("# config")
    assert_that(result).contains("# end")
    assert_that(result).contains("[REDACTED]")


def test_empty_string_redact() -> None:
    """Empty string returns empty string."""
    assert_that(redact_secrets("")).is_equal_to("")


# -- masked keys quoted by a provider's 401 (#2780) ----------------------------

#: Synthetic pieces of a masked key, joined at runtime.
_MASK = "*" * 24
_MASK_TAIL = "Zq" + "7X"
_MASKED_KEY = "sk-" + "proj-" + _MASK + _MASK_TAIL


@pytest.mark.parametrize(
    "masked",
    [
        _MASKED_KEY,
        "sk-" + "***" + _MASK_TAIL,
        "sk-" + "ab_C-d" + _MASK + "Z_q-" + "7X",
        "sk-" + "ant-" + "api03-" + "A" * 24 + _MASK + _MASK_TAIL,
        "sk-" + "proj-" + "****…****" + _MASK_TAIL,
        "sk-" + "proj-" + "****...****" + _MASK_TAIL,
        "sk-" + "proj-" + "****…" + _MASK_TAIL,
        "sk-" + "proj-" + "****..." + _MASK_TAIL,
        "sk-" + "proj-" + r"****\u2026" + _MASK_TAIL,
        "sk-" + _MASK + ".7X",
        "sk-" + "A" * 150 + _MASK + _MASK_TAIL,
        "sk-" + "ab" + _MASK + "cd" + _MASK + _MASK_TAIL,
        "sk-" + "abcd" + _MASK,
        "ghp_" + _MASK + _MASK_TAIL,
    ],
    ids=[
        "segmented",
        "short-mask",
        "punctuated-parts",
        "long-visible-head",
        "ellipsis",
        "dotted-ellipsis",
        "ellipsis-before-tail",
        "dots-before-tail",
        "json-ellipsis",
        "period-in-tail",
        "extended-head",
        "two-masks",
        "no-tail",
        "github",
    ],
)
def test_redact_replaces_the_whole_masked_key(masked: str) -> None:
    """A masked key is replaced as one token: head, mask and tail."""
    text = f"Incorrect API key provided: {masked} was rejected"

    assert_that(count_redactions(text)).is_equal_to(
        ("Incorrect API key provided: [REDACTED] was rejected", 1),
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("", ". You can find your key online."),
        ("'", "', 'code': 'invalid_api_key'"),
        ('{"message": "key ', '"}'),
        ("(", "), retry"),
        ("`", "`:"),
        ("<", ">"),
        ("Bearer ", "\nnext line"),
        ("**", "**"),
        ("api_key=", "&user=x"),
        (r"first\n", r"\nlast"),
        ("%20", "%20"),
        (r"\u0027", r"\u0027"),
        ("%3D", "&next"),
        ("%22", "%22"),
        (r"\u003c", r"\u003e"),
        (r"\x27", r"\x27"),
    ],
    ids=[
        "sentence",
        "quoted",
        "json",
        "parentheses",
        "code",
        "brackets",
        "bearer",
        "markdown",
        "query",
        "newline",
        "url-space",
        "unicode-quote",
        "url-equals",
        "url-quote",
        "unicode-angle",
        "hex-quote",
    ],
)
def test_redact_masked_key_keeps_adjacent_punctuation(
    before: str,
    after: str,
) -> None:
    """Only the token goes; what touches it on either side stays."""
    assert_that(redact_secrets(f"{before}{_MASKED_KEY}{after}")).is_equal_to(
        f"{before}[REDACTED]{after}",
    )


@pytest.mark.parametrize(
    "text",
    [
        "task-****done and disk-***full",
        "***sk-learn*** is a package",
        "**sk-learn** and sk-*glob and sk-**kwargs",
        "a **** b ****" + _MASK_TAIL,
        "sk-proj- **** separate words",
    ],
    ids=["inside-word", "bold-italic", "short-runs", "no-prefix", "spaced"],
)
def test_redact_leaves_text_that_only_resembles_a_masked_key(text: str) -> None:
    """Asterisks and ``sk-`` alone do not make a masked key."""
    assert_that(redact_secrets(text)).is_equal_to(text)


def test_redact_masked_key_maps_positions_before_inside_and_after() -> None:
    """A diagnostic offset stays on the same text around a masked key."""
    prefix, suffix = "bad key ", " at END"
    text = f"{prefix}{_MASKED_KEY}{suffix}"
    expected = f"{prefix}[REDACTED]{suffix}"

    for position, mapped in (
        (3, 3),
        (text.index(_MASK_TAIL), len(prefix)),
        (text.index("END"), expected.index("END")),
    ):
        assert_that(redact_secrets_with_position(text, position)).is_equal_to(
            (expected, mapped),
        )


def test_redacted_line_indices_marks_the_masked_key_line() -> None:
    """Only the line holding the masked key is reported as scrubbed."""
    lines = ["error:", f"key {_MASKED_KEY}.", "done"]

    assert_that(redacted_line_indices(lines)).is_equal_to(frozenset({1}))


def test_repeated_prefixes_without_a_mask_are_unchanged() -> None:
    """Repeated prefixes with no mask do not blow up the scan."""
    text = "sk-_" * 50_000

    assert_that(redact_secrets(text)).is_equal_to(text)
