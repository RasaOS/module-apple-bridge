# -*- coding: utf-8 -*-
"""calendar_db and calendar_write: floating all-day events, accounts, allowlist, argv, iCalendar."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "content", "bin"))
sys.path.insert(0, os.path.join(HERE, "fixtures"))

import calendardb as fx  # noqa: E402
from rasa_apple_bridge import appledb, applescript, calendar_db, calendar_write  # noqa: E402

SCHED_BIN = os.path.join(os.path.dirname(ROOT), "module-schedule", "content", "bin")
HAVE_SCHEDULE = os.path.isdir(os.path.join(SCHED_BIN, "rasa_schedule"))

WINDOW = (fx.unix("2026-10-01T00:00:00Z"), fx.unix("2026-11-01T00:00:00Z"))
HOSTILE = 'Quote " back\\slash; semi, comma\nnewline \r lone-cr $(x) `y` \'z\''


def build(path):
    b = fx.Builder(path)
    b.store(1, "Person@Example.org")
    b.store(2, "Work@Example.org")
    b.store(3, "Default")
    b.calendar(1, "CAL-PERSONAL", "Personal", 1, "/cal/person/events/", 0)
    b.calendar(2, "CAL-WORK", "Work", 2, "/cal/work/events/", 0)
    b.calendar(3, "CAL-WORK-INBOX", "Work", 2, "/cal/work/inbox/", 2)   # same NAME as the real one
    b.calendar(4, "CAL-HOLIDAYS", "Holidays", 1, "/subscribed/holidays", 2)
    b.calendar(5, "CAL-DEFAULT", "Default", 3, None, None)
    b.location(1, "Dental Office")
    b.participant(1, 3)   # declined
    b.participant(2, 2)   # accepted
    # all-day, floating: the real database stores midnight "UTC" for the wall-clock date
    b.item("u-allday", "Holiday", "2026-10-12T00:00:00Z", "2026-10-12T23:59:59Z", all_day=1)
    # timed, real zone, with a location and awkward notes
    b.item("u-timed", "Dentist", "2026-10-12T15:00:00Z", "2026-10-12T16:00:00Z",
           tz="America/Chicago", notes="Bring forms, X-rays; ask about\nfloss", location=1)
    # floating TIMED: 12:00 wall clock
    b.item("u-float", "Lunch", "2026-10-12T12:00:00Z", "2026-10-12T13:00:00Z")
    # recurring all-day master whose instances live in OccurrenceCache at LOCAL midnight (CDT)
    rec = b.item("u-rec", "Trash day", "2026-01-01T00:00:00Z", "2026-01-01T23:59:59Z", all_day=1)
    b.recurrence(rec, 2, interval=1)
    b.occurrence(rec, "2026-10-13T05:00:00Z", "2026-10-14T04:59:59Z")
    b.occurrence(rec, "2026-10-20T05:00:00Z", "2026-10-21T04:59:59Z")
    # a recurring master that is itself in the window AND has a cache twin: one event, not two
    twin = b.item("u-twin", "Standup", "2026-10-14T14:00:00Z", "2026-10-14T14:15:00Z",
                  cal=2, tz="UTC")
    b.occurrence(twin, "2026-10-14T14:00:00Z", "2026-10-14T14:15:00Z", cal=2)
    b.occurrence(twin, "2026-10-15T14:00:00Z", "2026-10-15T14:15:00Z", cal=2)
    b.item("u-multi", "Conference", "2026-10-14T00:00:00Z", "2026-10-16T23:59:59Z", all_day=1)
    b.item("u-zero", "Reminder-ish", "2026-10-17T09:00:00Z", "2026-10-17T09:00:00Z",
           cal=2, tz="UTC")
    b.item("u-tent", "Maybe", "2026-10-18T09:00:00Z", "2026-10-18T10:00:00Z",
           tz="UTC", status=2)
    b.item("u-hostile", HOSTILE, "2026-10-19T09:00:00Z", "2026-10-19T10:00:00Z", tz="UTC",
           notes=HOSTILE)
    # what must NOT come back
    b.item("u-cancelled", "Cancelled", "2026-10-12T09:00:00Z", "2026-10-12T10:00:00Z",
           tz="UTC", status=3)
    b.item("u-declined", "Declined", "2026-10-12T10:00:00Z", "2026-10-12T11:00:00Z",
           tz="UTC", attendee=1)
    b.item("u-accepted", "Accepted", "2026-10-12T11:00:00Z", "2026-10-12T11:30:00Z",
           tz="UTC", attendee=2)
    b.item("u-hidden", "Hidden", "2026-10-12T09:00:00Z", "2026-10-12T10:00:00Z", hidden=1)
    b.item("u-todo", "A reminder", "2026-10-12T09:00:00Z", "2026-10-12T10:00:00Z", entity=1)
    b.item("u-phantom", "Phantom", "2026-10-12T09:00:00Z", "2026-10-12T10:00:00Z", phantom=1)
    b.item("u-inbox", "Invitation copy", "2026-10-12T09:00:00Z", "2026-10-12T10:00:00Z",
           cal=3, tz="UTC")
    b.item("u-notitle", None, "2026-10-12T09:00:00Z", "2026-10-12T10:00:00Z")
    b.item("u-outside", "Next year", "2027-03-01T09:00:00Z", "2027-03-01T10:00:00Z", tz="UTC")
    b.close()
    return path


class CalendarReadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = build(os.path.join(cls.tmp.name, "Calendar.sqlitedb"))
        cls._tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/Chicago"
        time.tzset()
        cls.con = appledb.open_ro(cls.path)
        cls.events = calendar_db.read_events(cls.con, *WINDOW)
        cls.by_uid = {e["uid"]: e for e in cls.events}

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        if cls._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = cls._tz
        time.tzset()
        cls.tmp.cleanup()

    def titles(self):
        return [e["title"] for e in self.events]

    def test_account_per_calendar(self):
        cals = {(c["id"]): c for c in calendar_db.read_calendars(self.con)}
        self.assertEqual(cals["CAL-PERSONAL"]["account"], "person@example.org")
        self.assertEqual(cals["CAL-WORK"]["account"], "work@example.org")
        self.assertEqual(cals["CAL-WORK"]["kind"], "events")
        self.assertEqual(cals["CAL-WORK-INBOX"]["kind"], "inbox")
        self.assertTrue(cals["CAL-WORK"]["writable"])
        self.assertFalse(cals["CAL-HOLIDAYS"]["writable"])
        self.assertNotIn("CAL-DEFAULT", cals, "the placeholder 'Default' is not a calendar")
        self.assertEqual(self.by_uid["u-allday"]["account"], "person@example.org")
        self.assertEqual(self.by_uid["u-twin"]["account"], "work@example.org")

    def test_all_day_floating_event_is_on_its_own_day(self):
        e = self.by_uid["u-allday"]
        self.assertTrue(e["all_day"])
        self.assertTrue(e["floating"])
        self.assertIsNone(e["tz"])
        # not the evening before, whatever zone this machine is in
        self.assertEqual((e["start"], e["end"]), ("2026-10-12", "2026-10-13"))

    def test_multi_day_all_day_end_is_exclusive(self):
        e = self.by_uid["u-multi"]
        self.assertEqual((e["start"], e["end"]), ("2026-10-14", "2026-10-17"))

    def test_floating_timed_event_keeps_its_wall_clock(self):
        e = self.by_uid["u-float"]
        self.assertTrue(e["floating"])
        self.assertFalse(e["all_day"])
        self.assertEqual((e["start"], e["end"]), ("2026-10-12T12:00:00", "2026-10-12T13:00:00"))

    def test_zoned_event_is_an_absolute_instant_with_its_tz_and_location(self):
        e = self.by_uid["u-timed"]
        self.assertFalse(e["floating"])
        self.assertEqual(e["tz"], "America/Chicago")
        self.assertEqual(e["start"], "2026-10-12T15:00:00Z")
        self.assertEqual(e["location"], "Dental Office")
        self.assertIn("X-rays; ask about\nfloss", e["notes"])

    def test_recurring_instances_are_not_shifted_twice(self):
        e = self.by_uid["u-rec-20261013"]
        self.assertTrue(e["occurrence"])
        self.assertEqual((e["start"], e["end"]), ("2026-10-13", "2026-10-14"))
        self.assertIn("u-rec-20261020", self.by_uid)
        self.assertNotIn("u-rec", self.by_uid, "the January master is outside the window")

    def test_master_and_its_cache_twin_collapse(self):
        standups = [e for e in self.events if e["title"] == "Standup"]
        self.assertEqual([e["start"] for e in standups],
                         ["2026-10-14T14:00:00Z", "2026-10-15T14:00:00Z"])
        self.assertEqual(standups[0]["uid"], "u-twin", "the real row wins over its twin")

    def test_rrule_is_reported_for_a_master(self):
        con = appledb.open_ro(self.path)
        try:
            evs = calendar_db.read_events(con, fx.unix("2025-12-31T00:00:00Z"),
                                          fx.unix("2026-01-03T00:00:00Z"))
        finally:
            con.close()
        self.assertEqual([e["rrule"] for e in evs if e["uid"] == "u-rec"], ["FREQ=WEEKLY"])

    def test_what_the_original_ignores_is_ignored(self):
        t = self.titles()
        for gone in ("Cancelled", "Declined", "Hidden", "A reminder", "Phantom",
                     "Invitation copy", "Next year"):
            self.assertNotIn(gone, t)
        self.assertIn("Accepted", t)
        self.assertNotIn(None, t)

    def test_tentative_is_kept_and_marked(self):
        self.assertEqual(self.by_uid["u-tent"]["status"], "tentative")
        self.assertEqual(self.by_uid["u-allday"]["status"], "confirmed")

    def test_calendar_filter(self):
        only_work = calendar_db.read_events(self.con, *WINDOW, calendars=["work"])
        self.assertEqual({e["calendar"] for e in only_work}, {"Work"})
        by_id = calendar_db.read_events(self.con, *WINDOW, calendars=["CAL-PERSONAL"])
        self.assertEqual({e["calendar"] for e in by_id}, {"Personal"})

    def test_sorted_by_start(self):
        keys = [(e["start"], e["title"], e["uid"]) for e in self.events]
        self.assertEqual(keys, sorted(keys))

    def test_a_write_through_the_reader_handle_raises(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.con.execute("DELETE FROM CalendarItem")
        with self.assertRaises(sqlite3.OperationalError):
            self.con.execute("UPDATE Calendar SET title = 'x'")
        check = sqlite3.connect(self.path)
        n = check.execute("SELECT COUNT(*) FROM CalendarItem").fetchone()[0]
        check.close()
        self.assertGreater(n, 10)


class IcsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = build(os.path.join(cls.tmp.name, "Calendar.sqlitedb"))
        cls._tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/Chicago"
        time.tzset()
        con = appledb.open_ro(cls.path)
        cls.events = calendar_db.read_events(con, *WINDOW)
        con.close()
        cls.text = calendar_db.to_ics(cls.events, stamp="20261001T000000Z")

    @classmethod
    def tearDownClass(cls):
        if cls._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = cls._tz
        time.tzset()
        cls.tmp.cleanup()

    def test_shape_and_encodings(self):
        t = self.text
        self.assertTrue(t.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"))
        self.assertTrue(t.endswith("END:VCALENDAR\r\n"))
        self.assertIn("UID:u-allday\r\n", t)
        self.assertIn("DTSTART;VALUE=DATE:20261012\r\nDTEND;VALUE=DATE:20261013\r\n", t)
        self.assertIn("DTSTART:20261012T120000\r\n", t, "floating: no Z, no TZID")
        self.assertIn("DTSTART:20261012T150000Z\r\n", t)
        self.assertNotIn("TZID", t)
        for line in t.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)

    def test_zero_length_timed_event_gets_a_duration(self):
        self.assertIn("DTSTART:20261017T090000Z\r\nDTEND:20261017T093000Z\r\n", self.text)

    def test_text_is_deterministic_for_a_fixed_stamp(self):
        self.assertEqual(self.text, calendar_db.to_ics(self.events, stamp="20261001T000000Z"))

    @unittest.skipUnless(HAVE_SCHEDULE, "sibling module-schedule is not checked out here")
    def test_round_trip_through_schedule_parser(self):
        sys.path.insert(0, SCHED_BIN)
        try:
            from rasa_schedule import ics as sched_ics
        finally:
            sys.path.remove(SCHED_BIN)
        incoming = sched_ics.read_calendar(self.text, "America/Chicago")
        by_uid = {i.uid: i for i in incoming}
        self.assertEqual(len(incoming), len(self.events))
        self.assertEqual([i.skip for i in incoming if i.skip], [])
        hol = by_uid["u-allday"]
        self.assertEqual((hol.fm["start"], hol.fm["end"]), ("2026-10-12", "2026-10-13"))
        self.assertNotIn("tz", hol.fm)
        multi = by_uid["u-multi"]
        self.assertEqual((multi.fm["start"], multi.fm["end"]), ("2026-10-14", "2026-10-17"))
        # floating: placed in the importer's home zone, same wall clock (CDT is -05:00)
        lunch = by_uid["u-float"]
        self.assertEqual(lunch.fm["tz"], "America/Chicago")
        self.assertTrue(lunch.fm["start"].startswith("2026-10-12T12:00:00"), lunch.fm["start"])
        dentist = by_uid["u-timed"]
        self.assertTrue(dentist.fm["start"].startswith("2026-10-12T15:00:00"))
        self.assertEqual(dentist.fm["location"], "Dental Office")
        self.assertEqual(dentist.description, "Bring forms, X-rays; ask about\nfloss")
        self.assertEqual(by_uid["u-tent"].fm["status"], "tentative")
        # hostile characters survive escaping (the importer may normalise whitespace in a title)
        hostile = by_uid["u-hostile"]
        self.assertIn('Quote " back\\slash; semi, comma', hostile.title)
        self.assertIn("$(x) `y` 'z'", hostile.title)
        # re-sync: the same UIDs come out of a second export
        again = sched_ics.read_calendar(calendar_db.to_ics(self.events), "America/Chicago")
        self.assertEqual(sorted(i.uid for i in again), sorted(by_uid))
        self.assertIn("u-rec-20261013", by_uid)


class FakeRunner(object):
    def __init__(self, returncode=0, stdout="", stderr="", raises=None):
        self.calls, self.rc, self.out, self.err, self.raises = [], returncode, stdout, stderr, raises

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(cmd, self.rc, self.out, self.err)


PAYLOAD = {"calendar": "Work", "title": "Planning", "start": "2026-10-12T09:30:00",
           "end": "2026-10-12T10:00:00", "all_day": False, "location": "Room 4",
           "notes": "agenda"}


class WriteTest(unittest.TestCase):
    def test_empty_allowlist_refuses_everything(self):
        for allow in (None, [], ()):
            with self.assertRaises(ValueError):
                calendar_write.check_allowed("Work", allow)
        runner = FakeRunner()
        with self.assertRaises(ValueError):
            calendar_write.perform(PAYLOAD, runner=runner)
        with self.assertRaises(ValueError):
            calendar_write.perform(PAYLOAD, runner=runner, allowlist=[])
        self.assertEqual(runner.calls, [], "nothing reached osascript")

    def test_only_listed_calendars_are_writable(self):
        calendar_write.check_allowed("Work", ["Work", "Personal"])
        for bad in ("work", "Work ", "Holidays", "", None):
            with self.assertRaises(ValueError):
                calendar_write.check_allowed(bad, ["Work", "Personal"])
        runner = FakeRunner()
        with self.assertRaises(ValueError):
            calendar_write.perform(dict(PAYLOAD, calendar="Holidays"), runner=runner,
                                   allowlist=["Work"])
        self.assertEqual(runner.calls, [])

    def test_dates_travel_as_numbers_in_argv(self):
        runner = FakeRunner(stdout="UID-1\n")
        out = calendar_write.perform(PAYLOAD, runner=runner, allowlist=["Work"])
        self.assertEqual(out.status, applescript.Outcome.SENT)
        self.assertEqual(out.detail, "UID-1")
        cmd, kw = runner.calls[0]
        self.assertEqual(cmd[:2], [applescript.OSASCRIPT, "-"])
        self.assertEqual(cmd[2:], ["Work", "Planning", "2026", "10", "12", "9", "30",
                                   "2026", "10", "12", "10", "0", "false", "Room 4", "agenda"])
        self.assertIn("on run argv", kw["input"])
        self.assertNotIn("2026", kw["input"])
        self.assertEqual(kw["timeout"], 120.0)

    def test_all_day_and_offsets(self):
        runner = FakeRunner()
        calendar_write.perform(dict(PAYLOAD, start="2026-12-31", end="2026-12-31",
                                    all_day=True), runner=runner, allowlist=["Work"])
        argv = runner.calls[0][0][2:]
        self.assertEqual(argv[2:7], ["2026", "12", "31", "0", "0"])
        self.assertEqual(argv[12], "true")

    def test_hostile_strings_stay_in_argv_not_in_the_script(self):
        runner = FakeRunner()
        payload = dict(PAYLOAD, calendar=HOSTILE, title=HOSTILE, location=HOSTILE, notes=HOSTILE)
        calendar_write.perform(payload, runner=runner, allowlist=[HOSTILE])
        cmd, kw = runner.calls[0]
        for needle in ("Quote", "back\\slash", "$(x)", "`y`"):
            self.assertNotIn(needle, kw["input"])
        self.assertEqual(cmd[2], HOSTILE)
        self.assertEqual(cmd[3], HOSTILE)
        self.assertEqual(cmd[-2], HOSTILE)
        self.assertEqual(cmd[-1], HOSTILE)

    def test_the_script_never_parses_a_date_string(self):
        s = calendar_write.SCRIPT
        self.assertNotIn("date \"", s)
        self.assertNotIn("date string", s)
        self.assertIn("set day of r to 1", s)

    def test_timeout_is_unknown_and_never_retried(self):
        runner = FakeRunner(raises=subprocess.TimeoutExpired("osascript", 120))
        out = calendar_write.perform(PAYLOAD, runner=runner, allowlist=["Work"])
        self.assertEqual(out.status, applescript.Outcome.UNKNOWN)
        self.assertEqual(len(runner.calls), 1)

    def test_refused_before_acting_is_not_sent(self):
        runner = FakeRunner(returncode=1,
                            stderr="execution error: Can't get calendar \"Work\". (-1728)")
        out = calendar_write.perform(PAYLOAD, runner=runner, allowlist=["Work"])
        self.assertEqual(out.status, applescript.Outcome.NOT_SENT)

    def test_bad_payloads_raise_before_running(self):
        runner = FakeRunner()
        for bad in (dict(PAYLOAD, title=""), dict(PAYLOAD, start="tomorrow"),
                    dict(PAYLOAD, end="2026-10-12T08:00:00")):
            with self.assertRaises(ValueError):
                calendar_write.perform(bad, runner=runner, allowlist=["Work"])
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
