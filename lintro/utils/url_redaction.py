"""Show URLs from tool arguments without the parts that grant access.

A rule source or other tool argument can be a private URL whose userinfo
holds credentials, or whose path, query or fragment holds a signed token.
The tool needs the exact URL; logs, notes and reports get only the scheme
and host, which name where the data came from without granting access.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from urllib.parse import urlsplit

REMOTE_MARKER: str = "/…"
REDACTED: str = "<redacted>"
# A URL inside free text: a scheme, then everything up to whitespace, a double
# quote, an angle bracket or a backtick. Brackets, parentheses and apostrophes
# stay in the token, since an IPv6 host and a path can hold them (#3677); one
# that only punctuates the text is swallowed too, and over-matching only
# shortens more.
_URL_IN_TEXT = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s\"<>`]+")


def display_url(value: str) -> str:
    """Return a URL reduced to its scheme and host, or any other text as is.

    Args:
        value: A command-line argument or configuration entry.

    Returns:
        ``scheme://host[:port]``, followed by :data:`REMOTE_MARKER` when
        anything else was removed, for a URL; ``value`` unchanged otherwise.
    """
    if "://" not in value:
        return value
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return "<url>"
    if not parts.scheme or not host:
        return "<url>"
    if ":" in host:
        # An IPv6 literal keeps the brackets that make it a host.
        host = f"[{host}]"
    shown = f"{parts.scheme}://{host}" + (f":{port}" if port is not None else "")
    return shown + REMOTE_MARKER if shown != value.rstrip("/") else shown


def is_url(value: str) -> bool:
    """Check whether a value would be shortened by :func:`display_url`.

    Args:
        value: A command-line argument or configuration entry.

    Returns:
        True when the value contains a URL scheme separator.
    """
    return "://" in value


def redact_argv(cmd: Sequence[str]) -> list[str]:
    """Return a command line safe to log: each URL argument is shortened.

    Args:
        cmd: The command line the tool runs with.

    Returns:
        A copy with every URL argument, and the URL in a ``--flag=URL``
        argument, reduced by :func:`display_url`.
    """
    redacted: list[str] = []
    for arg in cmd:
        flag, sep, rest = arg.partition("=")
        if sep and flag.startswith("-") and is_url(rest):
            redacted.append(f"{flag}={display_url(rest)}")
        else:
            redacted.append(display_url(arg) if is_url(arg) else arg)
    return redacted


def url_arguments(cmd: Sequence[str]) -> list[str]:
    """Return the URLs a command line passes, bare or as ``--flag=URL``.

    Args:
        cmd: The command line the tool runs with.

    Returns:
        Each URL argument, in order.
    """
    urls: list[str] = []
    for arg in cmd:
        flag, sep, rest = arg.partition("=")
        if sep and flag.startswith("-") and is_url(rest):
            urls.append(rest)
        elif is_url(arg):
            urls.append(arg)
    return urls


def safe_preview(
    text: str,
    cmd: Sequence[str],
    redact_urls: Sequence[str],
    limit: int = 500,
) -> str:
    """Return the start of a tool's output, safe to log.

    The text is scrubbed before it is cut, so a secret split at the limit
    cannot survive as an unmatched prefix.

    Args:
        text: The tool's output.
        cmd: The command line, whose URL arguments are scrubbed.
        redact_urls: Further URLs the tool reads without them being on its
            command line, such as one from an environment variable.
        limit: Characters kept.

    Returns:
        At most ``limit`` characters of the scrubbed text.
    """
    return scrub_urls(text, [*redact_urls, *url_arguments(cmd)])[:limit]


def _sensitive_parts(url: str) -> list[str]:
    """Return the parts of a URL a tool may echo on their own.

    An HTTP client's error names the host, port and the path with its query
    (Semgrep 1.189 reports ``url: /rules.yml?sig=...``), so each part that
    can grant access is scrubbed separately, not only the whole URL.

    Args:
        url: A URL the tool was given.

    Returns:
        The userinfo, password, path with query, path, query and fragment
        that are present, each long enough to be matched safely.
    """
    try:
        parts = urlsplit(url)
        password = parts.password
    except ValueError:
        return []
    userinfo = parts.netloc.rpartition("@")[0]
    path_query = parts.path + (f"?{parts.query}" if parts.query else "")
    candidates = [
        userinfo,
        password or "",
        path_query,
        parts.path,
        parts.query,
        parts.fragment,
    ]
    # A bare "/" or a one-character part would match unrelated text.
    return [part for part in candidates if len(part) > 1]


def scrub_urls(text: str, urls: Iterable[str]) -> str:
    """Remove the given URLs, and their access-granting parts, from output.

    Args:
        text: Output that may echo the URLs, such as an error message.
        urls: The exact URLs the tool was given.

    Returns:
        ``text`` with each URL shortened by :func:`display_url` and each of
        its userinfo, path, query and fragment replaced by
        :data:`REDACTED`.
    """
    remote = [url for url in set(urls) if is_url(url)]
    # Longest first, so a URL that extends another is replaced whole.
    for url in sorted(remote, key=len, reverse=True):
        text = text.replace(url, display_url(url))
    parts = {part for url in remote for part in _sensitive_parts(url)}
    for part in sorted(parts, key=len, reverse=True):
        text = text.replace(part, REDACTED)
    return text


def redact_text(text: str) -> str:
    """Shorten every URL inside free text, such as an error or a warning.

    Unlike :func:`scrub_urls` this needs no list of known URLs, so it can
    clean messages that echo a value lintro never accepted (#3677).

    Args:
        text: Text that may contain URLs.

    Returns:
        ``text`` with each URL reduced by :func:`display_url`.
    """
    if "://" not in text:
        return text
    return _URL_IN_TEXT.sub(lambda match: display_url(match.group(0)), text)
