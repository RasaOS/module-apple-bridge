# -*- coding: utf-8 -*-
"""calendar_write — create one event in Calendar.app, only on an allowlisted calendar.

Fail closed: `actions.calendar_write` in the config is a list of calendar
names, and an empty list means NOTHING is writable. check_allowed raises
before anything is sent to Calendar.app.

Why a long timeout: Calendar.app is slow to write to Google and other CalDAV
calendars (creating can take several seconds to a quarter of a minute; finding
and removing an event is slower still), so a write gets 120 s where a read
gets seconds. A timeout is reported as UNKNOWN, not as failure: the event may
well have been created, so it is never retried (a retry could add it twice).

Why dates come in as numbers: AppleScript parses a date string with the
machine's locale ("3/4/26" is March or April depending on the Mac, and
"4 March" fails on some), so a string date silently lands on the wrong day. The
script receives year, month, day, hours and minutes as separate argv numbers
and builds the date from its parts, which has the same meaning on every Mac.
It sets the day to 1 before the month, so a 31st can never overflow a short
month on the way.

Every value reaches the script as argv, never as script text, so a quote,
backslash or newline in a title or note arrives exactly as written.
"""
import datetime as _dt

from . import applescript

WRITE_TIMEOUT = 120.0

SCRIPT = '''
-- Build a date from numbers: no locale-dependent date-string parsing.
on makeDate(y, mo, d, h, mi)
    set r to current date
    set day of r to 1
    set year of r to y
    set month of r to mo
    set day of r to d
    set time of r to (h * 3600 + mi * 60)
    return r
end makeDate

on run argv
    set calName to item 1 of argv
    set theTitle to item 2 of argv
    set startDate to my makeDate((item 3 of argv) as integer, (item 4 of argv) as integer, (item 5 of argv) as integer, (item 6 of argv) as integer, (item 7 of argv) as integer)
    set endDate to my makeDate((item 8 of argv) as integer, (item 9 of argv) as integer, (item 10 of argv) as integer, (item 11 of argv) as integer, (item 12 of argv) as integer)
    set isAllDay to ((item 13 of argv) is "true")
    set theLocation to item 14 of argv
    set theNotes to item 15 of argv
    tell application "Calendar"
        set theCal to calendar calName
        set ev to make new event at end of events of theCal with properties {summary:theTitle, start date:startDate, end date:endDate, allday event:isAllDay}
        if theLocation is not "" then set location of ev to theLocation
        if theNotes is not "" then set description of ev to theNotes
        return uid of ev
    end tell
end run
'''


def check_allowed(calendar, allowlist):
    """Raise ValueError unless `calendar` is exactly one of the allowlisted names.

    An empty or missing allowlist allows nothing. Names are compared exactly:
    Calendar.app addresses a calendar by its name, and a near-match is a
    different calendar.
    """
    if not allowlist:
        raise ValueError("calendar writes are off: actions.calendar_write is empty")
    if not calendar or not str(calendar).strip():
        raise ValueError("a calendar name is required")
    if calendar not in list(allowlist):
        raise ValueError("calendar %r is not in actions.calendar_write" % calendar)


def _parts(iso, field):
    """ISO date or date-time -> (datetime, [y, m, d, h, mi]) in the Mac's local wall clock.

    A value with an offset or Z is converted to local time (AppleScript works
    in local time); a value without one is taken as the local wall clock.
    """
    try:
        d = _dt.datetime.fromisoformat(str(iso))
    except ValueError:
        raise ValueError("%s %r is not an ISO date or date-time" % (field, iso))
    if d.tzinfo is not None:
        d = d.astimezone().replace(tzinfo=None)
    return d, [d.year, d.month, d.day, d.hour, d.minute]


def build_argv(payload):
    """Validate the payload and return the argv list for SCRIPT."""
    title = (payload.get("title") or "").strip()
    if not title:
        raise ValueError("title is required")
    start, sp = _parts(payload.get("start"), "start")
    end, ep = _parts(payload.get("end"), "end")
    if end < start:
        raise ValueError("end is before start")
    return ([payload["calendar"], payload["title"]] + sp + ep +
            ["true" if payload.get("all_day") else "false",
             payload.get("location") or "", payload.get("notes") or ""])


def perform(payload, runner=None, allowlist=None):
    """Create the event. Returns an applescript.Outcome.

    `allowlist` is actions.calendar_write; None is treated as empty, so a
    caller that forgets it cannot write. ValueError (not allowed, bad payload)
    is raised BEFORE anything runs. A timeout comes back as UNKNOWN and is
    never retried.
    """
    check_allowed(payload.get("calendar"), allowlist)
    argv = build_argv(payload)
    return applescript.run(SCRIPT, argv, timeout=WRITE_TIMEOUT, runner=runner)
