# -*- coding: utf-8 -*-
"""calendar_db — read Calendar.app's own database, and write iCalendar.

Why not AppleEvents: on macOS 14 and later, enumerating events through
AppleEvents from a background (LaunchAgent) context stalls silently, even with
the permissions in place. Calendar.app keeps one consolidated cache of every
account (iCloud, Google CalDAV, Exchange, local) in Calendar.sqlitedb, so this
module reads that file, read-only, through appledb.open_ro. Writes, which have
no database route, go through calendar_write (AppleScript, argv only).

Floating times. A FLOATING time (start_tz '_float': every all-day event, and
any event with no time zone) means a wall-clock time, "10:00 wherever you
are". Calendar stores it as if that clock were UTC: an all-day event on Oct 12
is stored as 2026-10-12T00:00Z. Read as a real instant it lands on the evening
of Oct 11 in any zone west of UTC: the wrong day. So the UTC fields are taken
as the wall clock, and no machine time zone is involved. The iCalendar written
from it is floating too (DTSTART without Z or TZID, or VALUE=DATE).
`schedule import` places a floating DTSTART in the calendar's own home time
zone, which is the meaning "floating" has.

Recurring events. CalendarItem holds the master row; OccurrenceCache holds
the instances Calendar has pre-computed for a sliding window. Both are read
and an instance is emitted as an event of its own with a derived stable UID
(<uuid>-<start>), because the cache is the only place those instances are
known. OccurrenceCache stores all-day instances at LOCAL midnight (already
shifted), so those are the one place the machine's zone is used. No RRULE is
written for them (a master emitted with an RRULE next to its own instances
would double every occurrence); `rrule` is returned for information only.

Left out, as the original left them out: hidden items, phantom masters,
Reminders (entity_type 1), and rows with no title. Added here: cancelled
events and events the owner declined are skipped, and CalDAV scheduling
inboxes (copies of invitations, with the same name as the real calendar) are
not read as events.
"""
import datetime as _dt
import re
import sqlite3

from . import appledb

#: Floating times sit up to ~14 h either side of the instant they would mean, so the SQL
#: window is widened by this and the exact window applied after conversion.
FLOAT_SLACK_S = 14 * 3600

_FREQ = {1: "DAILY", 2: "WEEKLY", 3: "MONTHLY", 4: "YEARLY"}
_CANCELLED = 3        # EKEventStatusCanceled
_TENTATIVE = 2
_DECLINED = 3         # EKParticipantStatusDeclined
_REMINDER = 1         # CalendarItem.entity_type of a Reminder


def _cols(con, table):
    try:
        return {r[1] for r in con.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.Error:
        return set()


def _kind(external_id):
    e = external_id or ""
    if re.search(r"/inbox/?$", e):
        return "inbox"
    if re.search(r"/events/?$", e):
        return "events"
    return "other"


def read_calendars(con):
    """Calendars and the account each belongs to -> [dict].

    id (Calendar UUID), title, account (the Store name, lower-cased; '' when
    unknown), kind ('events' | 'inbox' | 'other'), writable.

    Calendar scripting knows calendars only by NAME, and a name can repeat
    across accounts, so the account must come from this database. `writable`
    is only a hint: sharing_status 0 is user-owned; 2 is shared or subscribed,
    and the database cannot tell a read-only holiday feed from a writable
    shared calendar. The write itself is the real test.
    """
    cc = _cols(con, "Calendar")
    share = "c.sharing_status" if "sharing_status" in cc else "NULL"
    uid = "c.UUID" if "UUID" in cc else "NULL"
    ext = "c.external_id" if "external_id" in cc else "NULL"
    rows = con.execute(
        "SELECT c.ROWID AS rid, %s AS uuid, c.title AS title, s.name AS account, "
        "%s AS ext, %s AS sharing FROM Calendar c LEFT JOIN Store s ON s.ROWID = c.store_id "
        "WHERE c.title IS NOT NULL ORDER BY c.title, c.ROWID" % (uid, ext, share)).fetchall()
    out = []
    for r in rows:
        if r["title"] == "Default":
            continue
        out.append({
            "id": r["uuid"] or "calendar-%d" % r["rid"],
            "title": r["title"],
            "account": (r["account"] or "").lower(),
            "kind": _kind(r["ext"]),
            "writable": r["sharing"] == 0,
        })
    return out


def _wall(stored_unix):
    """A floating value: the stored UTC fields ARE the wall clock."""
    return _dt.datetime.fromtimestamp(stored_unix, tz=_dt.timezone.utc).replace(tzinfo=None)


def _local_wall(unix):
    """An instant -> the machine's local wall clock (only for cached all-day instances)."""
    return _dt.datetime.fromtimestamp(unix)


def _stamp(d, with_time=True):
    return d.strftime("%Y%m%dT%H%M%S") if with_time else d.strftime("%Y%m%d")


def _rrule(freq, interval, count, until_apple, specifier):
    """Simple recurrences only; a rule with day/position detail is not guessed."""
    if specifier or freq not in _FREQ:
        return None
    parts = ["FREQ=" + _FREQ[freq]]
    if interval and int(interval) > 1:
        parts.append("INTERVAL=%d" % int(interval))
    if count and int(count) > 0:
        parts.append("COUNT=%d" % int(count))
    elif until_apple and float(until_apple) > 0:
        parts.append("UNTIL=" + appledb.iso_utc(appledb.cocoa_to_unix(until_apple))
                     .replace("-", "").replace(":", ""))
    return ";".join(parts)


def read_events(con, start_unix, end_unix, calendars=None):
    """Events whose start falls in [start_unix, end_unix) -> [dict], sorted by start.

    Each dict: uid, calendar, calendar_id, account, title, location, notes,
    start, end, all_day, floating, tz, rrule, status, occurrence.

    start / end are strings: all-day 'YYYY-MM-DD' (end EXCLUSIVE, as iCalendar
    wants it); floating timed 'YYYY-MM-DDTHH:MM:SS' with no zone; anything else
    UTC 'YYYY-MM-DDTHH:MM:SSZ'. `tz` is the zone Calendar recorded (None when
    floating); the instant is already absolute.

    `calendars` limits the read to those titles (or ids); None or empty reads all.
    """
    ci = _cols(con, "CalendarItem")
    has_loc = "location_id" in ci and _cols(con, "Location")
    has_part = "self_attendee_id" in ci and _cols(con, "Participant")
    rec_cols = _cols(con, "Recurrence")
    has_rec = {"owner_id", "frequency"} <= rec_cols

    def opt(col, sql="NULL"):
        return ("ci.%s" % col) if col in ci else sql

    select_common = (
        "ci.ROWID AS rowid, ci.UUID AS uuid, ci.summary AS title, ci.description AS notes, "
        "ci.all_day AS all_day, {status} AS status, c.title AS calendar, c.UUID AS calendar_id, "
        "s.name AS account, c.external_id AS ext, {loc} AS location, {decl} AS declined, "
        "{freq} AS r_freq, {intv} AS r_int, {cnt} AS r_cnt, {until} AS r_until, "
        "{spec} AS r_spec"
    ).format(
        status=opt("status"),
        loc="l.title" if has_loc else "NULL",
        decl="p.status" if has_part else "NULL",
        freq="r.frequency" if has_rec else "NULL",
        intv="r.interval" if "interval" in rec_cols else "NULL",
        cnt="r.count" if "count" in rec_cols else "NULL",
        until="r.end_date" if "end_date" in rec_cols else "NULL",
        spec="r.specifier" if "specifier" in rec_cols else "NULL",
    )
    joins = ("LEFT JOIN Store s ON s.ROWID = c.store_id "
             + ("LEFT JOIN Location l ON l.ROWID = ci.location_id " if has_loc else "")
             + ("LEFT JOIN Participant p ON p.ROWID = ci.self_attendee_id " if has_part else "")
             + ("LEFT JOIN Recurrence r ON r.owner_id = ci.ROWID " if has_rec else ""))
    float_expr = "CASE WHEN ci.start_tz = '_float' THEN 1 ELSE 0 END" \
        if "start_tz" in ci else "0"
    tz_expr = "ci.start_tz" if "start_tz" in ci else "NULL"
    phantom = "AND (ci.phantom_master IS NULL OR ci.phantom_master = 0) " \
        if "phantom_master" in ci else ""
    hidden = "AND ci.hidden = 0 " if "hidden" in ci else ""

    lo = appledb.unix_to_cocoa(start_unix - FLOAT_SLACK_S)
    hi = appledb.unix_to_cocoa(end_unix + FLOAT_SLACK_S)
    sql = (
        "SELECT %s, ci.start_date AS s, ci.end_date AS e, %s AS floating, %s AS tz, "
        "0 AS occ FROM CalendarItem ci LEFT JOIN Calendar c ON c.ROWID = ci.calendar_id %s "
        "WHERE 1=1 %s AND ci.entity_type != %d %s AND ci.start_date IS NOT NULL "
        "AND ci.start_date >= ? AND ci.start_date < ? " % (
            select_common, float_expr, tz_expr, joins, hidden, _REMINDER, phantom))
    params = [lo, hi]
    if _cols(con, "OccurrenceCache"):
        sql += (
            "UNION ALL SELECT %s, oc.occurrence_date AS s, oc.occurrence_end_date AS e, "
            "0 AS floating, %s AS tz, 1 AS occ FROM OccurrenceCache oc "
            "JOIN CalendarItem ci ON ci.ROWID = oc.event_id "
            "LEFT JOIN Calendar c ON c.ROWID = oc.calendar_id %s "
            "WHERE 1=1 %s AND ci.entity_type != %d AND oc.occurrence_date IS NOT NULL "
            "AND oc.occurrence_date >= ? AND oc.occurrence_date < ? " % (
                select_common, tz_expr, joins, hidden, _REMINDER))
        params += [lo, hi]
    sql += "ORDER BY s"

    wanted = {w.lower() for w in (calendars or [])}
    seen, out = set(), []
    for r in con.execute(sql, params):
        if not r["title"] or r["s"] is None or r["e"] is None:
            continue
        if _kind(r["ext"]) == "inbox":
            continue
        if wanted and not ({(r["calendar"] or "").lower(), (r["calendar_id"] or "").lower()}
                           & wanted):
            continue
        if r["status"] == _CANCELLED or r["declined"] == _DECLINED:
            continue
        s_unix = appledb.cocoa_to_unix(r["s"])
        e_unix = appledb.cocoa_to_unix(r["e"])
        floating = bool(r["floating"])
        # Exact window. A floating value is compared as stored (wall clock read as UTC).
        if not (start_unix <= s_unix < end_unix):
            continue
        all_day = bool(r["all_day"])
        occurrence = bool(r["occ"])
        if floating:
            ws, we = _wall(s_unix), _wall(e_unix)
        elif all_day and occurrence:
            ws, we = _local_wall(s_unix), _local_wall(e_unix)
        else:
            ws = we = None
        if all_day:
            if ws is None:      # an all-day row that is not floating: its UTC date
                ws, we = _wall(s_unix), _wall(e_unix)
            first = ws.date()
            # Apple ends an all-day event at 23:59:59 of its last day; iCalendar's DTEND is
            # the first day AFTER. The second before `we` is on the last day either way.
            last = (we - _dt.timedelta(seconds=1)).date()
            excl = max(last, first) + _dt.timedelta(days=1)
            start_s, end_s = first.isoformat(), excl.isoformat()
        elif floating:
            start_s, end_s = ws.isoformat(timespec="seconds"), we.isoformat(timespec="seconds")
        else:
            start_s, end_s = appledb.iso_utc(s_unix), appledb.iso_utc(e_unix)
        key = (start_s, r["title"], r["calendar"] or "")
        if key in seen:
            continue
        seen.add(key)
        base = r["uuid"] or "apple-calendar-item-%d" % r["rowid"]
        uid = base
        if occurrence:
            uid = "%s-%s" % (base, re.sub(r"\D", "", start_s))
        out.append({
            "uid": uid,
            "calendar": r["calendar"] or "",
            "calendar_id": r["calendar_id"] or "",
            "account": (r["account"] or "").lower(),
            "title": r["title"],
            "location": r["location"] or None,
            "notes": r["notes"] or None,
            "start": start_s,
            "end": end_s,
            "all_day": all_day,
            "floating": floating,
            "tz": None if floating or r["tz"] in (None, "", "_float") else r["tz"],
            "rrule": _rrule(r["r_freq"], r["r_int"], r["r_cnt"], r["r_until"], r["r_spec"])
            if not occurrence else None,
            "status": "tentative" if r["status"] == _TENTATIVE else "confirmed",
            "occurrence": occurrence,
        })
    out.sort(key=lambda e: (e["start"], e["title"], e["uid"]))
    return out


# ---------------------------------------------------------------- iCalendar

def _esc(s):
    s = (s or "").replace("\r\n", "\n").replace("\r", "\n")
    return s.replace("\\", "\\\\").replace(";", "\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line):
    """RFC 5545 sec. 3.1: at most 75 octets a line, never split inside a character."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    chunks, start, limit = [], 0, 75
    while start < len(raw):
        end = min(start + limit, len(raw))
        while end < len(raw) and (raw[end] & 0xC0) == 0x80:
            end -= 1
        chunks.append(raw[start:end].decode("utf-8"))
        start, limit = end, 74
    return "\r\n ".join(chunks)


def _compact(iso):
    return re.sub(r"[-:]", "", iso)


def to_ics(events, stamp=None):
    """events (read_events output) -> iCalendar text, CRLF lines.

    Accepted by `schedule import FILE.ics --update`, which matches on UID: the
    Calendar item's UUID, so a re-sync refreshes the event instead of adding a
    second. All-day events are VALUE=DATE; floating timed events are floating
    local times (no Z, no TZID); everything else is written in UTC. A timed
    event that ends when it starts gets 30 minutes, because the importer
    refuses a zero-length event.
    """
    stamp = stamp or _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//RasaOS//apple-bridge//EN",
             "CALSCALE:GREGORIAN"]
    for e in events:
        lines += ["BEGIN:VEVENT", _fold("UID:" + _esc(e["uid"])), "DTSTAMP:" + stamp]
        if e["all_day"]:
            lines.append("DTSTART;VALUE=DATE:" + _compact(e["start"]))
            lines.append("DTEND;VALUE=DATE:" + _compact(e["end"]))
        else:
            start, end = e["start"], e["end"]
            if end <= start:
                fmt = "%Y-%m-%dT%H:%M:%SZ" if start.endswith("Z") else "%Y-%m-%dT%H:%M:%S"
                end = (_dt.datetime.strptime(start, fmt)
                       + _dt.timedelta(minutes=30)).strftime(fmt)
            lines.append("DTSTART:" + _compact(start))
            lines.append("DTEND:" + _compact(end))
        lines.append(_fold("SUMMARY:" + _esc(e["title"])))
        if e.get("location"):
            lines.append(_fold("LOCATION:" + _esc(e["location"])))
        if e.get("notes"):
            lines.append(_fold("DESCRIPTION:" + _esc(e["notes"])))
        lines.append("STATUS:" + ("TENTATIVE" if e.get("status") == "tentative" else "CONFIRMED"))
        if e.get("calendar"):
            lines.append(_fold("X-APPLE-BRIDGE-CALENDAR:" + _esc(e["calendar"])))
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "".join(l + "\r\n" for l in lines)
