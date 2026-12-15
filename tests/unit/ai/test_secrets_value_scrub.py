"""Scrub credential values, not whole statements (#3485).

A keyed secret keeps its key, separator, quotes and delimiters, and only the
literal value is replaced; an assignment from code (an attribute, a call, a
name) carries no secret and reaches the model unchanged, while a credential
passed inside such code is still found. Credential-shaped values are built at
runtime so no committed literal trips a secret scanner.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from assertpy import assert_that

from lintro.ai.fix import generate_fixes
from lintro.ai.review.prompt_redaction import redact_prompt_text
from lintro.ai.secrets import (
    REDACTED_MARKER,
    count_redactions,
    redact_secrets,
    redacted_line_indices,
    scan_for_secrets,
)
from lintro.ai.transcript import TranscriptDirection, TranscriptWriter
from tests.unit.ai.conftest import MockAIProvider, MockIssue

#: A seven-character password-shaped value.
_PW7 = "hun" + "ter" + "2"
#: A ten-character password-shaped value.
_PW = _PW7 + "xyz"
#: A tail that must never survive next to a scrubbed value.
_TAIL = "rema" + "ining"
#: A 20-character API-key-shaped run and a 30-character key.
_KEY20 = "ABCDEFGHIJ" + "KLMNOPQRST"
_KEY_VALUE = _KEY20 + "1234567890"
#: An AWS-secret-shaped value with ``/`` in it.
_AWS_SECRET = "Fake" + "Aws" + "Value/" + "0123456789/" + "notreal"
#: An AWS-key-id-shaped value.
_AWS_ID = "ZZZZ" + "FAKEKEYID" + "0123456"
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
#: Generated-looking tokens whose underscore-separated parts are short.
_UNDERSCORED_DIGITS = "abcdefghij" + "_" + "0123456789"
_UNDERSCORED_MIXED = "t3stA9x_" + "Z7qy8b2Q_" + "Y6u2kN"
#: An all-letter passphrase, identifier-shaped.
_PASSPHRASE = "correct" + "horse" + "batterystaple"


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
        "connect(password=get_user_password_v2())",
        "token = settings.github_access_token_value",
        "password = hunter_two",
        "password = hidden",
        'password: str = ""',
        "api_key: str | None = None",
        'label = "password: ", other = "x"',
        '    password=os.environ["DB_PASSWORD"],',
        "    password=parts.password, timeout=5",
        "    API_KEY=get_configured_key(timeout=5),",
        f"password = {_PASSPHRASE}",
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
        "call-with-digit-in-name",
        "long-dotted-name",
        "bare-identifier",
        "six-letter-identifier",
        "annotation-empty-default",
        "annotation-none-default",
        "key-inside-another-string",
        "indented-argument-subscript",
        "indented-argument-then-next",
        "indented-upper-argument-call",
        "python-bare-reference",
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
        (f'password = "{_PW7}"', 'password = "[REDACTED]"', _PW7),
        (f"password = '{_PW}'", "password = '[REDACTED]'", _PW),
        (
            f'password = "correct horse {_PW}"',
            'password = "[REDACTED]"',
            _PW,
        ),
        (f"api_key = '{_KEY_VALUE}'", "api_key = '[REDACTED]'", _KEY_VALUE),
        (f'    token: "{_KEY_VALUE}",', '    token: "[REDACTED]",', _KEY_VALUE),
        (
            f"aws_secret_access_key = '{_AWS_SECRET}'",
            "aws_secret_access_key = '[REDACTED]'",
            "notreal",
        ),
        (
            f'password = "{_PW}\\"{_TAIL}"',
            'password = "[REDACTED]"',
            _TAIL,
        ),
        (f'password = "{_PW} {_TAIL}', 'password = "[REDACTED]', _TAIL),
        (f'password = f"{_PW}"', 'password = f"[REDACTED]"', _PW),
        (
            f'password: str = "{_PW}"',
            'password: str = "[REDACTED]"',
            _PW,
        ),
    ],
    ids=[
        "seven-char-double-quoted",
        "single-quoted",
        "passphrase-with-spaces",
        "api-key",
        "token-in-mapping",
        "aws-secret",
        "escaped-quote",
        "unterminated-quote",
        "f-string-prefix",
        "annotated-assignment",
    ],
)
def test_quoted_literal_keeps_key_and_quotes(
    line: str,
    expected: str,
    secret: str,
) -> None:
    """A quoted literal is replaced up to its real closing quote; the key stays.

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
        (f"API_KEY={_KEY20}/{_TAIL}", "API_KEY=[REDACTED]"),
        (f"export API_KEY={_KEY_VALUE}", "export API_KEY=[REDACTED]"),
        (f"+DB_PASSWORD={_PW}", "+DB_PASSWORD=[REDACTED]"),
        ("+PASSWORD=abcd1234)", "+PASSWORD=[REDACTED]"),
        ("DB_PASSWORD=parts.password", "DB_PASSWORD=[REDACTED]"),
        (f"password={_PW}", "password=[REDACTED]"),
        (f"password: {_PW}", "password: [REDACTED]"),
        (f"password: correct{_PW} battery {_TAIL}", "password: [REDACTED]"),
        (f"  - password: {_PW} # prod", "  - password: [REDACTED] # prod"),
        (f"api-key: {_KEY_VALUE}", "api-key: [REDACTED]"),
        ("client_secret: get_it_from_vault", "client_secret: [REDACTED]"),
        (f"password: {_PW}\r", "password: [REDACTED]\r"),
        (f"+password: ={_PW}", "+password: [REDACTED]"),
        (f"+PASSWORD=={_PW}", "+PASSWORD=[REDACTED]"),
        (f'password:\n  "{_PW}"', 'password:\n  "[REDACTED]"'),
        (f'+password:\n+  "{_PW}"', '+password:\n+  "[REDACTED]"'),
        (f"password:\n  {_PW}", "password:\n  [REDACTED]"),
        ("password:\n  nested: value", "password:\n  nested: value"),
        (f"[db]\npassword = {_PASSPHRASE}", "[db]\npassword = [REDACTED]"),
        (
            f"[db]\npassword = {_PASSPHRASE}  # prod",
            "[db]\npassword = [REDACTED]  # prod",
        ),
    ],
    ids=[
        "env",
        "env-with-slash-suffix",
        "env-export",
        "env-in-diff",
        "env-trailing-paren",
        "env-upper-dotted-literal",
        "ini-lower",
        "yaml",
        "yaml-plain-scalar-with-spaces",
        "yaml-list-with-comment",
        "yaml-api-key",
        "yaml-identifier-shaped",
        "yaml-crlf",
        "yaml-value-starting-with-equals",
        "env-value-starting-with-equals",
        "yaml-quoted-on-next-line",
        "yaml-quoted-on-next-diff-line",
        "yaml-plain-on-next-line",
        "yaml-nested-mapping-kept",
        "ini-spaced-under-section",
        "ini-spaced-with-comment",
    ],
)
def test_env_and_yaml_values_are_scrubbed_whole(line: str, expected: str) -> None:
    """An env, INI or YAML value is replaced whole, suffix included.

    Args:
        line: One config line.
        expected: The scrubbed line.
    """
    assert_that(redact_secrets(line)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"token = {_KEY_VALUE}", "token = [REDACTED]"),
        (f"aws_access_key_id = {_AWS_ID}", "aws_access_key_id = [REDACTED]"),
        (f"token = {_JWT_VALUE}", "token = [REDACTED]"),
        ("password = 12345678901", "password = [REDACTED]"),
        (
            "connect(password=123456, timeout=5)",
            "connect(password=[REDACTED], timeout=5)",
        ),
        (
            f"Authorization token: {_KEY_VALUE} rejected",
            "Authorization token: [REDACTED] rejected",
        ),
        (
            f"https://host/?password={_PW}&user=alice",
            "https://host/?password=[REDACTED]&user=alice",
        ),
        (
            f"https://host/?user=a&password={_PW}#frag",
            "https://host/?user=a&password=[REDACTED]#frag",
        ),
        (
            f"https://host/?password=={_PW}&user=alice",
            "https://host/?password=[REDACTED]&user=alice",
        ),
        (
            f"# Authorization token: {_UNDERSCORED_DIGITS}",
            "# Authorization token: [REDACTED]",
        ),
        (
            f"# Authorization token: {_UNDERSCORED_MIXED}",
            "# Authorization token: [REDACTED]",
        ),
        ("    password=123456, timeout=5", "    password=[REDACTED], timeout=5"),
    ],
    ids=[
        "generated-identifier",
        "aws-key-id",
        "jwt-dotted",
        "number",
        "argument-keeps-comma",
        "error-message",
        "url-query-keeps-next-param",
        "url-query-keeps-fragment",
        "url-query-value-starting-with-equals",
        "underscored-digit-run",
        "underscored-mixed",
        "indented-argument-number",
    ],
)
def test_unquoted_literal_in_code_or_prose_keeps_its_delimiters(
    line: str,
    expected: str,
) -> None:
    """An unquoted literal is replaced up to its delimiter, which stays.

    Args:
        line: A keyed value outside a config line.
        expected: The scrubbed line.
    """
    assert_that(redact_secrets(line)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f'password = fn(pwd="{_PW}")', 'password = fn(pwd="[REDACTED]")'),
        (
            f'token = client.login(password="{_PW}", user=u)',
            'token = client.login(password="[REDACTED]", user=u)',
        ),
        (
            f'password = (fn(api_key="{_KEY20}"))',
            'password = (fn(api_key="[REDACTED]"))',
        ),
        (
            f'password = (f(pwd="{_PW}") or fallback)',
            'password = (f(pwd="[REDACTED]") or fallback)',
        ),
        (f'password = ("{_PW}")', 'password = ("[REDACTED]")'),
        ("password = (12345678)", "password = ([REDACTED])"),
        (f'if password == "{_PW}":', 'if password == "[REDACTED]":'),
    ],
    ids=[
        "nested-keyword",
        "nested-in-other-key",
        "parenthesized-call",
        "parenthesized-call-or-fallback",
        "parenthesized-string",
        "parenthesized-number",
        "equality-quoted-operand",
    ],
)
def test_credential_inside_kept_code_is_still_found(
    line: str,
    expected: str,
) -> None:
    """A call kept as code is still scanned, so a keyed argument is scrubbed.

    Args:
        line: Code whose value is a call.
        expected: The scrubbed line.
    """
    assert_that(redact_secrets(line)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("value", "scrubbed"),
    [
        ("hidden", True),
        ("string", True),
        ("public", True),
        ("secret", True),
        ("passwd", True),
        ("******", True),
        ("short", False),
        ("[REDACTED]", False),
    ],
)
def test_password_threshold_is_six_characters(value: str, scrubbed: bool) -> None:
    """A quoted password of six characters or more is scrubbed, five is not.

    An existing marker is never scrubbed or counted again.

    Args:
        value: The quoted value.
        scrubbed: Whether it is replaced.
    """
    line = f'password = "{value}"'

    result, count = count_redactions(line)

    assert_that(result).is_equal_to('password = "[REDACTED]"' if scrubbed else line)
    assert_that(count).is_equal_to(1 if scrubbed else 0)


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


def test_pem_block_opened_by_a_keyed_value_is_replaced_whole() -> None:
    """A PEM block a keyed literal opens never leaves its body behind."""
    diff = f'+secret = "{_PEM_BEGIN}\n+{_PEM_BODY}\n+{_PEM_END}"\n'

    result, count = count_redactions(diff)

    assert_that(result).is_equal_to('+secret = "[REDACTED]"\n')
    assert_that(result).does_not_contain(_PEM_BODY)
    assert_that(count).is_equal_to(1)
    assert_that(sorted(redacted_line_indices(diff.splitlines()))).is_equal_to(
        [0, 1, 2],
    )


def test_scrubbing_is_idempotent_and_counts_only_new_replacements() -> None:
    """Scrubbing twice changes nothing more and counts nothing the second time."""
    text = f'password = "{_PW7}"\napi_key = "{_KEY_VALUE}"\nx = parts.password\n'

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
        f'password = "{_PW7}"',
        "done = True",
    ]

    assert_that(sorted(redacted_line_indices(lines))).is_equal_to([1, 2, 3, 4])


@pytest.mark.parametrize(
    "text",
    [
        "+password = parts.password\n" * 20_000,
        "x" * 16_000 + " password = parts.password\n",
        ("y" * 300 + "_password=parts.password,\n") * 2_000,
        f"+PASSWORD={_PW}" + " " * 200_000 + "x\n",
        (f"+PASSWORD={_PW}" + " #x" * 2_000 + "\n") * 20,
    ],
    ids=[
        "many-assignments",
        "long-preceding-line",
        "long-key-names",
        "long-blank-run-without-comment",
        "many-hashes",
    ],
)
def test_scrubbing_scales_linearly(text: str) -> None:
    """Redaction stays fast on large diffs; the key context scan is bounded.

    Args:
        text: A large text with many keyed matches.
    """
    started = time.perf_counter()

    count_redactions(text)

    assert_that(time.perf_counter() - started).is_less_than(1.0)


# -- callers -------------------------------------------------------------------


async def test_fix_prompt_keeps_code_and_scrubs_literals(tmp_path: Path) -> None:
    """The fix prompt (fix.py via fix_context.py) scrubs values, not statements.

    Args:
        tmp_path: Temporary workspace.
    """
    source = tmp_path / "conn.py"
    source.write_text(
        "parts = urlsplit(url)\npassword = parts.password\n"
        f'password = "{_PW}"\nconn = fn(pwd="{_PW7}{_TAIL}")\n'
        f'secret = (fn(api_key="{_KEY20}"))\n'
        f'password:\n  "{_PW7}{_TAIL}"\n',
    )
    issue = MockIssue(file=str(source), line=2, code="E501", message="Line too long")
    provider = MockAIProvider()

    await generate_fixes([issue], provider, tool_name="ruff", workspace_root=tmp_path)

    prompt = provider.calls[0]["prompt"]
    assert_that(prompt).contains("password = parts.password")
    assert_that(prompt).contains('password = "[REDACTED]"')
    assert_that(prompt).contains('conn = fn(pwd="[REDACTED]")')
    assert_that(prompt).contains('secret = (fn(api_key="[REDACTED]"))')
    assert_that(prompt).does_not_contain(_PW7)
    assert_that(prompt).does_not_contain(_KEY20)


def test_transcript_keeps_code_and_scrubs_literals(tmp_path: Path) -> None:
    """The transcript writer scrubs values, not statements.

    Args:
        tmp_path: Temporary workspace.
    """
    writer = TranscriptWriter(workspace_root=tmp_path, command="review", enabled=True)
    content = (
        f"password = parts.password\napi_key = '{_KEY_VALUE}'\n"
        f'password = fn(pwd="{_PW}")\n'
        f'secret = (fn(api_key="{_KEY20}"))\n'
        f'password:\n  "{_PW7}"\n'
    )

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
    assert_that(text).contains('password = fn(pwd=\\"[REDACTED]\\")')
    assert_that(text).does_not_contain(_KEY20)
    assert_that(text).does_not_contain(_PW7)


def test_multiline_call_arguments_keep_their_delimiters() -> None:
    """Keyword arguments of a multi-line call keep their expressions and commas."""
    block = (
        "connect(\n"
        '    password=os.environ["DB_PASSWORD"],\n'
        "    timeout=5,\n"
        "    API_KEY=get_configured_key(timeout=5),\n"
        "    passwd=123456, retries=2,\n"
        ")\n"
    )

    assert_that(redact_secrets(block)).is_equal_to(
        block.replace("passwd=123456", "passwd=[REDACTED]"),
    )


def test_config_file_spaced_values_are_scrubbed_only_in_config_files() -> None:
    """A spaced ``key = value`` is a literal in a config file, a reference in code."""
    diff = (
        "diff --git a/settings.ini b/settings.ini\n"
        f"+password = {_PASSPHRASE}\n"
        "diff --git a/app.py b/app.py\n"
        f"+password = {_PASSPHRASE}\n"
    )

    result = redact_prompt_text(text=diff, source="diff")

    assert_that(result).is_equal_to(
        diff.replace(f"password = {_PASSPHRASE}\n", "password = [REDACTED]\n", 1),
    )
    assert_that(
        redact_prompt_text(
            text=f"password = {_PASSPHRASE}\n",
            source="repo context",
            path="deploy/app.properties",
        ),
    ).is_equal_to("password = [REDACTED]\n")
    assert_that(redact_secrets(f"password = {_PASSPHRASE}", config=True)).is_equal_to(
        "password = [REDACTED]",
    )


def test_review_prompt_scrubs_a_yaml_value_on_the_next_line() -> None:
    """A YAML value placed under its key is scrubbed in the review diff."""
    diff = (
        "diff --git a/deploy.yaml b/deploy.yaml\n"
        "@@ -0,0 +1,3 @@\n"
        "+db:\n"
        "+  password:\n"
        f'+    "{_PW}"\n'
    )

    result = redact_prompt_text(text=diff, source="diff")

    assert_that(result).does_not_contain(_PW)
    assert_that(result).contains('+    "[REDACTED]"')


def test_review_prompt_scrubs_both_sides_of_a_yaml_replacement() -> None:
    """A YAML value a diff replaces under an unchanged key is scrubbed on both sides."""
    old = "old" + _PW
    diff = (
        "diff --git a/deploy.yaml b/deploy.yaml\n"
        "@@ -1,2 +1,2 @@\n"
        " password:\n"
        f"-  {old}\n"
        f"+  {_PW}\n"
        " other: kept\n"
    )

    result = redact_prompt_text(text=diff, source="diff")

    assert_that(result).does_not_contain(_PW)
    assert_that(result).contains("-  [REDACTED]\n+  [REDACTED]\n other: kept")
    assert_that(sorted(redacted_line_indices(diff.splitlines()))).is_equal_to([3, 4])
