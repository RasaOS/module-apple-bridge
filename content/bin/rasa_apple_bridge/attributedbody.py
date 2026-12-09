# -*- coding: utf-8 -*-
"""attributedbody — recover message text from chat.db's `attributedBody` blob.

WHY this exists: current macOS often leaves `message.text` NULL and stores the
body only in `attributedBody`, a serialized NSAttributedString in Apple's
typedstream format. A reader that looks at `text` alone sees empty messages,
mostly the ones typed on the Mac itself and many edited messages.

This is a deliberately NAIVE extractor, not a typedstream parser: it finds the
`NSString` class marker, skips to the `+` (0x2B) that opens the string-data
field, reads the length, and takes that many bytes as UTF-8. It works for
ordinary messages and misses formatting runs, URL attribution and similar.
When it is unsure it returns None rather than guess, because a wrong body is
worse than a missing one (the caller still has the row and its attachments).

Length encoding after the `+`: a single byte below 0x81 is the length itself;
0x81 introduces a little-endian u16; 0x82 a little-endian u32.
"""
import re

_MARKER = b"NSString"
# Control characters other than \t \n \v \f \r. A decoder that lands in the
# middle of binary data produces these; real text almost never does.
_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f]")


def decode(blob):
    """Plain text from an attributedBody blob, or None when it cannot be read."""
    if not blob:
        return None
    data = bytes(blob)
    idx = data.find(_MARKER)
    if idx < 0:
        return None
    cursor = idx + len(_MARKER)
    # After NSString comes a few header bytes, then '+' opens the string data.
    # If '+' is not close by, this is not the layout we know: give up.
    plus = data.find(b"+", cursor)
    if plus < 0 or plus > cursor + 16:
        return None
    cursor = plus + 1
    if cursor >= len(data):
        return None
    first = data[cursor]
    if first == 0x81:
        if cursor + 2 >= len(data):
            return None
        length = int.from_bytes(data[cursor + 1:cursor + 3], "little")
        cursor += 3
    elif first == 0x82:
        if cursor + 4 >= len(data):
            return None
        length = int.from_bytes(data[cursor + 1:cursor + 5], "little")
        cursor += 5
    else:
        length = first
        cursor += 1
    if length <= 0 or cursor + length > len(data):
        return None
    text = data[cursor:cursor + length].decode("utf-8", errors="replace")
    if len(_CONTROL.findall(text)) / max(1, len(text)) > 0.1:
        return None
    return text


def resolve_text(text, blob):
    """The `text` column when it has content, else the decoded attributedBody."""
    if text:
        return text
    return decode(blob)
