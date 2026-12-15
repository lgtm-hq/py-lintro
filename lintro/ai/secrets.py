"""Detect potential secrets in code before sending to AI.

Three passes scrub a text, in this order (#3485):

1. **PEM private-key blocks** are replaced whole, first, so a block that a
   keyed value opens (``secret = "-----BEGIN ...``) never leaves its body
   lines behind.
2. **Keyed values** (``api_key``, ``password``/``secret``/``passwd``/``pwd``,
   ``token``, the AWS key names) are a key, a ``=`` or ``:`` separator and a
   value. Only the value is replaced; the key, the separator, any quotes and
   any surrounding delimiters stay, so ``password = "<literal>"`` becomes
   ``password = "[REDACTED]"`` and the statement still reads as code.
3. **Self-contained tokens** (``ghp_...``, ``sk-...``) are replaced whole.

A keyed value counts only when it opens with a minimum-length run of value
characters: 20 for API keys and tokens, 16 for the AWS names, and six for the
password family. Six is a tradeoff: it catches short quoted passwords such as
a seven-character one, at the cost of also masking six-letter words used as
values (``hidden``, ``string``, ``public``, ``secret``, ``passwd``,
``******``); a five-character value such as ``short`` is left alone.

The value's span depends on its context:

* **Quoted** (``'...'`` or ``"..."``, with an optional ``r``/``b``/``f``/``u``
  prefix): the whole literal up to the closing quote, honouring backslash
  escapes, is replaced and the quotes stay. A quote that never closes on its
  line is replaced through the end of the line.
* **URL query** (the key follows ``?`` or ``&``): the value up to the next
  ``&``, ``#``, quote or whitespace.
* **Env or INI line** (the key starts its line after an optional diff marker,
  indentation or ``export``, with ``KEY=value`` and no spaces): the rest of
  the line, less a trailing `` # comment``. A lower-case key whose value is a
  keyword argument of a multi-line call (``password=parts.password,``, a
  dotted name, or a call) is code and is left alone; an upper-case key is
  always an env variable.
* **YAML line** (``key: value`` at the start of a line): the whole plain
  scalar, spaces included, less a trailing comment. A Python annotated
  assignment of the same shape (``password: str = <value>``) is read as code
  and only its right-hand side is considered.
* **Code or prose** (anywhere else): an identifier path (``name``,
  ``a.b.c``) is code and stays unchanged, and so is a call or subscript, whose
  arguments are still scanned, so ``fn(pwd="<literal>")`` loses only the
  inner literal. An identifier segment that looks generated (an
  underscore-separated part of 16 or more characters mixing letters and
  digits) is a literal. Anything else is a literal up to the next delimiter
  (whitespace, ``,``, ``;``, a closing bracket or a quote).

Residual ambiguous cases:

* a Python bare annotation at the start of a line (``password: SecretStr``)
  matches the YAML shape and is scrubbed to ``password: [REDACTED]``;
* a short identifier-shaped value outside a config line is left alone,
  because it is indistinguishable from a variable reference, and so is a
  dotted value on a lower-case INI line;
* a value compared with ``==``, a value under a quoted (JSON) key and a
  triple-quoted value are not matched.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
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


@dataclass(frozen=True, slots=True)
class _KeyFamily:
    """One family of credential key names and what its value must open with.

    Attributes:
        label: Description used by :func:`scan_for_secrets`.
        lead: Pattern the value must open with (a minimum-length run).
    """

    label: str
    lead: re.Pattern[str]


_API_KEY = _KeyFamily(
    label="API key assignment",
    lead=re.compile(r"[A-Za-z0-9_\-]{20}"),
)
_PASSWORD = _KeyFamily(
    label="password or secret assignment",
    lead=re.compile(r"[^\s\"']{6}"),
)
_TOKEN = _KeyFamily(
    label="token assignment",
    lead=re.compile(r"[A-Za-z0-9_\-.]{20}"),
)
_AWS = _KeyFamily(
    label="AWS key assignment",
    lead=re.compile(r"[A-Za-z0-9/+=]{16}"),
)
_FAMILIES: tuple[_KeyFamily, ...] = (_API_KEY, _PASSWORD, _TOKEN, _AWS)

#: A credential key name and its separator. The AWS names come first so the
#: ``secret`` inside ``aws_secret_access_key`` is not taken as the key.
_KEY_RE = re.compile(
    r"(?P<key>aws_access_key_id|aws_secret_access_key|api[_-]?key|apikey"
    r"|secret|password|passwd|pwd|token)"
    r"(?P<sep>[ \t]*[=:][ \t]*)",
    re.IGNORECASE,
)

_PEM_PATTERN = re.compile(
    r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"
    r"[\s\S]*?"
    r"-----END (?:RSA |EC )?PRIVATE KEY-----",
)

_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ghp_ GitHub personal access token", re.compile(r"ghp_[A-Za-z0-9]{36}")),
    # OpenAI/Anthropic API key. Hyphens are part of the body so the segmented
    # Anthropic form (sk-ant-api03-...) is redacted whole rather than stopping
    # at its first hyphen (#2573: provider messages now reach the console).
    (
        "sk- provider API key",
        re.compile(r"sk-(?=[A-Za-z0-9-]{20,})[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"),
    ),
)
_PEM_LABEL = "private key block"

#: A string literal's opening: an optional prefix and the quote.
_QUOTE_OPEN = re.compile(r"[rRbBuUfF]{0,2}(['\"])")
#: An identifier path: ``name`` or ``a.b.c``.
_IDENT_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
#: What may follow an identifier path for it to read as a complete name.
_NAME_END = frozenset(",;)]}#") | frozenset(" \t\r\n")
#: A literal in code or prose: up to whitespace, a separator, a closing
#: bracket or a quote.
_CODE_LITERAL = re.compile(r"[^\s,;)\]}\"'`]+")
#: A URL query value: up to the next parameter, fragment, quote or space.
_QUERY_VALUE = re.compile(r"[^&#\s\"'<>]+")
#: Characters of a longer key name the key pattern matched inside of.
_NAME_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-",
)
#: What may precede the key name on a config line.
_CONFIG_PREFIX = re.compile(r"[+\- ]?[ \t]*(?:export[ \t]+|-[ \t]+)?")
#: A Python annotation before ``=`` on a ``name: type = value`` line.
_ANNOTATION = re.compile(r"[A-Za-z_][\w.\[\], |]*?[ \t]=(?!=)[ \t]*")
#: How far back the context of a key is looked for. Bounded so a scan stays
#: linear in the text whatever the line lengths (#3485).
_BACKSCAN = 256
#: Minimum length of an underscore-separated identifier part that is read as
#: a generated credential when it mixes letters and digits.
_GENERATED_PART_MIN = 16


@dataclass(frozen=True, slots=True)
class _Span:
    """A value to replace: ``text[start:end]`` becomes ``replacement``."""

    start: int
    end: int
    replacement: str


@dataclass(frozen=True, slots=True)
class _KeyContext:
    """Where a keyed match sits, read from a bounded window before it.

    Attributes:
        query: The full key name follows ``?`` or ``&``.
        config_line: The key name starts its line (after a config prefix).
        upper_name: The full key name is upper case (an env variable).
    """

    query: bool
    config_line: bool
    upper_name: bool


def _family(key: str) -> _KeyFamily:
    """Return the key family of a matched key name.

    Args:
        key: The matched key name.

    Returns:
        The family whose lead pattern and label apply.
    """
    lowered = key.lower()
    if lowered.startswith("aws"):
        return _AWS
    if lowered.startswith("api"):
        return _API_KEY
    if lowered == "token":
        return _TOKEN
    return _PASSWORD


def _looks_generated(path: str) -> bool:
    """Return whether an identifier path holds a generated-looking part.

    Args:
        path: A dotted identifier path.

    Returns:
        True when an underscore-separated part of 16 or more characters mixes
        letters and digits, as a pasted key or token does and a word-built
        identifier such as ``get_user_password_v2`` does not.
    """
    for part in re.split(r"[._]", path):
        if (
            len(part) >= _GENERATED_PART_MIN
            and any(char.isdigit() for char in part)
            and any(char.isalpha() for char in part)
        ):
            return True
    return False


def _line_end(text: str, start: int) -> int:
    """Return the offset of the end of the line holding *start*, before any CR.

    Args:
        text: The whole text.
        start: An offset on the line.

    Returns:
        The offset of the line's newline (or the text end), less a trailing CR.
    """
    end = text.find("\n", start)
    if end == -1:
        end = len(text)
    if end > start and text[end - 1] == "\r":
        end -= 1
    return end


def _strip_comment(text: str, start: int, end: int) -> int:
    """Return where a config value ends once a trailing comment is removed.

    Args:
        text: The whole text.
        start: Offset of the value.
        end: End of the value's line.

    Returns:
        The end offset of the value, without a `` # comment`` or trailing
        whitespace.
    """
    comment = re.search(r"[ \t]+#", text[start:end])
    if comment is not None:
        end = start + comment.start()
    while end > start and text[end - 1] in " \t":
        end -= 1
    return end


def _key_context(text: str, match: re.Match[str]) -> _KeyContext:
    """Read the context of a keyed match from a bounded window before it.

    Args:
        text: The whole text.
        match: The keyed match.

    Returns:
        Whether it is a URL query parameter, starts a config line, and has an
        upper-case full name.
    """
    window_start = max(0, match.start() - _BACKSCAN)
    name_start = match.start()
    while name_start > window_start and text[name_start - 1] in _NAME_CHARS:
        name_start -= 1
    if name_start > 0 and text[name_start - 1] in _NAME_CHARS:
        # The name runs past the window: no context can be read.
        return _KeyContext(query=False, config_line=False, upper_name=False)
    name = text[name_start : match.end("key")]
    letters = [char for char in name if char.isalpha()]
    upper = bool(letters) and all(char.isupper() for char in letters)
    query = name_start > 0 and text[name_start - 1] in "?&"
    newline = text.rfind("\n", window_start, name_start)
    if newline == -1 and window_start > 0:
        return _KeyContext(query=query, config_line=False, upper_name=upper)
    prefix_start = newline + 1
    config = _CONFIG_PREFIX.fullmatch(text, prefix_start, name_start) is not None
    return _KeyContext(query=query, config_line=config, upper_name=upper)


def _quoted_span(text: str, start: int, family: _KeyFamily) -> _Span | None:
    """Return the span of a quoted value at *start*, or ``None``.

    Args:
        text: The whole text.
        start: Offset of the value.
        family: The key family.

    Returns:
        The span of the literal's contents (the quotes stay), ``None`` when
        the value is not quoted, too short, or already scrubbed.
    """
    opening = _QUOTE_OPEN.match(text, start)
    if opening is None:
        return None
    quote = opening.group(1)
    inner = opening.end()
    if family.lead.match(text, inner) is None:
        return None
    end = _line_end(text, inner)
    index = inner
    while index < end:
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            break
        index += 1
    close = min(index, end)
    if text.startswith(REDACTED_MARKER, inner) and close == inner + len(
        REDACTED_MARKER,
    ):
        return None
    return _Span(
        start=start,
        end=close,
        replacement=text[start:inner] + REDACTED_MARKER,
    )


def _is_code_argument(value: str) -> bool:
    """Return whether an env-shaped value is a keyword argument of a call.

    Args:
        value: The rest of a ``name=value`` line, comment removed.

    Returns:
        True for a non-generated identifier path that is called, dotted, or
        followed by a trailing comma (``parts.password,``, ``get_pw(``).
    """
    match = _IDENT_PATH.match(value)
    if match is None or _looks_generated(match.group()):
        return False
    rest = value[match.end() :]
    if rest.startswith("("):
        return True
    if rest.strip(",)"):
        return False
    return "." in match.group() or "," in rest


def _code_span(text: str, start: int) -> _Span | None:
    """Return the span of a literal value in code or prose, or ``None``.

    Args:
        text: The whole text.
        start: Offset of the value.

    Returns:
        The literal's span, or ``None`` for a name, call or subscript.
    """
    name = _IDENT_PATH.match(text, start)
    if name is not None:
        follower = text[name.end() : name.end() + 1]
        if follower in {"(", "["}:
            return None
        if not follower or follower in _NAME_END:
            if not _looks_generated(name.group()):
                return None
            return _Span(start=start, end=name.end(), replacement=REDACTED_MARKER)
    literal = _CODE_LITERAL.match(text, start)
    if literal is None or text.startswith(REDACTED_MARKER, start):
        return None
    return _Span(start=start, end=literal.end(), replacement=REDACTED_MARKER)


def _keyed_span(text: str, match: re.Match[str]) -> _Span | None:
    """Return the value span a keyed match scrubs, or ``None`` to keep it.

    Args:
        text: The whole text.
        match: A :data:`_KEY_RE` match.

    Returns:
        The span to replace, or ``None`` when the value is code, too short,
        a comparison, or already scrubbed.
    """
    start = match.end()
    if start >= len(text) or text[start] == "=":
        return None
    family = _family(match.group("key"))
    sep = match.group("sep")
    context = _key_context(text, match)
    yaml_line = context.config_line and sep[:1] == ":" and sep[1:2] in {" ", "\t"}
    env_line = context.config_line and sep == "="
    if yaml_line:
        annotation = _ANNOTATION.match(text, start, _line_end(text, start))
        if annotation is not None:
            # ``name: type = value`` is a Python annotated assignment.
            start = annotation.end()
            yaml_line = False
            if start >= len(text):
                return None
    quoted = _quoted_span(text, start, family)
    if quoted is not None or _QUOTE_OPEN.match(text, start) is not None:
        return quoted
    if family.lead.match(text, start) is None or text.startswith(
        REDACTED_MARKER,
        start,
    ):
        return None
    if context.query:
        value = _QUERY_VALUE.match(text, start)
        end = value.end() if value is not None else start
        return _Span(start=start, end=end, replacement=REDACTED_MARKER)
    if yaml_line or env_line:
        end = _strip_comment(text, start, _line_end(text, start))
        if env_line and not context.upper_name and _is_code_argument(text[start:end]):
            return None
        return _Span(start=start, end=end, replacement=REDACTED_MARKER)
    return _code_span(text, start)


def _redact_keyed(text: str) -> tuple[str, dict[str, int]]:
    """Scrub every keyed value, scanning inside the code it leaves alone.

    A value read as code (a call, a subscript, a name) is kept and the scan
    resumes at its first character, so a credential passed as an argument
    (``fn(pwd="<literal>")``) is still found.

    Args:
        text: Text to scrub.

    Returns:
        The scrubbed text and the replacements made per family label.
    """
    pieces: list[str] = []
    counts: dict[str, int] = {}
    position = 0
    while True:
        match = _KEY_RE.search(text, position)
        if match is None:
            break
        span = _keyed_span(text, match)
        if span is None:
            pieces.append(text[position : match.end()])
            position = match.end()
            continue
        pieces.append(text[position : span.start])
        pieces.append(span.replacement)
        position = span.end
        label = _family(match.group("key")).label
        counts[label] = counts.get(label, 0) + 1
    pieces.append(text[position:])
    return "".join(pieces), counts


def _redact(text: str) -> tuple[str, dict[str, int]]:
    """Run the three passes, counting replacements per pattern label.

    Args:
        text: Text to scrub.

    Returns:
        The scrubbed text and the replacements made per pattern label.
    """
    counts: dict[str, int] = {}
    text, pem = _PEM_PATTERN.subn(REDACTED_MARKER, text)
    if pem:
        counts[_PEM_LABEL] = pem
    text, keyed = _redact_keyed(text)
    counts.update(keyed)
    for label, pattern in _TOKEN_PATTERNS:
        text, replaced = pattern.subn(REDACTED_MARKER, text)
        if replaced:
            counts[label] = counts.get(label, 0) + replaced
    return text, counts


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
    _redacted, counts = _redact(text)
    return [f"Potential secret detected: {label}" for label in counts]


def count_redactions(text: str) -> tuple[str, int]:
    """Redact detected secrets and count the replacements made.

    Args:
        text: The text to redact secrets from.

    Returns:
        The redacted text (as :func:`redact_secrets` returns it) and the
        number of values or tokens replaced.
    """
    redacted, counts = _redact(text)
    return redacted, sum(counts.values())


def redact_secrets(text: str) -> str:
    """Redact detected secrets from text.

    Replaces credential values and self-contained tokens with
    ``[REDACTED]`` to prevent accidental leakage when sending text to
    external AI providers. A keyed value keeps its key, separator and
    quotes; see the module docstring for how its span is found.

    Args:
        text: The text to redact secrets from.

    Returns:
        Text with all detected secrets replaced by ``[REDACTED]``.
    """
    return _redact(text)[0]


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
