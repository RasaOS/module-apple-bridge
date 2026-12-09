# -*- coding: utf-8 -*-
"""appledb — the one way this module opens an Apple database: READ-ONLY.

Every Apple store this bridge reads (Messages chat.db, the AddressBook
.abcddb files, the Calendar database, Mail's Envelope Index) is opened here
and nowhere else, through a SQLite URI with mode=ro plus PRAGMA query_only.
A write through one of these handles is an error raised by SQLite itself,
not a convention (invariant AB-01; tests prove it).

immutable=1 is NOT used: these databases are live and in WAL mode, and
immutable would let SQLite skip the WAL and read a stale or torn snapshot.

Time: Apple stores time in three ways and every reader converts through
here, so one table of rules covers them all:
  * Core Data / Cocoa: seconds since 2001-01-01 UTC (Calendar, Contacts)
  * chat.db `date`: nanoseconds since 2001-01-01 on current macOS, seconds
    on old databases (a value above 1e12 is nanoseconds)
  * Mail's Envelope Index: Unix seconds
"""
import datetime as _dt
import os
import sqlite3
from urllib.parse import quote

APPLE_EPOCH_UNIX = 978307200  # 2001-01-01T00:00:00Z in Unix seconds


class AccessDenied(Exception):
    """The database exists but this process may not read it (Full Disk Access)."""


class Missing(Exception):
    """The database is not where it was looked for."""


def open_ro(path):
    """Open an Apple SQLite database read-only. Raises Missing or AccessDenied."""
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        # Under a TCC-protected folder a missing grant can look like a missing
        # file: os.path.exists is False when the folder cannot be listed.
        parent = os.path.dirname(path)
        if os.path.isdir(parent) and not os.access(parent, os.R_OK | os.X_OK):
            raise AccessDenied(fda_hint(path))
        raise Missing("no database at %s" % path)
    uri = "file:%s?mode=ro" % quote(os.path.abspath(path))
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
        con.execute("PRAGMA query_only = ON")
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if "unable to open" in msg or "authorization denied" in msg or "not authorized" in msg:
            raise AccessDenied(fda_hint(path))
        raise
    con.row_factory = sqlite3.Row
    return con


def fda_hint(path):
    return ("cannot read %s: this process has no Full Disk Access. Grant it to the exact "
            "binary that runs the bridge (see `apple-bridge doctor` for its real path) in "
            "System Settings > Privacy & Security > Full Disk Access, then restart it." % path)


def chat_date_to_unix_ms(value):
    """chat.db message.date (ns or s since 2001) -> Unix milliseconds; 0/None -> None."""
    if not value:
        return None
    value = int(value)
    if abs(value) > 1_000_000_000_000:  # nanoseconds (High Sierra and later)
        return value // 1_000_000 + APPLE_EPOCH_UNIX * 1000
    return (value + APPLE_EPOCH_UNIX) * 1000


def cocoa_to_unix(value):
    """Core Data seconds since 2001 -> Unix seconds (float); None stays None."""
    if value is None:
        return None
    return float(value) + APPLE_EPOCH_UNIX


def unix_to_cocoa(value):
    return float(value) - APPLE_EPOCH_UNIX


def iso_utc(unix_seconds):
    """Unix seconds -> '2026-01-02T03:04:05Z'."""
    t = _dt.datetime.fromtimestamp(float(unix_seconds), tz=_dt.timezone.utc)
    return t.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_ms(unix_ms):
    return iso_utc(unix_ms / 1000.0)
