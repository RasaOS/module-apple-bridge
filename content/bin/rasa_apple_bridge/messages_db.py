# -*- coding: utf-8 -*-
"""messages_db — read-only queries over Messages' chat.db.

Every function takes an already-open connection (appledb.open_ro), so nothing
here can write: a write through that handle is an error raised by SQLite.

Design notes carried over from the app this was ported from:

* Group vs 1:1 comes from `chat.style` (43 group, 45 one-to-one), then from the
  chat guid's separator (`;+;` group, `;-;` 1:1), and only if both are
  unrecognised from the member count. The member count used to decide it and
  was wrong both ways: a group whose other members left, down to one member,
  was sent into that member's PRIVATE thread, and a group with no members
  left was addressed to its `chat<id>` identifier as if it were a person.
* Reading the watermark: `read_since` reports the highest ROWID it SCANNED,
  not only the highest it returned. Tapbacks, system rows and empty rows are
  filtered out, and if the caller only advanced to the last returned row they
  would be re-read on every poll forever.
* Service: RCS is its own service. Folding it into SMS sent every message to
  an RCS contact down the SMS relay path, which fails on a Mac.
"""
from rasa_apple_bridge import appledb, attributedbody

CHAT_STYLE_GROUP = 43
CHAT_STYLE_ONE_TO_ONE = 45
_OBJECT_REPLACEMENT = "￼"  # what Messages puts in `text` where an attachment sits

_SCAN_SQL = """
SELECT m.ROWID AS rowid, m.guid AS guid, m.text AS text, m.attributedBody AS body,
       m.date AS date, m.is_from_me AS is_from_me, m.service AS service,
       m.associated_message_type AS assoc_type,
       m.is_system_message AS is_system, m.is_service_message AS is_service,
       m.item_type AS item_type,
       h.id AS sender,
       c.ROWID AS chat_id, c.guid AS chat_guid, c.display_name AS display_name,
       c.style AS style, c.chat_identifier AS identifier,
       EXISTS (SELECT 1 FROM message_attachment_join maj
               WHERE maj.message_id = m.ROWID) AS has_att
FROM message m
LEFT JOIN handle h ON h.ROWID = m.handle_id
LEFT JOIN chat c ON c.ROWID = (SELECT MIN(cmj.chat_id) FROM chat_message_join cmj
                               WHERE cmj.message_id = m.ROWID)
WHERE m.ROWID > ?
ORDER BY m.ROWID ASC
LIMIT ?
"""


def _dicts(con, sql, params=()):
    cur = con.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def chat_is_group(style, guid, participant_count):
    """Group or 1:1 from what Apple records about the chat, not who is left in it."""
    if style == CHAT_STYLE_GROUP:
        return True
    if style == CHAT_STYLE_ONE_TO_ONE:
        return False
    guid = guid or ""
    if ";+;" in guid:
        return True
    if ";-;" in guid:
        return False
    return participant_count > 1


def service_of(service):
    """chat.db `message.service` -> the service to send on (iMessage | SMS | RCS).

    iMessageLite (satellite) is still iMessage; anything unrecognised is SMS.
    """
    if service in ("iMessage", "iMessageLite"):
        return "iMessage"
    if service == "RCS":
        return "RCS"
    return "SMS"


def max_rowid(con):
    row = con.execute("SELECT MAX(ROWID) FROM message").fetchone()
    return (row[0] if row else None) or 0


def _participants(con, chat_id, cache):
    if chat_id not in cache:
        rows = con.execute(
            "SELECT h.id FROM chat_handle_join chj JOIN handle h ON h.ROWID = chj.handle_id "
            "WHERE chj.chat_id = ?", (chat_id,)).fetchall()
        cache[chat_id] = sorted({r[0] for r in rows if r[0]})
    return cache[chat_id]


def read_since(con, after_rowid, limit):
    """Messages with ROWID > after_rowid, ascending, at most `limit` rows SCANNED.

    Returns (rows, last_rowid_scanned). `last_rowid_scanned` is the highest ROWID
    examined, including rows that were filtered out (tapbacks, system and service
    rows, rows with neither text nor attachment); it equals `after_rowid` when
    there was nothing new. Advance the watermark to it, never to the last row
    returned.
    """
    raw = _dicts(con, _SCAN_SQL, (int(after_rowid), int(limit)))
    cache = {}
    out = []
    last = int(after_rowid)
    for r in raw:
        last = max(last, r["rowid"])
        if r["assoc_type"] or r["is_system"] or r["is_service"] or r["item_type"]:
            continue
        has_att = bool(r["has_att"])
        text = attributedbody.resolve_text(r["text"], r["body"])
        if text is not None:
            text = text.replace(_OBJECT_REPLACEMENT, "").strip() or None
        if text is None and not has_att:
            continue
        guid = r["chat_guid"]
        participants = _participants(con, r["chat_id"], cache) if r["chat_id"] is not None else []
        is_group = chat_is_group(r["style"], guid or "", len(participants)) if guid else False
        if is_group:
            handle = None if r["is_from_me"] else r["sender"]
        else:
            # A 1:1's other party is the chat's own recipient; outgoing rows do not
            # always carry a handle_id, so do not rely on the row.
            handle = None
            if participants:
                handle = r["identifier"] if r["identifier"] in participants else participants[0]
            handle = handle or r["sender"] or r["identifier"]
        service = r["service"]
        kind = service_of(service).lower()
        if kind == "sms" and has_att:
            kind = "mms"
        out.append({
            "rowid": r["rowid"],
            "guid": r["guid"],
            "chat_id": r["chat_id"],
            "chat_guid": guid,
            "chat_name": r["display_name"] or None,
            "is_group": is_group,
            "is_from_me": bool(r["is_from_me"]),
            "handle": handle,
            "participants": participants,
            "service": service,
            "kind": kind,
            "text": text,
            "at_ms": appledb.chat_date_to_unix_ms(r["date"]),
            "has_attachments": has_att,
        })
    return out, last


def chat_target(con, chat_guid):
    """Where a send to this chat must go: {chat_guid, is_group, handle, service} or None.

    A group is always addressed by its chat guid, never to one member. For a 1:1,
    `handle` is the chat's own recipient: if the join table ever holds more than
    one handle, the one equal to chat_identifier wins over whichever is first.
    """
    rows = _dicts(con, "SELECT ROWID AS id, guid, style, chat_identifier AS identifier, "
                       "service_name FROM chat WHERE guid = ?", (chat_guid,))
    if not rows:
        return None
    c = rows[0]
    handles = [r[0] for r in con.execute(
        "SELECT h.id FROM chat_handle_join chj JOIN handle h ON h.ROWID = chj.handle_id "
        "WHERE chj.chat_id = ? ORDER BY (h.id = ?) DESC, chj.handle_id", (c["id"], c["identifier"]))]
    count = len({h for h in handles})
    is_group = chat_is_group(c["style"], c["guid"], count)
    handle = None if is_group else (handles[0] if handles else c["identifier"])
    return {"chat_guid": c["guid"], "is_group": is_group, "handle": handle,
            "service": c["service_name"]}


def service_for_handle(con, handle):
    """The service of the newest message with this handle, or None with no history.

    The newest message is what Apple actually used last, so an Android contact is
    reached on RCS (or SMS) instead of failing as iMessage.
    """
    if not handle:
        return None
    row = con.execute(
        "SELECT m.service FROM message m JOIN handle h ON h.ROWID = m.handle_id "
        "WHERE h.id = ? ORDER BY m.date DESC, m.ROWID DESC LIMIT 1", (handle,)).fetchone()
    if not row or not row[0]:
        return None
    return service_of(row[0])
