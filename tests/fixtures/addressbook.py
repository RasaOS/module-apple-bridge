# -*- coding: utf-8 -*-
"""Fixture builder: an AddressBook directory with only the tables and columns the reader uses.

Column names are Apple's own (ZABCDRECORD, ZABCDPHONENUMBER, ZABCDEMAILADDRESS).
Notes are never created: the reader does not read them.
"""
import datetime as dt
import os
import sqlite3

APPLE_EPOCH = 978307200


def apple_seconds(year, month, day):
    """UTC midnight of a date, as ZBIRTHDAY stores it (seconds since 2001-01-01)."""
    d = dt.datetime(year, month, day, tzinfo=dt.timezone.utc)
    return d.timestamp() - APPLE_EPOCH


def make_db(path, cards):
    """cards: list of dicts: uid, first, middle, last, org, nickname, title,
    bday=(apple_seconds, year_or_None), phones=[(label, number)], emails=[(label, addr)]."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE ZABCDRECORD (Z_PK INTEGER PRIMARY KEY, ZUNIQUEID TEXT, ZFIRSTNAME TEXT,
            ZMIDDLENAME TEXT, ZLASTNAME TEXT, ZORGANIZATION TEXT, ZNICKNAME TEXT,
            ZJOBTITLE TEXT, ZBIRTHDAY REAL, ZBIRTHDAYYEAR INTEGER);
        CREATE TABLE ZABCDPHONENUMBER (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
            ZFULLNUMBER TEXT, ZLABEL TEXT);
        CREATE TABLE ZABCDEMAILADDRESS (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
            ZADDRESS TEXT, ZLABEL TEXT);
    """)
    for pk, c in enumerate(cards, start=1):
        bday, byear = c.get("bday") or (None, None)
        con.execute("INSERT INTO ZABCDRECORD VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (pk, c.get("uid"), c.get("first"), c.get("middle"), c.get("last"),
                     c.get("org"), c.get("nickname"), c.get("title"), bday, byear))
        for label, number in c.get("phones", []):
            con.execute("INSERT INTO ZABCDPHONENUMBER (ZOWNER, ZFULLNUMBER, ZLABEL) VALUES (?,?,?)",
                        (pk, number, label))
        for label, addr in c.get("emails", []):
            con.execute("INSERT INTO ZABCDEMAILADDRESS (ZOWNER, ZADDRESS, ZLABEL) VALUES (?,?,?)",
                        (pk, addr, label))
    con.commit()
    con.close()
    return path


def make_book(root, sources):
    """sources: {relative_dir: [cards]}. '' is the root database, 'Sources/A' a source."""
    for rel, cards in sources.items():
        make_db(os.path.join(root, rel, "AddressBook-v22.abcddb"), cards)
    return root
