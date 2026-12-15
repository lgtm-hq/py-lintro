"""Scrub credential values, not whole statements (#3485).

A keyed secret keeps its key, separator and quotes, and only a literal value
is replaced; an assignment from code (an attribute, a call, a name) carries no
secret and reaches the model unchanged. Credential-shaped values are built at
runtime so no committed literal trips a secret scanner.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.fix import generate_fixes
from lintro.ai.secrets import (
    REDACTED_MARKER,
    count_redactions,
    redact_secrets,
    redacted_line_indices,
    scan_for_secrets,
)
from lintro.ai.transcript import TranscriptDirection, TranscriptWriter
from tests.unit.ai.conftest import MockAIProvider, MockIssue

#: A 30-character API-key-shaped value (letters and digits, no underscore).
_KEY_VALUE = "ABCDEFGHIJ" + "KLMNOPQRST" + "1234567890"
#: A JWT-shaped dotted value: three generated segments.
_JWT_VALUE = ".".join(
    (
        "eyJhbGciOiJIUzI1" + "NiIsInR5cCI6IkpXVCJ9",
        "eyJzdWIiOiIxMjM0" + "NTY3ODkwIn0",
        "dozjgNryP4J3jVmN" + "Hl0w5N_XgL0n3I9P",
    ),
)
_GITHUB_PAT = "ghp_" + "ABCDEFGHIJKLMNOPQRSTUVWXYZ" + "abcdefghij"
_OPENAI_KEY = "sk-" + "abcdefghijklmnopqrstuvwxyz"
_PEM_BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
_PEM_END = "-----END " + "RSA PRIVATE KEY-----"
_PEM_BODY = "MIIEpAIBAAKCAQEA" + "nqZ2PZnHk1"


# -- code expressions are left alone -------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "password = parts.password",
        "token = get_token()",
        "secret = settings.secret",
        "pwd = os.getcwd()",
        'password = os.environ["DB_PASSWORD"]',
        'password = request.form["password"]',
        "    password=parts.password,",
        "connect(password=password_value)",
        "token = settings.github_access_token_value",
        "password = hunter_two",
    ],
    ids=[
        "attribute",
        "call",
        "settings-attribute",
        "method-call",
        "subscript",
        "subscript-string-key",
        "multiline-kwarg",
        "inline-kwarg",
        "long-dotted-name",
        "bare-identifier",
    ],
)
def test_code_expression_reaches_the_model_unchanged(line: str) -> None:
    """An assignment from an attribute, call or name is not scrubbed or flagged.

    Args:
        line: A keyed assignment whose value is a code expression.
    """
    assert_that(redact_secrets(line)).is_equal_to(line)
    assert_that(count_redactions(line)[1]).is_equal_to(0)
    assert_that(scan_for_secrets(line)).is_empty()


# -- literal values: only the value is replaced -------------------------------


@pytest.mark.parametrize(
    ("line", "expected", "secret"),
    [
        ('password = "hunter2"', 'password = "[REDACTED]"', "hunter2"),
        ("password = 'hunter2xyz'", "password = '[REDACTED]'", "hunter2xyz"),
        (
            'password = "correct horse battery staple"',
            'password = "[REDACTED]"',
            "horse",
        ),
        (
            f"api_key = '{_KEY_VALUE}'",
            "api_key = '[REDACTED]'",
            _KEY_VALUE,
        ),
        (
            f'    token: "{_KEY_VALUE}",',
            '    token: "[REDACTED]",',
            _KEY_VALUE,
        ),
        (
            "aws_secret_access_key = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'",
            "aws_secret_access_key = '[REDACTED]'",
            "wJalrXUtnFEMI",
        ),
        (
            'password = "hunter2xyz',
            'password = "[REDACTED]',
            "hunter2xyz",
        ),
    ],
    ids=[
        "short-double-quoted",
        "single-quoted",
        "passphrase-with-spaces",
        "api-key",
        "token-in-mapping",
        "aws-secret",
        "unterminated-quote",
    ],
)
def test_quoted_literal_keeps_key_and_quotes(
    line: str,
    expected: str,
    secret: str,
) -> None:
    """A quoted literal is replaced inside its quotes; the key stays.

    Args:
        line: A keyed assignment of a quoted literal.
        expected: The scrubbed line.
        secret: Part of the literal that must not survive.
    """
    result = redact_secrets(line)

    assert_that(result).is_equal_to(expected)
    assert_that(result).does_not_contain(secret)
    assert_that(count_redactions(line)[1]).is_equal_to(1)
    assert_that(scan_for_secrets(line)).is_not_empty()


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"API_KEY={_KEY_VALUE}", "API_KEY=[REDACTED]"),
        (f"export API_KEY={_KEY_VALUE}", "export API_KEY=[REDACTED]"),
        ("+DB_PASSWORD=hunter2xyz", "+DB_PASSWORD=[REDACTED]"),
        ("DB_PASSWORD=parts.password", "DB_PASSWORD=[REDACTED]"),
        ("password: hunter2xyz", "password: [REDACTED]"),
        ("  - password: hunter2xyz # prod", "  - password: [REDACTED] # prod"),
        (f"api-key: {_KEY_VALUE}", "api-key: [REDACTED]"),
        ("client_secret: get_it_from_vault", "client_secret: [REDACTED]"),
    ],
    ids=[
        "env",
        "env-export",
        "env-in-diff",
        "env-dotted-literal",
        "yaml",
        "yaml-list-with-comment",
        "yaml-api-key",
        "yaml-identifier-shaped",
    ],
)
def test_env_and_yaml_literals_are_scrubbed(line: str, expected: str) -> None:
    """An unquoted env or YAML value is a literal whatever its shape.

    Args:
        line: One env or YAML line.
        expected: The scrubbed line.
    """
    assert_that(redact_secrets(line)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"token = {_KEY_VALUE}", "token = [REDACTED]"),
        ("aws_access_key_id = AKIAIOSFODNN7EXAMPLE", "aws_access_key_id = [REDACTED]"),
        (f"token = {_JWT_VALUE}", "token = [REDACTED]"),
        ("password = 12345678901", "password = [REDACTED]"),
        (
            f"Authorization token: {_KEY_VALUE} rejected",
            "Authorization token: [REDACTED] rejected",
        ),
        (
            "https://host/?user=a&password=hunter2xyz",
            "https://host/?user=a&password=[REDACTED]",
        ),
    ],
    ids=[
        "generated-identifier",
        "aws-key-id",
        "jwt-dotted",
        "number",
        "error-message",
        "url-query",
    ],
)
def test_unquoted_literal_in_code_or_prose_is_scrubbed(
    line: str,
    expected: str,
) -> None:
    """An unquoted value that does not read as a code expression is scrubbed.

    Args:
        line: A keyed value outside a config file.
        expected: The scrubbed line.
    """
    assert_that(redact_secrets(line)).is_equal_to(expected)


# -- self-contained tokens: the whole match is replaced ------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"use {_GITHUB_PAT} here", "use [REDACTED] here"),
        (f"key = {_OPENAI_KEY}", "key = [REDACTED]"),
        (
            f"before\n{_PEM_BEGIN}\n{_PEM_BODY}\n{_PEM_END}\nafter",
            "before\n[REDACTED]\nafter",
        ),
    ],
    ids=["github-pat", "openai-key", "pem-block"],
)
def test_self_contained_token_is_replaced_whole(text: str, expected: str) -> None:
    """A token that carries its own shape is replaced as one unit.

    Args:
        text: Text holding one self-contained token.
        expected: The scrubbed text.
    """
    assert_that(redact_secrets(text)).is_equal_to(expected)


def test_scrubbing_is_idempotent_and_counts_only_new_replacements() -> None:
    """Scrubbing twice changes nothing more and counts nothing the second time."""
    text = f'password = "hunter2"\napi_key = "{_KEY_VALUE}"\nx = parts.password\n'

    once, first_count = count_redactions(text)
    twice, second_count = count_redactions(once)

    assert_that(first_count).is_equal_to(2)
    assert_that(twice).is_equal_to(once)
    assert_that(second_count).is_equal_to(0)
    assert_that(once).contains(REDACTED_MARKER)


def test_redacted_line_indices_marks_single_lines_and_whole_pem_blocks() -> None:
    """Each scrubbed line is reported, and a PEM block marks every line it spans."""
    lines = [
        "password = parts.password",
        _PEM_BEGIN,
        _PEM_BODY,
        _PEM_END,
        'password = "hunter2"',
        "done = True",
    ]

    assert_that(sorted(redacted_line_indices(lines))).is_equal_to([1, 2, 3, 4])


# -- callers -------------------------------------------------------------------


async def test_fix_prompt_keeps_code_assignments_and_scrubs_literals(
    tmp_path: Path,
) -> None:
    """The fix prompt (fix.py via fix_context.py) scrubs values, not statements.

    Args:
        tmp_path: Temporary workspace.
    """
    source = tmp_path / "conn.py"
    source.write_text(
        'parts = urlsplit(url)\npassword = parts.password\ndefault = "x"\n'
        'password = "hunter2xyz"\n',
    )
    issue = MockIssue(file=str(source), line=2, code="E501", message="Line too long")
    provider = MockAIProvider()

    await generate_fixes([issue], provider, tool_name="ruff", workspace_root=tmp_path)

    prompt = provider.calls[0]["prompt"]
    assert_that(prompt).contains("password = parts.password")
    assert_that(prompt).contains('password = "[REDACTED]"')
    assert_that(prompt).does_not_contain("hunter2xyz")


def test_transcript_keeps_code_assignments_and_scrubs_literals(
    tmp_path: Path,
) -> None:
    """The transcript writer scrubs values, not statements.

    Args:
        tmp_path: Temporary workspace.
    """
    writer = TranscriptWriter(workspace_root=tmp_path, command="review", enabled=True)
    content = f"password = parts.password\napi_key = '{_KEY_VALUE}'\n"

    writer.log(
        provider="openai",
        transport="api",
        direction=TranscriptDirection.REQUEST,
        payload={"messages": [{"role": "user", "content": content}]},
    )

    path = writer.path
    assert_that(path).is_not_none()
    text = path.read_text(encoding="utf-8") if path is not None else ""
    assert_that(text).contains("password = parts.password")
    assert_that(text).contains("api_key = '[REDACTED]'")
    assert_that(text).does_not_contain(_KEY_VALUE)
