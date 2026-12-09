# -*- coding: utf-8 -*-
"""Fixture builder: a Calendar.sqlitedb with only the tables and columns the reader uses.

Names are Apple's own (Store, Calendar, CalendarItem, OccurrenceCache, Location,
Participant, Recurrence). Dates are stored as Apple stores them: REAL seconds since
2001-01-01 UTC. A floating event is stored as its wall clock read as UTC.
"""
import datetime as dt
import sqlite3

APPLE_EPOCH = 978307200


def apple(iso):
    """'2026-10-12T15:00:00Z' -> Apple seconds."""
    d = dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return d.timestamp() - APPLE_EPOCH


def unix(iso):
    return apple(iso) + APPLE_EPOCH


SCHEMA = """
CREATE TABLE Store (ROWID INTEGER PRIMARY KEY, name TEXT, type INTEGER);
CREATE TABLE Calendar (ROWID INTEGER PRIMARY KEY, UUID TEXT, title TEXT, store_id INTEGER,
    external_id TEXT, sharing_status INTEGER);
CREATE TABLE Location (ROWID INTEGER PRIMARY KEY, title TEXT);
CREATE TABLE Participant (ROWID INTEGER PRIMARY KEY, status INTEGER);
CREATE TABLE CalendarItem (ROWID INTEGER PRIMARY KEY, UUID TEXT, summary TEXT, start_date REAL,
    end_date REAL, description TEXT, all_day INTEGER, calendar_id INTEGER, hidden INTEGER,
    entity_type INTEGER, phantom_master INTEGER, start_tz TEXT, status INTEGER,
    location_id INTEGER, self_attendee_id INTEGER);
CREATE TABLE OccurrenceCache (day REAL, event_id INTEGER, calendar_id INTEGER,
    occurrence_date REAL, occurrence_end_date REAL);
CREATE TABLE Recurrence (ROWID INTEGER PRIMARY KEY, owner_id INTEGER, frequency INTEGER,
    interval INTEGER, count INTEGER, end_date REAL, specifier TEXT);
"""


class Builder(object):
    def __init__(self, path):
        self.con = sqlite3.connect(path)
        self.con.executescript(SCHEMA)
        self._item = 0

    def store(self, rowid, name):
        self.con.execute("INSERT INTO Store VALUES (?,?,2)", (rowid, name))

    def calendar(self, rowid, uuid, title, store_id, ext, sharing=0):
        self.con.execute("INSERT INTO Calendar VALUES (?,?,?,?,?,?)",
                         (rowid, uuid, title, store_id, ext, sharing))

    def location(self, rowid, title):
        self.con.execute("INSERT INTO Location VALUES (?,?)", (rowid, title))

    def participant(self, rowid, status):
        self.con.execute("INSERT INTO Participant VALUES (?,?)", (rowid, status))

    def item(self, uuid, title, start, end, cal=1, all_day=0, tz="_float", notes=None,
             hidden=0, entity=2, phantom=0, status=1, location=None, attendee=None):
        self._item += 1
        self.con.execute("INSERT INTO CalendarItem VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (self._item, uuid, title, apple(start), apple(end), notes, all_day,
                          cal, hidden, entity, phantom, tz, status, location, attendee))
        return self._item

    def occurrence(self, event_id, start, end, cal=1):
        self.con.execute("INSERT INTO OccurrenceCache VALUES (?,?,?,?,?)",
                         (apple(start), event_id, cal, apple(start), apple(end)))

    def recurrence(self, owner, frequency, interval=1, count=0, specifier=None):
        self.con.execute("INSERT INTO Recurrence (owner_id, frequency, interval, count, "
                         "end_date, specifier) VALUES (?,?,?,?,0,?)",
                         (owner, frequency, interval, count, specifier))

    def close(self):
        self.con.commit()
        self.con.close()
