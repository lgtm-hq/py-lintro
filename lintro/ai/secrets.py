"""Detect potential secrets in code before sending to AI.

Two kinds of pattern are scrubbed (#3485):

* **Self-contained tokens** (``ghp_...``, ``sk-...``, PEM private-key blocks)
  carry their own shape, so the whole match is replaced by ``[REDACTED]``.
* **Keyed values** (``api_key``, ``password``/``secret``/``passwd``/``pwd``,
  ``token``, the AWS key names) are a key, a ``=`` or ``:`` separator and a
  value. Only the value is replaced; the key, the separator and any quotes
  stay, so ``password = "hunter2"`` becomes ``password = "[REDACTED]"`` and
  the statement still reads as code.

The rule for a keyed value:

Each key family needs a minimum-length leading run of value characters
before anything counts (six for the password family, 20 for API keys and
tokens, 16 for the AWS names), so ``password = "short"`` is left alone.

1. **Quoted** (``'...'`` or ``"..."`` closed on the same line): always a
   literal. Everything up to the closing quote is replaced and the quotes are
   kept. A value whose quote never closes on the line is replaced as well.
2. **Unquoted, config context**: the key starts its line (after an optional
   diff marker, indentation, ``export`` or a YAML ``- ``), the separator is an
   env ``KEY=value`` with no spaces or a YAML ``key: value``, and the value is
   the rest of the line (a trailing ``# comment`` allowed). This is a ``.env``
   or YAML literal and is always replaced, whatever it looks like.
3. **Unquoted, URL query** (the key follows ``?`` or ``&``): always replaced.
4. **Unquoted, anywhere else**: an identifier path (``name``, ``a.b.c``),
   optionally followed by a call or subscript (``get()``, ``env["X"]``), is
   code and stays unchanged: ``password = parts.password``,
   ``token = get_token()``, ``secret = settings.secret``. Anything else is
   treated as a literal and replaced. An identifier segment that looks like a
   generated credential (16 or more characters mixing letters and digits) is
   a literal too, so a bare token pasted unquoted is still scrubbed.

Residual ambiguous cases, resolved towards scrubbing or left as before:

* a Python bare annotation at the start of a line (``password: SecretStr``)
  matches the YAML shape and is scrubbed to ``password: [REDACTED]``;
* a Python statement written ``password=parts.password`` with no spaces at
  the start of a line matches the env shape and is scrubbed;
* a short unquoted value shaped like an identifier, outside a config file
  (in code or prose), is left alone, because it is indistinguishable from a
  variable reference;
* a value compared with ``==`` (``password == "x"``) is not matched, and a
  quoted value whose leading run is cut short by a space or quote
  (``"it's a secret"``) is not either, as before this change.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

__all__ = [
    "REDACTED_MARKER",
    "count_redactions",
    "redact_secrets",
    "redacted_line_indices",
    "scan_for_secrets",
]

#: The text every scrubbed value or token is replaced with.
REDACTED_MARKER = "[REDACTED]"


def _keyed(
    *,
    key: str,
    chars: str,
    min_len: int,
) -> re.Pattern[str]:
    """Compile a keyed-value pattern whose value is captured separately.

    Groups: ``key`` (the key name), ``sep`` (separator with its spaces),
    then either ``q``/``qval`` (a value quoted and closed on the same line)
    or ``oq``/``val`` (an unquoted value, or one whose quote never closes).

    Args:
        key: Alternation of key names, matched case-insensitively.
        chars: Character class the value must start with ``min_len`` of.
        min_len: Minimum length of that leading run.

    Returns:
        The compiled pattern.
    """
    run = f"{chars}{{{min_len},}}+"
    return re.compile(
        rf"(?P<key>{key})(?P<sep>\s*[=:]\s*)"
        rf"(?:(?P<q>[\"'])(?P<qval>{run}(?:(?!(?P=q))[^\n])*+)(?=(?P=q))"
        rf"|(?P<oq>[\"']?)(?P<val>{run}))",
        re.IGNORECASE,
    )


_KEYED_PATTERNS: tuple[re.Pattern[str], ...] = (
    _keyed(key=r"(?:api[_-]?key|apikey)", chars=r"[A-Za-z0-9_\-]", min_len=20),
    _keyed(
        key=r"(?:secret|password|passwd|pwd)",
        chars=r"[^\s\"']",
        # Six, so a short quoted password such as ``"hunter2"`` is scrubbed
        # (#3485) while a five-character placeholder is not.
        min_len=6,
    ),
    _keyed(key=r"(?:token)", chars=r"[A-Za-z0-9_\-\.]", min_len=20),
    _keyed(
        key=r"(?:aws_access_key_id|aws_secret_access_key)",
        chars=r"[A-Za-z0-9/+=]",
        min_len=16,
    ),
)

_PEM_PATTERN = re.compile(
    r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"
    r"[\s\S]*?"
    r"-----END (?:RSA |EC )?PRIVATE KEY-----",
)

_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ghp_[A-Za-z0-9]{36}"),  # GitHub personal access token
    # OpenAI/Anthropic API key. Hyphens are part of the body so the segmented
    # Anthropic form (sk-ant-api03-...) is redacted whole rather than stopping
    # at its first hyphen (#2573: provider messages now reach the console).
    re.compile(r"sk-(?=[A-Za-z0-9-]{20,})[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"),
    _PEM_PATTERN,
)

# Common secret patterns, in the order they are applied.
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (*_KEYED_PATTERNS, *_TOKEN_PATTERNS)

#: An identifier path: ``name`` or ``a.b.c``.
_IDENT_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
#: What may follow an identifier path for it to read as code: a call or
#: subscript, a closing bracket, an argument or statement separator,
#: whitespace, a comment, or the end of the text.
_CODE_FOLLOWERS = frozenset("()[]{},;#") | frozenset(" \t\r\n")
#: What may precede the key on its line for a config (env/YAML) context: an
#: optional diff marker, indentation, ``export`` or a YAML list dash, and the
#: rest of a longer key name (``DB_PASSWORD``, ``client-secret``).
_CONFIG_PREFIX = re.compile(
    r"[+\- ]?[ \t]*(?:export[ \t]+|-[ \t]+)?[A-Za-z0-9_.\-]*",
)
#: The rest of a line after a config value: spaces and an optional comment.
_LINE_TAIL = re.compile(r"[ \t]*(?:#[^\n]*)?\r?(?:\n|$)")
#: Last characters that mark a value as a call argument, not a config value.
_ARGUMENT_ENDINGS = frozenset(",;()[]{}")
#: The rest of a key name the key pattern matched inside of.
_KEY_NAME_PREFIX = re.compile(r"[A-Za-z0-9_.\-]*$")
#: Minimum length of an identifier segment that is read as a generated
#: credential when it mixes letters and digits.
_LITERAL_SEGMENT_MIN = 16


def _looks_generated(segment: str) -> bool:
    """Return whether an identifier-shaped segment looks like a credential.

    Args:
        segment: One dot-separated identifier segment.

    Returns:
        True for a segment of at least 16 characters mixing letters and digits.
    """
    return (
        len(segment) >= _LITERAL_SEGMENT_MIN
        and any(char.isdigit() for char in segment)
        and any(char.isalpha() for char in segment)
    )


def _is_code_expression(*, text: str, start: int) -> bool:
    """Return whether the unquoted value at *start* reads as a code expression.

    Args:
        text: The whole text being redacted.
        start: Offset of the value's first character.

    Returns:
        True when the value is an identifier path (optionally called or
        subscripted) with no segment that looks like a generated credential.
    """
    match = _IDENT_PATH.match(text, start)
    if match is None:
        return False
    follower = text[match.end() : match.end() + 1]
    if follower and follower not in _CODE_FOLLOWERS:
        return False
    return not any(_looks_generated(part) for part in match.group().split("."))


def _is_config_value(*, match: re.Match[str]) -> bool:
    """Return whether an unquoted keyed value sits in an env or YAML line.

    Args:
        match: A keyed-pattern match on its unquoted branch.

    Returns:
        True when the key starts its line, the separator is ``KEY=value``
        with no spaces or ``key: value``, and the value ends the line.
    """
    text = match.string
    line_start = text.rfind("\n", 0, match.start()) + 1
    if _CONFIG_PREFIX.fullmatch(text, line_start, match.start()) is None:
        return False
    sep = match.group("sep")
    if sep != "=" and not (sep.startswith(":") and sep[1:2] in {" ", "\t"}):
        return False
    value_end = match.end("val")
    while value_end < len(text) and not text[value_end].isspace():
        value_end += 1
    if text[value_end - 1] in _ARGUMENT_ENDINGS:
        # ``password=parts.password,`` on its own line is a keyword argument
        # of a multi-line call, not an env assignment.
        return False
    return _LINE_TAIL.match(text, value_end) is not None


def _is_query_value(*, match: re.Match[str]) -> bool:
    """Return whether a keyed value is a URL query parameter (``?k=v``/``&k=v``).

    Args:
        match: A keyed-pattern match.

    Returns:
        True when the full key name is directly preceded by ``?`` or ``&``.
    """
    head = match.string[: match.start()]
    name_prefix = _KEY_NAME_PREFIX.search(head)
    before = head[: name_prefix.start()] if name_prefix else head
    return before.endswith(("?", "&"))


def _keyed_replacement(match: re.Match[str]) -> str | None:
    """Return the scrubbed text for a keyed match, or ``None`` to keep it.

    Args:
        match: A keyed-pattern match.

    Returns:
        The match with only its value replaced by :data:`REDACTED_MARKER`, or
        ``None`` when the value is a code expression or already scrubbed.
    """
    prefix = match.group("key") + match.group("sep")
    if match.group("q") is not None:
        if match.group("qval") == REDACTED_MARKER:
            return None
        return prefix + match.group("q") + REDACTED_MARKER
    value = match.group("val")
    if value.startswith(REDACTED_MARKER):
        return None
    opening = match.group("oq")
    if (
        not opening
        and not _is_config_value(match=match)
        and not _is_query_value(match=match)
        and _is_code_expression(text=match.string, start=match.start("val"))
    ):
        return None
    return prefix + opening + REDACTED_MARKER


def _token_replacement(match: re.Match[str]) -> str | None:
    """Return the marker for a self-contained token match.

    Args:
        match: A token-pattern match.

    Returns:
        :data:`REDACTED_MARKER`; the whole match is the secret.
    """
    del match
    return REDACTED_MARKER


@dataclass(frozen=True, slots=True)
class _Rule:
    """One pattern and how a match of it is scrubbed."""

    pattern: re.Pattern[str]
    replace: Callable[[re.Match[str]], str | None]


_RULES: tuple[_Rule, ...] = (
    *(
        _Rule(pattern=pattern, replace=_keyed_replacement)
        for pattern in _KEYED_PATTERNS
    ),
    *(
        _Rule(pattern=pattern, replace=_token_replacement)
        for pattern in _TOKEN_PATTERNS
    ),
)


def _apply_rule(*, rule: _Rule, text: str) -> tuple[str, int]:
    """Scrub every match of one rule, counting the replacements made.

    Args:
        rule: The pattern and its replacement policy.
        text: Text to scrub.

    Returns:
        The scrubbed text and how many matches were replaced.
    """
    replaced = 0

    def _sub(match: re.Match[str]) -> str:
        nonlocal replaced
        new = rule.replace(match)
        if new is None:
            return match.group()
        replaced += 1
        return new

    return rule.pattern.sub(_sub, text), replaced


def scan_for_secrets(text: str) -> list[str]:
    """Return list of detected secret pattern descriptions.

    Scans the given text against a set of common secret patterns
    (API keys, passwords, tokens, private keys) and returns a
    human-readable description for each pattern that would scrub
    something. A keyed match whose value is a code expression
    (``password = parts.password``) is not a detection.

    Args:
        text: The text to scan for secrets.

    Returns:
        List of description strings for each detected secret pattern.
    """
    found: list[str] = []
    for rule in _RULES:
        if any(
            rule.replace(match) is not None for match in rule.pattern.finditer(text)
        ):
            found.append(f"Potential secret detected: {rule.pattern.pattern[:40]}...")
    return found


def count_redactions(text: str) -> tuple[str, int]:
    """Redact detected secrets and count the replacements made.

    Args:
        text: The text to redact secrets from.

    Returns:
        The redacted text (as :func:`redact_secrets` returns it) and the
        number of values or tokens replaced.
    """
    total = 0
    for rule in _RULES:
        text, replaced = _apply_rule(rule=rule, text=text)
        total += replaced
    return text, total


def redact_secrets(text: str) -> str:
    """Redact detected secrets from text.

    Replaces credential values and self-contained tokens with
    ``[REDACTED]`` to prevent accidental leakage when sending text to
    external AI providers. A keyed value keeps its key, separator and
    quotes; see the module docstring for which unquoted values count as
    literals.

    Args:
        text: The text to redact secrets from.

    Returns:
        Text with all detected secrets replaced by ``[REDACTED]``.
    """
    return count_redactions(text)[0]


def redacted_line_indices(lines: Sequence[str]) -> frozenset[int]:
    """Return the indices of the lines :func:`redact_secrets` would change.

    A single-line secret is found line by line; a PEM block spanning several
    lines marks every line it covers.

    Args:
        lines: Lines of text, without their line terminators.

    Returns:
        Zero-based indices of the lines that hold scrubbed text.
    """
    hit = {index for index, line in enumerate(lines) if redact_secrets(line) != line}
    joined = "\n".join(lines)
    for match in _PEM_PATTERN.finditer(joined):
        first = joined.count("\n", 0, match.start())
        last = first + match.group().count("\n")
        hit.update(range(first, last + 1))
    return frozenset(hit)
