# -*- coding: utf-8 -*-
"""Fixture builder: a throwaway chat.db with the real schema and invented rows.

Every number is in the +1 555 010 01xx block and every email is on example.org,
so nothing here can belong to a real person.
"""
import os
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = os.path.join(HERE, "chat-schema.sql")
APPLE_EPOCH = 978307200

A = "+15550100101"
B = "+15550100102"
C = "+15550100103"
D = "dana@example.org"


def apple_ns(unix_ms):
    """Unix ms -> chat.db nanoseconds since 2001-01-01."""
    return int((unix_ms / 1000.0 - APPLE_EPOCH) * 1e9)


def blob(text):
    """A crafted attributedBody blob in the layout the naive extractor reads."""
    raw = text.encode("utf-8")
    if len(raw) < 0x81:
        length = bytes([len(raw)])
    elif len(raw) < 0x10000:
        length = b"\x81" + len(raw).to_bytes(2, "little")
    else:
        length = b"\x82" + len(raw).to_bytes(4, "little")
    head = (b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00"
            b"\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+")
    return head + length + raw + b"\x86\x84\x02iI\x01"


class Fixture(object):
    def __init__(self, path):
        self.path = path
        self.con = sqlite3.connect(path)
        with open(SCHEMA, encoding="utf-8") as fh:
            self.con.executescript(fh.read())
        self.con.commit()
        self._n = 0

    def close(self):
        self.con.commit()
        self.con.close()

    def handle(self, ident, service="iMessage"):
        cur = self.con.execute("insert into handle(id, country, service) values(?,?,?)",
                               (ident, "us", service))
        return cur.lastrowid

    def chat(self, guid, style, identifier, handles=(), display_name=None, service="iMessage"):
        cur = self.con.execute(
            "insert into chat(guid, style, chat_identifier, service_name, display_name) "
            "values(?,?,?,?,?)", (guid, style, identifier, service, display_name))
        for h in handles:
            self.con.execute("insert into chat_handle_join(chat_id, handle_id) values(?,?)",
                             (cur.lastrowid, h))
        return cur.lastrowid

    def message(self, chat=None, text=None, body=None, handle=0, service="iMessage",
                from_me=False, at_ms=1_700_000_000_000, assoc_type=0, attachments=0,
                system=0, service_msg=0, item_type=0):
        self._n += 1
        cur = self.con.execute(
            "insert into message(guid, text, attributedBody, handle_id, service, date, "
            "is_from_me, associated_message_type, is_system_message, is_service_message, "
            "item_type) values(?,?,?,?,?,?,?,?,?,?,?)",
            ("G-%04d" % self._n, text, blob(body) if body is not None else None, handle,
             service, apple_ns(at_ms), 1 if from_me else 0, assoc_type, system, service_msg,
             item_type))
        mid = cur.lastrowid
        if chat is not None:
            self.con.execute("insert into chat_message_join(chat_id, message_id, message_date) "
                             "values(?,?,?)", (chat, mid, apple_ns(at_ms)))
        for i in range(attachments):
            a = self.con.execute("insert into attachment(guid, original_guid, filename) "
                                 "values(?,?,?)", ("A-%d-%d" % (mid, i), "O-%d-%d" % (mid, i),
                                                   "pic%d.jpg" % i)).lastrowid
            self.con.execute("insert into message_attachment_join(message_id, attachment_id) "
                             "values(?,?)", (mid, a))
        self.con.commit()
        return mid


def standard(path):
    """The shared scenario. Returns (Fixture, ids dict)."""
    fx = Fixture(path)
    ha = fx.handle(A, "iMessage")
    hb = fx.handle(B, "RCS")
    hc = fx.handle(C, "SMS")
    hd = fx.handle(D, "iMessage")
    c1 = fx.chat("iMessage;-;" + A, 45, A, [ha])
    c2 = fx.chat("RCS;-;" + B, 45, B, [hb], service="RCS")
    c3 = fx.chat("SMS;-;" + C, 45, C, [hc], service="SMS")
    cg = fx.chat("iMessage;+;chat100000001", 43, "chat100000001", [ha, hd], "Book club")
    ids = {"ha": ha, "hb": hb, "hc": hc, "hd": hd, "c1": c1, "c2": c2, "c3": c3, "cg": cg}
    ids["plain"] = fx.message(c1, text="hello there", handle=ha, at_ms=1_700_000_001_000)
    ids["blob"] = fx.message(c1, body="typed on the mac", handle=0, from_me=True,
                             at_ms=1_700_000_002_000)
    ids["tapback"] = fx.message(c1, text='Loved "hello there"', handle=ha, assoc_type=2000)
    ids["system"] = fx.message(cg, text="renamed the group", handle=ha, system=1)
    ids["rcs"] = fx.message(c2, text="from android", handle=hb, service="RCS",
                            at_ms=1_700_000_003_000)
    ids["mms"] = fx.message(c3, text="￼", handle=hc, service="SMS", attachments=1,
                            at_ms=1_700_000_004_000)
    ids["group_in"] = fx.message(cg, text="who is in", handle=hd, at_ms=1_700_000_005_000)
    ids["group_out"] = fx.message(cg, text="I am", handle=0, from_me=True,
                                  at_ms=1_700_000_006_000)
    ids["empty"] = fx.message(c1, text=None, handle=ha)
    return fx, ids
