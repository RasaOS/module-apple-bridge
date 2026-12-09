# -*- coding: utf-8 -*-
"""Fixture Mail data: an Envelope Index, an Accounts4.sqlite and .emlx files.

Only the tables and columns the reader uses, under Apple's real names, built
in a scratch directory. No real mail, no real accounts.
"""
import os
import sqlite3

PERSONAL = "11111111-1111-1111-1111-111111111111"
WORK = "22222222-2222-2222-2222-222222222222"
OTHER = "33333333-3333-3333-3333-333333333333"
NOW = 1_800_000_000


def hours_ago(h):
    return NOW - int(h * 3600)


def emlx_bytes(rfc822, trailer=b'<?xml version="1.0"?><plist><dict/></plist>'):
    return b"%d\n" % len(rfc822) + rfc822 + trailer


def write_emlx(root, account, rowid, rfc822, name=None, box="INBOX"):
    d = os.path.join(root, account, box + ".mbox", "STORE", "Data", "1", "2", "Messages")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name or "%d.emlx" % rowid)
    with open(p, "wb") as fh:
        fh.write(emlx_bytes(rfc822))
    return p


def rfc822(mid, sender, subject, body, to="me@example.org"):
    return ("From: %s\r\nTo: %s\r\nSubject: %s\r\nDate: Tue, 01 Dec 2026 10:00:00 +0000\r\n"
            "Message-ID: <%s>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n%s\r\n"
            % (sender, to, subject, mid, body)).encode("utf-8")


def build(base):
    """Returns {root, index, accounts_db, ids: {name: rowid}, raw: {name: bytes}}."""
    root = os.path.join(base, "V10")
    os.makedirs(os.path.join(root, "MailData"))
    index = os.path.join(root, "MailData", "Envelope Index")
    con = sqlite3.connect(index)
    con.executescript("""
      CREATE TABLE addresses (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, address TEXT COLLATE NOCASE NOT NULL, comment TEXT COLLATE BINARY NOT NULL);
      CREATE TABLE subjects (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT COLLATE RTRIM NOT NULL);
      CREATE TABLE mailboxes (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT COLLATE BINARY NOT NULL);
      CREATE TABLE messages (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, sender INTEGER, subject_prefix TEXT, subject INTEGER NOT NULL,
        date_received INTEGER, mailbox INTEGER NOT NULL, read INTEGER NOT NULL DEFAULT 0,
        flagged INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0);
    """)

    def one(sql, *p):
        return con.execute(sql, p).lastrowid

    boxes = {
        "personal": one("INSERT INTO mailboxes (url) VALUES (?)", "imap://%s/INBOX" % PERSONAL),
        "trash": one("INSERT INTO mailboxes (url) VALUES (?)", "imap://%s/Deleted%%20Messages" % PERSONAL),
        "work": one("INSERT INTO mailboxes (url) VALUES (?)", "ews://%s/INBOX" % WORK),
        "other": one("INSERT INTO mailboxes (url) VALUES (?)", "imap://%s/INBOX" % OTHER),
        "legacy": one("INSERT INTO mailboxes (url) VALUES (?)", "imap://legacy%40example.com@host/INBOX"),
        "orphan": one("INSERT INTO mailboxes (url) VALUES (?)", "imap://44444444-4444-4444-4444-444444444444/INBOX"),
    }
    ids, raw = {}, {}

    def msg(name, box, sender, subject, hrs, prefix="", read=0, deleted=0, file=True, fname=None, mbox="INBOX"):
        a = one("INSERT INTO addresses (address, comment) VALUES (?, ?)", sender[0], sender[1])
        s = one("INSERT INTO subjects (subject) VALUES (?)", subject)
        rid = one("INSERT INTO messages (sender, subject_prefix, subject, date_received, mailbox, read, deleted) "
                  "VALUES (?,?,?,?,?,?,?)", a, prefix, s, hours_ago(hrs), boxes[box], read, deleted)
        ids[name] = rid
        return rid

    m1 = msg("m1", "personal", ("ana@example.com", "Ana"), "Dinner Friday", 1)
    m2 = msg("m2", "personal", ("bob@example.com", "Bob"), "Invoice 100%_due", 5, prefix="Re: ", read=1)
    m3 = msg("m3", "work", ("boss@example.org", "The Boss"), "Standup notes", 2)
    mo = msg("other", "other", ("x@example.com", "X"), "Family secret", 1)
    mg = msg("gone", "personal", ("d@example.com", "D"), "Deleted flag", 1, deleted=1)
    mt = msg("trash", "trash", ("t@example.com", "T"), "In the trash", 1)
    mold = msg("old", "personal", ("old@example.com", "Old"), "Ancient", 24 * 30)
    mnf = msg("nofile", "personal", ("n@example.com", "N"), "Not downloaded", 40)
    ml = msg("legacy", "legacy", ("l@example.com", "Legacy"), "Legacy account", 3)
    mor = msg("orphan", "orphan", ("z@example.com", "Z"), "Unknown account", 1)
    mpart = msg("partial", "personal", ("p@example.com", "P"), "Partial one", 6)
    con.commit()
    con.close()

    def put(name, account, rid, mid, sender, subject, body, **kw):
        raw[name] = rfc822(mid, sender, subject, body)
        write_emlx(root, account, rid, raw[name], name=kw.get("fname"))

    put("m1", PERSONAL, m1, "m1@example.com", "Ana <ana@example.com>", "Dinner Friday", "Free at 7? café")
    put("m2", PERSONAL, m2, "m2@example.com", "Bob <bob@example.com>", "Invoice 100%_due", "Pay now")
    put("m3", WORK, m3, "m3@example.com", "The Boss <boss@example.org>", "Standup notes", "Ship it")
    put("other", OTHER, mo, "other@example.com", "x@example.com", "Family secret", "not yours")
    put("old", PERSONAL, mold, "old@example.com", "old@example.com", "Ancient", "old")
    put("partial", PERSONAL, mpart, "partial@example.com", "p@example.com", "Partial one",
        "text only", fname="%d.partial.emlx" % mpart)
    put("orphan", "44444444-4444-4444-4444-444444444444", mor, "orphan@example.com", "z@example.com",
        "Unknown account", "no mapping")
    # `nofile` has no .emlx on disk; `legacy` has no uuid folder at all.

    accounts_db = os.path.join(base, "Accounts4.sqlite")
    acc = sqlite3.connect(accounts_db)
    acc.execute("CREATE TABLE ZACCOUNT (Z_PK INTEGER PRIMARY KEY, ZIDENTIFIER VARCHAR, ZUSERNAME VARCHAR, ZPARENTACCOUNT INTEGER)")
    ins = "INSERT INTO ZACCOUNT (ZIDENTIFIER, ZUSERNAME, ZPARENTACCOUNT) VALUES (?, ?, ?)"
    acc.execute(ins, (PERSONAL, "Me.Personal@Example.com", None))
    # The shape Mail really has: an IMAP child with no username under a parent that holds it.
    wp = acc.execute(ins, ("PARENT-WORK", "me@example.org", None)).lastrowid
    acc.execute(ins, (WORK, None, wp))
    op = acc.execute(ins, ("PARENT-OTHER", "family@example.com", None)).lastrowid
    acc.execute(ins, (OTHER, None, op))
    acc.commit()
    acc.close()
    return {"root": root, "index": index, "accounts_db": accounts_db, "ids": ids, "raw": raw,
            "personal": "me.personal@example.com", "work": "me@example.org"}
