"""Detect potential secrets in code before sending to AI.

Three passes scrub a text, in this order (#3485):

1. **PEM private-key blocks** are replaced whole, first, so a block that a
   keyed value opens (``secret = "-----BEGIN ...``) never leaves its body
   lines behind.
2. **Keyed values** (``api_key``, ``password``/``secret``/``passwd``/``pwd``,
   ``token``, the AWS key names) are a key, a ``=`` or ``:`` separator and a
   value. Only the value is replaced; the key, the separator, any quotes and
   the surrounding delimiters stay, so ``password = "<literal>"`` becomes
   ``password = "[REDACTED]"`` and the statement still reads as code.
   :mod:`lintro.ai.secret_spans` measures each value by its context.
3. **Self-contained tokens** (``ghp_...``, ``sk-...``) are replaced whole.

A keyed value counts only when it opens with a minimum-length run of value
characters: 20 for API keys and tokens, 16 for the AWS names, and six for the
password family. Six is a tradeoff: it catches short quoted passwords such as
a seven-character one, at the cost of also masking six-letter words used as
values (``hidden``, ``string``, ``public``, ``secret``, ``passwd``,
``******``); a five-character value such as ``short`` is left alone.

A keyed value's context decides its span:

* **Quoted** (``'...'`` or ``"..."``, optionally ``r``/``b``/``f``/``u``
  prefixed): the whole literal to the real closing quote, honouring
  backslash escapes; an unterminated quote is replaced to the end of the line.
* **URL query** (the key follows ``?`` or ``&``): up to the next ``&``,
  ``#``, quote or whitespace, so ``?password==<v>&user=x`` keeps ``&user=x``.
* **Config line**: the key starts its line in a config file (``.ini``,
  ``.cfg``, ``.conf``, ``.env``, ``.properties``, named by a diff header or by
  the caller) or under an INI ``[section]`` header of a non-code file. The
  rest of the line, less a trailing `` # comment``, is replaced, spaced or
  not (``password = <words>``).
* **YAML line** (``key: value`` starting a line): the whole plain scalar,
  spaces included, less a comment; a value on the next, indented line
  (``key:`` then ``"<literal>"``) counts too. A Python annotated assignment of
  the same shape (``password: str = <value>``) is code.
* **Env line** (``KEY=value``, unindented, no spaces): the rest of the line.
  A lower-case key whose value is a name, call or subscript is a keyword
  argument of a multi-line call and is code; an upper-case key is always env.
* **Code or prose** (anywhere else, including an indented ``name=value``):
  the value's first atom, after any opening parentheses, decides. A call or
  subscript is kept and the scan resumes inside it, so ``fn(pwd="<v>")`` and
  ``(fn(api_key="<v>"))`` lose only the inner literal; a comparison
  (``==``) keeps its expression but loses a quoted operand; a display or a
  name is kept; a whole name of 16 or more
  characters mixing letters and digits with a six-digit run or a digit
  followed by a letter looks generated and is a literal; anything else is a
  literal up to its delimiter, which stays (``password=123456, timeout=5``).

Residual ambiguous cases:

* a Python bare annotation starting a line (``password: SecretStr``) has the
  YAML shape and is scrubbed;
* a ``[name]`` line alone outside a diff code file marks the following
  spaced assignments as INI, so a docstring holding one can over-scrub;
* a short or word-built identifier outside a config line is left alone,
  because it is indistinguishable from a variable reference;
* a value under a quoted (JSON) key and a triple-quoted value are not
  matched.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from lintro.ai.secret_spans import REDACTED_MARKER, is_config_path, redact_keyed

__all__ = [
    "REDACTED_MARKER",
    "count_redactions",
    "is_config_path",
    "redact_secrets",
    "redacted_line_indices",
    "scan_for_secrets",
]

_PEM_PATTERN = re.compile(
    r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"
    r"[\s\S]*?"
    r"-----END (?:RSA |EC )?PRIVATE KEY-----",
)
_PEM_LABEL = "private key block"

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


def _redact(
    text: str,
    *,
    config: bool,
    keep_lines: bool = False,
) -> tuple[str, dict[str, int]]:
    """Run the three passes, counting replacements per pattern label.

    Args:
        text: Text to scrub.
        config: Whether text outside any diff file section is a config file.
        keep_lines: Keep the line count: a PEM block's marker is followed by
            as many newlines as the block spanned, so line ``i`` of the
            result is line ``i`` of the input. The keyed and token passes
            never add or remove a line.

    Returns:
        The scrubbed text and the replacements made per pattern label.
    """
    counts: dict[str, int] = {}
    pem_replacement: str | Callable[[re.Match[str]], str] = REDACTED_MARKER
    if keep_lines:
        pem_replacement = _padded_marker
    text, pem = _PEM_PATTERN.subn(pem_replacement, text)
    if pem:
        counts[_PEM_LABEL] = pem
    text, keyed = redact_keyed(text, config=config)
    counts.update(keyed)
    for label, pattern in _TOKEN_PATTERNS:
        text, replaced = pattern.subn(REDACTED_MARKER, text)
        if replaced:
            counts[label] = counts.get(label, 0) + replaced
    return text, counts


def _padded_marker(match: re.Match[str]) -> str:
    return REDACTED_MARKER + "\n" * match.group().count("\n")


def scan_for_secrets(text: str, *, config: bool = False) -> list[str]:
    """Return list of detected secret pattern descriptions.

    Scans the given text against a set of common secret patterns
    (API keys, passwords, tokens, private keys) and returns a
    human-readable description for each pattern that would scrub
    something. A keyed match whose value is a code expression
    (``password = parts.password``) is not a detection.

    Args:
        text: The text to scan for secrets.
        config: Whether the text is a configuration file (see
            :func:`is_config_path`).

    Returns:
        List of description strings for each detected secret pattern.
    """
    _redacted, counts = _redact(text, config=config)
    return [f"Potential secret detected: {label}" for label in counts]


def count_redactions(text: str, *, config: bool = False) -> tuple[str, int]:
    """Redact detected secrets and count the replacements made.

    Args:
        text: The text to redact secrets from.
        config: Whether the text is a configuration file (see
            :func:`is_config_path`).

    Returns:
        The redacted text (as :func:`redact_secrets` returns it) and the
        number of values or tokens replaced.
    """
    redacted, counts = _redact(text, config=config)
    return redacted, sum(counts.values())


def redact_secrets(text: str, *, config: bool = False) -> str:
    """Redact detected secrets from text.

    Replaces credential values and self-contained tokens with
    ``[REDACTED]`` to prevent accidental leakage when sending text to
    external AI providers. A keyed value keeps its key, separator and
    quotes; see the module docstring for how its span is found.

    Args:
        text: The text to redact secrets from.
        config: Whether the text is a configuration file, so a spaced
            ``key = value`` line is a literal (see :func:`is_config_path`).
            A diff's own file headers decide this per file regardless.

    Returns:
        Text with all detected secrets replaced by ``[REDACTED]``.
    """
    return _redact(text, config=config)[0]


def redacted_line_indices(
    lines: Sequence[str],
    *,
    config: bool = False,
) -> frozenset[int]:
    """Return the indices of the lines :func:`redact_secrets` would change.

    The lines are scrubbed together by the same passes the prompt uses, with
    the same context: given a whole diff file section (its ``diff --git``
    header included), a config file's spaced values, an INI section's values
    and a YAML value under its key on either side of a replacement are found
    exactly as dispatch finds them (#3485).

    Args:
        lines: Lines of text, without their line terminators.
        config: Whether the text is a configuration file, as for
            :func:`redact_secrets`.

    Returns:
        Zero-based indices of the lines that hold scrubbed text.
    """
    joined = "\n".join(lines)
    redacted = _redact(joined, config=config, keep_lines=True)[0].split("\n")
    hit = {
        index
        for index, (old, new) in enumerate(zip(lines, redacted, strict=True))
        if old != new
    }
    for match in _PEM_PATTERN.finditer(joined):
        first = joined.count("\n", 0, match.start())
        last = first + match.group().count("\n")
        hit.update(range(first, last + 1))
    return frozenset(hit)
