"""Git's ``wildmatch`` for the patterns of a ``.gitattributes`` file (#3785).

Python's :mod:`fnmatch` is not git's matcher: it has no POSIX character
classes (``[[:alpha:]]``), lets ``*`` cross a slash and reads ``[!a]`` but
not ``[^a]``. A rule git applies and the review misses can take a
hand-written file out of the review, so the pattern is translated the way
``wildmatch.c`` reads it, byte for byte:

* ``*`` and ``?`` never match a slash, and neither does a bracket;
* ``**`` is special only as a whole path component: a leading ``**/`` and a
  middle ``/**/`` match zero or more directories, a trailing ``/**`` matches
  everything below, so ``gen/**`` never matches a file named ``gen``;
* a bracket takes ``!`` or ``^`` as negation, a ``]`` first as a member,
  ranges, and the twelve POSIX classes over ASCII, as git's ctype has them.

A pattern is matched as bytes because git matches bytes: ``?`` is one byte of
a UTF-8 name, not one character. A pattern this module does not follow (a
backslash escape, an unclosed bracket, an unknown class) compiles to ``None``.
The caller treats that as unknown, never as "does not match".
"""

from __future__ import annotations

import re
from functools import lru_cache

__all__ = ["compile_wildmatch", "wildmatch_bytes"]

_SLASH = ord("/")
_STAR = ord("*")
_QUESTION = ord("?")
_BACKSLASH = ord("\\")
_OPEN = ord("[")
_CLOSE = ord("]")
_COLON = ord(":")
_DASH = ord("-")
_NEGATIONS = frozenset({ord("!"), ord("^")})

_DIGIT = frozenset(range(ord("0"), ord("9") + 1))
_UPPER = frozenset(range(ord("A"), ord("Z") + 1))
_LOWER = frozenset(range(ord("a"), ord("z") + 1))
_ALPHA = _UPPER | _LOWER
_ALNUM = _ALPHA | _DIGIT
_GRAPH = frozenset(range(0x21, 0x7F))
#: The classes ``wildmatch.c`` knows, as git's locale-free ctype defines them.
_POSIX_CLASSES: dict[bytes, frozenset[int]] = {
    b"alnum": _ALNUM,
    b"alpha": _ALPHA,
    b"blank": frozenset({0x20, 0x09}),
    b"cntrl": frozenset(range(0x20)) | {0x7F},
    b"digit": _DIGIT,
    b"graph": _GRAPH,
    b"lower": _LOWER,
    b"print": _GRAPH | {0x20},
    b"punct": _GRAPH - _ALNUM,
    b"space": frozenset({0x20, 0x09, 0x0A, 0x0D}),
    b"upper": _UPPER,
    b"xdigit": _DIGIT | frozenset(b"abcdefABCDEF"),
}


def wildmatch_bytes(text: str) -> bytes:
    """Encode a path or pattern as the bytes git matches.

    Args:
        text: A path or pattern.

    Returns:
        Its UTF-8 bytes; a byte that was not valid UTF-8 round-trips.
    """
    return text.encode("utf-8", "surrogateescape")


def _member(
    *,
    pattern: bytes,
    index: int,
    previous: int,
) -> tuple[frozenset[int], int, int] | None:
    """Read one member of a bracket expression: a byte, a range or a class.

    Args:
        pattern: The whole pattern.
        index: Index of the member's first byte.
        previous: The byte before it when that can start a range, else 0.

    Returns:
        ``(bytes the member names, index of its last byte, the byte a range
        may start from next)``, or ``None`` for a member that is malformed
        or that this module does not follow.
    """
    char = pattern[index]
    if char == _BACKSLASH:
        return None
    if (
        char == _DASH
        and previous
        and index + 1 < len(pattern)
        and pattern[index + 1] != _CLOSE
    ):
        upper = pattern[index + 1]
        if upper == _BACKSLASH:
            return None
        # A range end does not start another range.
        return frozenset(range(previous, upper + 1)), index + 1, 0
    if char == _OPEN and pattern[index + 1 : index + 2] == b":":
        close = pattern.find(b"]", index + 2)
        if close == -1:
            return None
        name = pattern[index + 2 : close]
        if name.endswith(b":"):
            named = _POSIX_CLASSES.get(name[:-1])
            # An unknown class name never matches anything.
            return None if named is None else (named, close, 0)
        # No ``:]``: the bracket is a member like any other byte.
    return frozenset({char}), index, char


def _bracket(*, pattern: bytes, start: int) -> tuple[frozenset[int], bool, int] | None:
    """Read one bracket expression the way ``wildmatch.c`` does.

    Args:
        pattern: The whole pattern.
        start: Index of the opening ``[``.

    Returns:
        ``(members, negated, index after the closing bracket)``, or ``None``
        for an expression git aborts on or this module does not follow.
    """
    index = start + 1
    negated = index < len(pattern) and pattern[index] in _NEGATIONS
    if negated:
        index += 1
    members: frozenset[int] = frozenset()
    previous = 0
    first = True
    while index < len(pattern):
        if pattern[index] == _CLOSE and not first:
            return members, negated, index + 1
        first = False  # A ``]`` right after the opening is a member.
        member = _member(pattern=pattern, index=index, previous=previous)
        if member is None:
            return None
        added, index, previous = member
        members |= added
        index += 1
    return None  # Never closed.


def _class(*, members: frozenset[int], negated: bool) -> bytes:
    """Render a set of bytes as a regex class that never matches a slash.

    Args:
        members: The bytes the bracket names.
        negated: Whether the bracket matches every other byte instead.

    Returns:
        The regex source.
    """
    chosen = members | {_SLASH} if negated else members - {_SLASH}
    if not chosen:
        return b"(?!)"
    body = "".join(f"\\x{byte:02x}" for byte in sorted(chosen)).encode("ascii")
    return (b"[^" if negated else b"[") + body + b"]"


@lru_cache(maxsize=512)
def compile_wildmatch(*, pattern: str) -> re.Pattern[bytes] | None:
    """Compile a git path pattern to a regex over a path's bytes.

    The pattern is read with ``WM_PATHNAME``, which is how git matches a
    pattern that has a slash. A pattern without one is matched against a
    file name, where the two readings agree.

    Args:
        pattern: The pattern, without the leading slash that anchors it.

    Returns:
        A regex to ``fullmatch`` :func:`wildmatch_bytes` of a path against,
        or ``None`` when the pattern is not one this module follows.
    """
    raw = wildmatch_bytes(pattern)
    parts: list[bytes] = []
    index = 0
    while index < len(raw):
        char = raw[index]
        if char == _BACKSLASH:
            return None
        if char == _QUESTION:
            parts.append(b"[^/]")
            index += 1
        elif char == _STAR:
            end = index
            while end < len(raw) and raw[end] == _STAR:
                end += 1
            component = (
                end - index > 1
                and (index == 0 or raw[index - 1] == _SLASH)
                and (end == len(raw) or raw[end] == _SLASH)
            )
            if not component:
                parts.append(b"[^/]*")
                index = end
            elif end == len(raw):
                parts.append(b".*")
                index = end
            else:
                parts.append(b"(?:.*/)?")
                index = end + 1  # The slash after ``**`` is part of it.
        elif char == _OPEN:
            bracket = _bracket(pattern=raw, start=index)
            if bracket is None:
                return None
            members, negated, index = bracket
            parts.append(_class(members=members, negated=negated))
        else:
            parts.append(re.escape(raw[index : index + 1]))
            index += 1
    return re.compile(b"".join(parts), re.DOTALL)
