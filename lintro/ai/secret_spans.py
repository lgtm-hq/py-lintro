"""Find the span of a keyed credential value from its context (#3485).

:mod:`lintro.ai.secrets` documents the rules; this module implements the
keyed pass. Each ``key<sep>value`` match is classified once, by where it
sits, and only then is its value's span measured:

* the **layout** of the whole text is read up front, in one linear pass: the
  diff file sections (and whether each path is a config file) and the INI
  ``[section]`` headers, so a match can ask "am I in a config file?" in
  ``O(log n)``;
* the **line context** of a match is read from a bounded window before it
  (URL query, start of line, indentation, upper-case name), so the scan stays
  linear whatever the line lengths;
* the **value** is then measured by the rule of that context: a quoted
  literal to its real closing quote, a config value to the end of its line
  less a comment, a query value to its next parameter, and a code value by
  its first atom: a call, subscript or parenthesised expression is kept and
  the scan resumes inside it, a name is kept unless the whole token looks
  generated, and anything else is a literal up to its delimiter.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath

__all__ = ["REDACTED_MARKER", "is_config_path", "redact_keyed"]

#: The text every scrubbed value or token is replaced with.
REDACTED_MARKER = "[REDACTED]"

#: File suffixes whose ``key = value`` lines are configuration, not code.
_CONFIG_SUFFIXES = frozenset({".ini", ".cfg", ".conf", ".env", ".properties"})
#: File suffixes that are code: a ``[name]`` line there is not an INI header.
_CODE_SUFFIXES = frozenset(
    {".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".kt"}
    | {".rb", ".php", ".c", ".h", ".cc", ".cpp", ".cs", ".swift", ".scala", ".sh"},
)


@dataclass(frozen=True, slots=True)
class _Family:
    """A family of key names, its scan label and the run its value opens with."""

    label: str
    lead: re.Pattern[str]


_API_KEY = _Family("API key assignment", re.compile(r"[A-Za-z0-9_\-]{20}"))
_PASSWORD = _Family("password or secret assignment", re.compile(r"[^\s\"']{6}"))
_TOKEN = _Family("token assignment", re.compile(r"[A-Za-z0-9_\-.]{20}"))
_AWS = _Family("AWS key assignment", re.compile(r"[A-Za-z0-9/+=]{16}"))

#: A credential key name and its separator; the AWS names come first so the
#: ``secret`` inside ``aws_secret_access_key`` is not taken as the key.
_KEY_RE = re.compile(
    r"(?P<key>aws_access_key_id|aws_secret_access_key|api[_-]?key|apikey"
    r"|secret|password|passwd|pwd|token)(?P<sep>[ \t]*[=:])",
    re.IGNORECASE,
)
_QUOTE_OPEN = re.compile(r"[rRbBuUfF]{0,2}(['\"])")
_IDENT_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
#: A literal in code or prose: up to whitespace, a separator, a closing
#: bracket or a quote.
_CODE_LITERAL = re.compile(r"[^\s,;)\]}\"'`]+")
_QUERY_VALUE = re.compile(r"[^&#\s\"'<>]+")
_NAME_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-",
)
#: What may precede a key name that starts its line: a diff marker,
#: indentation, ``export`` or a YAML list dash.
_LINE_PREFIX = re.compile(
    r"(?P<marker>[+\- ]?)(?P<indent>[ \t]*)(?:export[ \t]+|-[ \t]+)?",
)
_ANNOTATION = re.compile(r"[A-Za-z_][\w.\[\], |]*?[ \t]=(?!=)[ \t]*")
_DIFF_FILE = re.compile(
    r'^diff --git (?:"?a/.*?"?) "?b/(?P<path>[^"\r\n]+)"?\r?$',
    re.M,
)
_INI_SECTION = re.compile(r"^[+\- ]?[ \t]*\[[A-Za-z0-9_.:\- ]+\][ \t]*\r?$", re.M)
#: A next line holding a YAML value: diff marker, indentation, then the value.
_NEXT_LINE_VALUE = re.compile(r"[+\- ]?[ \t]+(?=\S)")
_YAML_STRUCTURE = re.compile(r"[\w.\-]+:(?:[ \t]|$)|- ")
_BACKSCAN = 256
_GENERATED_MIN = 16
_DIGIT_RUN = re.compile(r"\d{6}")
_DIGIT_THEN_LETTER = re.compile(r"\d[A-Za-z]")


def is_config_path(path: str | None) -> bool:
    """Return whether a path names a configuration file (INI, env, properties).

    Args:
        path: A file path, or ``None``.

    Returns:
        True for ``.ini``, ``.cfg``, ``.conf``, ``.env``, ``.properties`` and
        ``.env.*`` files.
    """
    if not path:
        return False
    name = PurePosixPath(path.replace("\\", "/")).name
    return name.startswith(".env") or PurePosixPath(name).suffix in _CONFIG_SUFFIXES


@dataclass(frozen=True, slots=True)
class _Layout:
    """Where the diff file sections and INI headers of one text start."""

    file_starts: list[int]
    file_kinds: list[str]
    section_starts: list[int]
    default_config: bool

    @classmethod
    def read(cls, text: str, *, config: bool) -> _Layout:
        """Read the layout of a text in one pass.

        Args:
            text: The text to scrub.
            config: Whether text outside any diff file section is a config file.

        Returns:
            The layout.
        """
        starts: list[int] = []
        kinds: list[str] = []
        for match in _DIFF_FILE.finditer(text):
            path = match.group("path")
            starts.append(match.start())
            if is_config_path(path):
                kinds.append("config")
            elif PurePosixPath(path).suffix in _CODE_SUFFIXES:
                kinds.append("code")
            else:
                kinds.append("other")
        sections = [match.start() for match in _INI_SECTION.finditer(text)]
        return cls(starts, kinds, sections, config)

    def config_at(self, position: int) -> bool:
        """Return whether *position* lies in a config file or an INI section.

        Args:
            position: Offset in the text.

        Returns:
            True in a config-file diff section, in text the caller marked as
            config, or after an INI ``[section]`` header of a non-code file.
        """
        index = bisect_right(self.file_starts, position) - 1
        kind = self.file_kinds[index] if index >= 0 else ""
        if kind == "config" or (index < 0 and self.default_config):
            return True
        if kind == "code":
            return False
        section = bisect_right(self.section_starts, position) - 1
        floor = self.file_starts[index] if index >= 0 else -1
        return section >= 0 and self.section_starts[section] > floor


@dataclass(frozen=True, slots=True)
class _Context:
    """The line context of one keyed match."""

    query: bool
    line_start: bool
    indented: bool
    upper: bool


def _family(key: str) -> _Family:
    lowered = key.lower()
    if lowered.startswith("aws"):
        return _AWS
    if lowered.startswith("api"):
        return _API_KEY
    return _TOKEN if lowered == "token" else _PASSWORD


def _looks_generated(token: str) -> bool:
    """Return whether a whole identifier-shaped token looks like a credential.

    Args:
        token: The token, judged whole (underscores and dots included).

    Returns:
        True for 16 or more characters mixing letters and digits with a digit
        run of six or a digit followed by a letter, as keys and tokens have
        and word-built names such as ``get_user_password_v2`` do not.
    """
    if len(token) < _GENERATED_MIN:
        return False
    if not any(c.isdigit() for c in token) or not any(c.isalpha() for c in token):
        return False
    return bool(_DIGIT_RUN.search(token) or _DIGIT_THEN_LETTER.search(token))


def _line_end(text: str, start: int) -> int:
    end = text.find("\n", start)
    end = len(text) if end == -1 else end
    return end - 1 if end > start and text[end - 1] == "\r" else end


def _value_end(text: str, start: int, end: int) -> int:
    """Return where a config value ends, less a trailing comment and blanks.

    Linear: each ``#`` is visited once, and the blanks are trimmed once.

    Args:
        text: The whole text.
        start: Offset of the value.
        end: End of the value's line.

    Returns:
        The end offset of the value.
    """
    hash_at = text.find("#", start, end)
    while hash_at != -1:
        if text[hash_at - 1] in " \t":
            end = hash_at
            break
        hash_at = text.find("#", hash_at + 1, end)
    while end > start and text[end - 1] in " \t":
        end -= 1
    return end


def _context(text: str, match: re.Match[str]) -> _Context:
    """Read a match's line context from a bounded window before it.

    Args:
        text: The whole text.
        match: The keyed match.

    Returns:
        The match's line context.
    """
    floor = max(0, match.start() - _BACKSCAN)
    name = match.start()
    while name > floor and text[name - 1] in _NAME_CHARS:
        name -= 1
    if name > 0 and text[name - 1] in _NAME_CHARS:
        return _Context(query=False, line_start=False, indented=False, upper=False)
    letters = [c for c in text[name : match.end("key")] if c.isalpha()]
    upper = bool(letters) and all(c.isupper() for c in letters)
    query = name > 0 and text[name - 1] in "?&"
    newline = text.rfind("\n", floor, name)
    if newline == -1 and floor > 0:
        return _Context(query=query, line_start=False, indented=False, upper=upper)
    prefix = _LINE_PREFIX.fullmatch(text, newline + 1, name)
    if prefix is None:
        return _Context(query=query, line_start=False, indented=False, upper=upper)
    indented = bool(prefix.group("indent"))
    return _Context(query=query, line_start=True, indented=indented, upper=upper)


def _span(start: int, end: int) -> tuple[int, int, str]:
    return start, end, REDACTED_MARKER


def _quoted(text: str, start: int, family: _Family) -> tuple[int, int, str] | None:
    """Return the span of a quoted literal at *start*, its quotes kept.

    Args:
        text: The whole text.
        start: Offset of the opening quote (or its prefix).
        family: The key family.

    Returns:
        The span, or ``None`` when too short or already scrubbed.
    """
    opening = _QUOTE_OPEN.match(text, start)
    if opening is None or family.lead.match(text, opening.end()) is None:
        return None
    quote, inner = opening.group(1), opening.end()
    end = _line_end(text, inner)
    index = inner
    while index < end and text[index] != quote:
        index += 2 if text[index] == "\\" else 1
    close = min(index, end)
    if text[inner:close] == REDACTED_MARKER:
        return None
    return _span(inner, close)


def _code(text: str, start: int, family: _Family) -> tuple[int, int, str] | None:
    """Return the span of a literal code value at *start*, or ``None`` for code.

    Args:
        text: The whole text.
        start: Offset of the value.
        family: The key family.

    Returns:
        The literal's span, or ``None`` for a call, subscript, parenthesised
        expression, comparison, display or plain name (the scan then resumes
        inside it).
    """
    atom = start
    if text.startswith("=", atom):
        # ``key == <value>``: an equality test; only a quoted operand is a
        # literal to scrub.
        atom += 1
        while atom < len(text) and text[atom] in " \t":
            atom += 1
        if _QUOTE_OPEN.match(text, atom) is None:
            return None
    while atom < len(text) and text[atom] in "( \t":
        atom += 1
    if _QUOTE_OPEN.match(text, atom) is not None:
        return _quoted(text, atom, family)
    if atom >= len(text) or text[atom] in "=[{\r\n":
        return None
    name = _IDENT_PATH.match(text, atom)
    if name is not None:
        follower = text[name.end() : name.end() + 1]
        if follower in {"(", "["}:
            return None
        literal_continues = (
            follower and not follower.isspace() and follower not in ",;)]}#"
        )
        if not literal_continues:
            if not _looks_generated(name.group()):
                return None
            return _span(atom, name.end()) if family.lead.match(text, atom) else None
    literal = _CODE_LITERAL.match(text, atom)
    if literal is None or family.lead.match(text, atom) is None:
        return None
    return _span(atom, literal.end())


def _next_line_values(text: str, start: int) -> list[int]:
    """Return where a YAML value placed under its key starts, on each side.

    The value is on the next, indented line. In a diff that replaces it
    (`` password:`` then ``-  <old>`` then ``+  <new>``), every following
    removed or added value line belongs to the same key, so each is
    returned and both sides are scrubbed.

    Args:
        text: The whole text.
        start: Offset just after ``key:`` and its blanks, at the line end.

    Returns:
        The offsets of the value on each line, empty when the next line is a
        nested mapping, a list, or not indented.
    """
    values: list[int] = []
    newline = text.find("\n", start)
    while newline != -1:
        line = newline + 1
        if values and text[line : line + 1] not in {"+", "-"}:
            break
        lead = _NEXT_LINE_VALUE.match(text, line)
        if lead is None or _YAML_STRUCTURE.match(text, lead.end()):
            break
        values.append(lead.end())
        newline = text.find("\n", lead.end())
    return values


def _scalar_span(text: str, start: int, family: _Family) -> tuple[int, int, str] | None:
    """Return the span of a YAML scalar (quoted or plain) at *start*.

    Args:
        text: The whole text.
        start: Offset of the scalar.
        family: The key family.

    Returns:
        The span, or ``None`` when too short or already scrubbed.
    """
    if _QUOTE_OPEN.match(text, start) is not None:
        return _quoted(text, start, family)
    if family.lead.match(text, start) is None or text.startswith(
        REDACTED_MARKER,
        start,
    ):
        return None
    return _span(start, _value_end(text, start, _line_end(text, start)))


def _listed(span: tuple[int, int, str] | None) -> list[tuple[int, int, str]]:
    return [] if span is None else [span]


def _keyed_span(
    text: str,
    match: re.Match[str],
    layout: _Layout,
) -> list[tuple[int, int, str]]:
    """Return the value spans one keyed match scrubs; empty to keep it.

    Args:
        text: The whole text.
        match: A :data:`_KEY_RE` match.
        layout: The text's layout.

    Returns:
        ``(start, end, replacement)`` spans in text order: one, or one per
        value line of a YAML key whose value a diff replaces.
    """
    family = _family(match.group("key"))
    sep = match.group("sep")
    start = match.end()
    blanks = start
    while start < len(text) and text[start] in " \t":
        start += 1
    context = _context(text, match)
    config = context.line_start and layout.config_at(match.start())
    tight = sep == "=" and start == blanks
    yaml = (
        context.line_start
        and sep == ":"
        and (start > blanks or start == _line_end(text, start))
    )
    if yaml and start == _line_end(text, start):
        spans = (
            _scalar_span(text, value, family)
            for value in _next_line_values(text, start)
        )
        return [span for span in spans if span is not None]
    if start >= _line_end(text, start):
        return []
    if yaml and not config:
        annotation = _ANNOTATION.match(text, start, _line_end(text, start))
        if annotation is not None:
            return _listed(_code(text, annotation.end(), family))
    if _QUOTE_OPEN.match(text, start) is not None:
        return _listed(_quoted(text, start, family))
    env = context.line_start and tight and not context.indented
    if not (context.query or config or yaml or env):
        return _listed(_code(text, start, family))
    if family.lead.match(text, start) is None or text.startswith(
        REDACTED_MARKER,
        start,
    ):
        return []
    if context.query:
        value = _QUERY_VALUE.match(text, start)
        return [_span(start, value.end() if value else start)]
    end = _value_end(text, start, _line_end(text, start))
    if env and not config and not context.upper and _is_call_argument(text[start:end]):
        return []
    return [_span(start, end)]


def _is_call_argument(value: str) -> bool:
    """Return whether an unindented ``name=value`` is a call's keyword argument.

    Args:
        value: The value through the end of its line, comment removed.

    Returns:
        True for a non-generated name, dotted path, call or subscript, with
        at most a trailing comma or closing bracket.
    """
    name = _IDENT_PATH.match(value)
    if name is None or _looks_generated(name.group()):
        return False
    rest = value[name.end() :]
    if rest[:1] in {"(", "["}:
        return True
    return not rest.strip(",)") and ("." in name.group() or "," in rest)


def redact_keyed(
    text: str,
    *,
    config: bool = False,
    on_redact: Callable[[int, int], None] | None = None,
) -> tuple[str, dict[str, int]]:
    """Scrub every keyed value, scanning inside the code it keeps.

    Args:
        text: Text to scrub.
        config: Whether text outside any diff file section is a config file.
        on_redact: Receives the start and exclusive end of each replaced value.

    Returns:
        The scrubbed text and the replacements made per family label.
    """
    layout = _Layout.read(text, config=config)
    pieces: list[str] = []
    counts: dict[str, int] = {}
    position = 0
    while (match := _KEY_RE.search(text, position)) is not None:
        spans = _keyed_span(text, match, layout)
        if not spans:
            pieces.append(text[position : match.end()])
            position = match.end()
            continue
        label = _family(match.group("key")).label
        for start, end, replacement in spans:
            if on_redact is not None:
                on_redact(start, end)
            pieces.append(text[position:start])
            pieces.append(replacement)
            position = end
            counts[label] = counts.get(label, 0) + 1
    pieces.append(text[position:])
    return "".join(pieces), counts
