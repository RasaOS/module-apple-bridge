# -*- coding: utf-8 -*-
"""emlx — Mail's on-disk message files, read as the original RFC 822 bytes.

An .emlx is: a first line holding the byte count of the message, that many
bytes of RFC 822 message, then an Apple plist (flags and other bookkeeping).
The bridge hands the RFC 822 bytes to rasa.module.messages unchanged, so that
module's own parser, its Message-ID dedupe and its attachment handling apply:
this file never decodes, rewrites or "cleans" a message. A message is hostile
input and stays bytes until the module that owns messages reads it.

`.partial.emlx` is Mail's file for a message whose attachments are not
downloaded: the headers and text are all there, the attachment parts are
missing. It is exported the same way (the text is what a re-import needs) and
is_partial() lets a caller say so; a later full download is a different file
with the same Message-ID, which the importer dedupes.

The trailing plist is not read. The original ignored it too: read and flagged
state come from the Envelope Index columns, which are the live copy.
"""
import os
import re
import email.parser

MAX_DEPTH = 8


class EmlxError(Exception):
    """The file is not a readable .emlx (empty, no byte count, truncated)."""


def is_partial(path):
    return os.path.basename(path).lower().endswith(".partial.emlx")


def split(raw):
    """The RFC 822 bytes of an .emlx's raw bytes.

    The original tolerated a missing or unreadable count by taking everything
    after the first line (which would drag the trailing plist into the
    message). This refuses instead: a message that cannot be delimited must
    not be exported as if it were whole.
    """
    nl = raw.find(b"\n")
    if nl <= 0:
        raise EmlxError("no byte-count line")
    first = raw[:nl].strip()
    if not re.fullmatch(rb"\d+", first):
        raise EmlxError("first line is not a byte count")
    count = int(first)
    if count <= 0:
        raise EmlxError("byte count is zero")
    body = raw[nl + 1:nl + 1 + count]
    if len(body) != count:
        raise EmlxError("file is shorter than its byte count (%d of %d bytes)" % (len(body), count))
    return body


def read_rfc822(path):
    """The message bytes of one .emlx file, exactly as Mail stored them."""
    with open(path, "rb") as fh:
        return split(fh.read())


def message_id(rfc822):
    """The Message-ID header value (without angle brackets), or None.

    Headers only, nothing else parsed. This is the id the messages module
    keys a message on, so it is also how a row is matched to its import.
    """
    head = rfc822.split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0]
    msg = email.parser.BytesHeaderParser().parsebytes(head)
    value = msg.get("Message-ID")
    if not value:
        return None
    m = re.search(r"<([^<>\s]+)>", str(value))
    found = m.group(1) if m else str(value).strip()
    return found or None


def find_emlx(account_dir, mailbox, rowid):
    """Find `<rowid>.emlx` (or `.partial.emlx`) in a mailbox folder, or None.

    Child mailboxes (`*.mbox`) are not entered: a nested mailbox is its own
    row in the index. A mailbox path with a `.` or `..` part is refused so a
    hostile mailbox url cannot walk out of the account folder.
    """
    parts = [p for p in mailbox.split("/") if p]
    if any(p in (".", "..") or os.sep in p or "\x00" in p for p in parts):
        return None
    start = os.path.join(account_dir, *["%s.mbox" % p for p in parts])
    names = {"%d.emlx" % rowid, "%d.partial.emlx" % rowid}

    def walk(d, depth):
        if depth > MAX_DEPTH:
            return None
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return None
        for e in entries:
            if e.name in names and e.is_file():
                return e.path
        for e in entries:
            if e.is_dir() and not e.name.endswith(".mbox"):
                hit = walk(e.path, depth + 1)
                if hit:
                    return hit
        return None

    return walk(start, 0)
