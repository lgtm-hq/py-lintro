"""One byte encoding for text that is measured and then sent to an agent CLI.

Git output is decoded with ``surrogateescape`` so a diff holding a byte that
is not UTF-8 (a Latin-1 source file) survives the trip through ``str``. Every
place that turns that text back into bytes has to agree on how: a size
measured one way and a payload encoded another either disagree on the count
or raise ``UnicodeEncodeError`` after the size check already passed.
"""

from __future__ import annotations

__all__ = ["encode_transport_text", "transport_byte_length"]


def encode_transport_text(text: str) -> bytes:
    """Encode text as the bytes an agent CLI receives on stdin.

    Args:
        text: Text that may carry ``surrogateescape`` code points.

    Returns:
        UTF-8 bytes. An escaped byte becomes the original byte again, so the
        result is byte-for-byte what git printed. A lone surrogate that is
        not an escaped byte, which git never produces, becomes ``?`` instead
        of raising.
    """
    try:
        return text.encode("utf-8", errors="surrogateescape")
    except UnicodeEncodeError:
        return text.encode("utf-8", errors="replace")


def transport_byte_length(text: str) -> int:
    """Return the byte size of text as :func:`encode_transport_text` sends it.

    Args:
        text: Text to measure.

    Returns:
        The number of bytes; multibyte characters count as their UTF-8 width.
    """
    return len(encode_transport_text(text))
