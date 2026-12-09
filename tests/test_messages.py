# -*- coding: utf-8 -*-
"""Messages source: attributedBody decoding, chat.db reads, the watcher, the send path."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "content", "bin"))
sys.path.insert(0, os.path.join(HERE, "fixtures"))

import chatdb  # noqa: E402
from rasa_apple_bridge import (appledb, applescript, attributedbody,  # noqa: E402
                               messages_db, send_messages, watcher)


class MemState(object):
    def __init__(self, **kw):
        self.d = dict(kw)

    def get(self, key, default=None):
        return self.d.get(key, default)

    def set(self, key, value):
        self.d[key] = value


class TmpMixin(object):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "chat.db")

    def standard(self):
        fx, ids = chatdb.standard(self.path)
        fx.close()
        self.ids = ids
        return appledb.open_ro(self.path)


class AttributedBodyTests(unittest.TestCase):
    def test_decodes_short_length(self):
        self.assertEqual(attributedbody.decode(chatdb.blob("hello")), "hello")

    def test_decodes_0x81_u16_length(self):
        text = "x" * 300
        b = chatdb.blob(text)
        self.assertIn(b"+\x81" + (300).to_bytes(2, "little"), b)
        self.assertEqual(attributedbody.decode(b), text)

    def test_decodes_0x82_u32_length(self):
        text = "y" * 70000
        b = chatdb.blob(text)
        self.assertIn(b"+\x82", b)
        self.assertEqual(attributedbody.decode(b), text)

    def test_utf8(self):
        self.assertEqual(attributedbody.decode(chatdb.blob("caf\u00e9 \U0001F44D")), "caf\u00e9 \U0001F44D")

    def test_none_empty_and_unmarked(self):
        self.assertIsNone(attributedbody.decode(None))
        self.assertIsNone(attributedbody.decode(b""))
        self.assertIsNone(attributedbody.decode(b"no marker here +\x05hello"))

    def test_plus_too_far_from_marker(self):
        self.assertIsNone(attributedbody.decode(b"NSString" + b"\x00" * 20 + b"+\x02hi"))

    def test_truncated_data(self):
        full = chatdb.blob("hello world")
        cut = full[:full.index(b"hello") + 3]
        self.assertIsNone(attributedbody.decode(cut))
        self.assertIsNone(attributedbody.decode(b"NSString\x01+\x81\x05"))

    def test_zero_length(self):
        self.assertIsNone(attributedbody.decode(b"NSString\x01+\x00abc"))

    def test_control_characters_reject(self):
        junk = bytes([1, 2, 3, 4, 5, 6, 7, 8]).decode("latin1") + "ab"
        self.assertIsNone(attributedbody.decode(chatdb.blob(junk)))
        # tabs and newlines are ordinary text
        self.assertEqual(attributedbody.decode(chatdb.blob("a\tb\nc")), "a\tb\nc")

    def test_resolve_prefers_text_column(self):
        self.assertEqual(attributedbody.resolve_text("col", chatdb.blob("blob")), "col")

    def test_resolve_falls_back(self):
        self.assertEqual(attributedbody.resolve_text(None, chatdb.blob("blob")), "blob")
        self.assertEqual(attributedbody.resolve_text("", chatdb.blob("blob")), "blob")
        self.assertIsNone(attributedbody.resolve_text(None, None))


class ReadOnlyTests(TmpMixin, unittest.TestCase):
    def test_write_through_handle_raises(self):
        con = self.standard()
        with self.assertRaises(sqlite3.OperationalError):
            con.execute("DELETE FROM message")
        with self.assertRaises(sqlite3.OperationalError):
            con.execute("INSERT INTO handle(id, service) VALUES ('x', 'SMS')")


class ReadSinceTests(TmpMixin, unittest.TestCase):
    def setUp(self):
        TmpMixin.setUp(self)
        self.con = self.standard()
        self.addCleanup(self.con.close)

    def read(self, after=0, limit=100):
        rows, last = messages_db.read_since(self.con, after, limit)
        return {r["rowid"]: r for r in rows}, rows, last

    def test_max_rowid(self):
        self.assertEqual(messages_db.max_rowid(self.con), self.ids["empty"])

    def test_max_rowid_empty_db(self):
        p = os.path.join(self._tmp.name, "empty.db")
        chatdb.Fixture(p).close()
        con = appledb.open_ro(p)
        self.addCleanup(con.close)
        self.assertEqual(messages_db.max_rowid(con), 0)
        self.assertEqual(messages_db.read_since(con, 0, 10), ([], 0))

    def test_filters_and_ordering(self):
        by, rows, last = self.read()
        ids = self.ids
        self.assertEqual([r["rowid"] for r in rows],
                         sorted([ids["plain"], ids["blob"], ids["rcs"], ids["mms"],
                                 ids["group_in"], ids["group_out"]]))
        for gone in ("tapback", "system", "empty"):
            self.assertNotIn(ids[gone], by)
        self.assertEqual(last, ids["empty"])  # scanned past the filtered tail

    def test_scanned_advances_past_filtered_rows(self):
        rows, last = messages_db.read_since(self.con, self.ids["group_out"], 100)
        self.assertEqual(rows, [])
        self.assertEqual(last, self.ids["empty"])

    def test_nothing_new_keeps_watermark(self):
        top = messages_db.max_rowid(self.con)
        self.assertEqual(messages_db.read_since(self.con, top, 10), ([], top))

    def test_limit_counts_scanned_rows(self):
        rows, last = messages_db.read_since(self.con, 0, 3)
        self.assertEqual(last, 3)
        self.assertEqual([r["rowid"] for r in rows], [self.ids["plain"], self.ids["blob"]])

    def test_plain_one_to_one(self):
        r = self.read()[0][self.ids["plain"]]
        self.assertEqual((r["text"], r["handle"], r["is_group"], r["is_from_me"]),
                         ("hello there", chatdb.A, False, False))
        self.assertEqual(r["chat_guid"], "iMessage;-;" + chatdb.A)
        self.assertEqual(r["participants"], [chatdb.A])
        self.assertEqual((r["service"], r["kind"], r["has_attachments"]), ("iMessage", "imessage", False))
        self.assertIsNone(r["chat_name"])
        self.assertEqual(r["at_ms"], 1_700_000_001_000)
        self.assertEqual(r["guid"][:2], "G-")

    def test_attributed_body_only_text_and_outgoing_handle(self):
        r = self.read()[0][self.ids["blob"]]
        self.assertEqual(r["text"], "typed on the mac")
        self.assertTrue(r["is_from_me"])
        # the row has no handle_id; the 1:1's other party comes from the chat
        self.assertEqual(r["handle"], chatdb.A)

    def test_rcs_one_to_one(self):
        r = self.read()[0][self.ids["rcs"]]
        self.assertEqual((r["service"], r["kind"], r["handle"]), ("RCS", "rcs", chatdb.B))

    def test_sms_with_attachment_is_mms(self):
        r = self.read()[0][self.ids["mms"]]
        self.assertEqual((r["service"], r["kind"], r["has_attachments"]), ("SMS", "mms", True))
        self.assertIsNone(r["text"])  # only the attachment placeholder was in `text`

    def test_group(self):
        by = self.read()[0]
        inc, out = by[self.ids["group_in"]], by[self.ids["group_out"]]
        self.assertTrue(inc["is_group"])
        self.assertEqual(inc["chat_name"], "Book club")
        self.assertEqual(inc["handle"], chatdb.D)
        self.assertEqual(inc["participants"], sorted([chatdb.A, chatdb.D]))
        self.assertIsNone(out["handle"])
        self.assertTrue(out["is_from_me"])

    def test_chat_is_group_order(self):
        g = messages_db.chat_is_group
        self.assertTrue(g(43, "iMessage;-;+1", 0))      # style beats the guid
        self.assertFalse(g(45, "iMessage;+;chat1", 5))  # and the member count
        self.assertTrue(g(None, "SMS;+;chat1", 1))
        self.assertFalse(g(None, "SMS;-;+1", 3))
        self.assertTrue(g(0, "odd", 2))
        self.assertFalse(g(0, "odd", 1))

    def test_service_of(self):
        self.assertEqual([messages_db.service_of(s) for s in
                          ("iMessage", "iMessageLite", "RCS", "SMS", "weird", None)],
                         ["iMessage", "iMessage", "RCS", "SMS", "SMS", "SMS"])


class ChatTargetTests(TmpMixin, unittest.TestCase):
    def setUp(self):
        TmpMixin.setUp(self)
        fx = chatdb.Fixture(self.path)
        a, b, c, d = (fx.handle(x) for x in (chatdb.A, chatdb.B, chatdb.C, chatdb.D))
        fx.chat("iMessage;+;chat1", 43, "chat1", [a, b], "Family")
        fx.chat("iMessage;+;chat2", 43, "chat2", [a])            # dwindled group
        fx.chat("any;+;chat3", 43, "chat3", [])                  # nobody left
        fx.chat("iMessage;-;" + chatdb.A, 45, chatdb.A, [a])
        fx.chat("any;+;chat5", None, "chat5", [c])               # no style, group guid
        fx.chat("any;-;" + chatdb.B, None, chatdb.B, [b])        # no style, 1:1 guid
        fx.chat("odd-1", 0, "x1", [a, c])                        # unrecognisable: count
        fx.chat("odd-2", 0, "x2", [d])
        fx.chat("iMessage;-;" + chatdb.D, 45, chatdb.D, [c, d])  # stray second handle
        fx.close()
        self.con = appledb.open_ro(self.path)
        self.addCleanup(self.con.close)

    def t(self, guid):
        return messages_db.chat_target(self.con, guid)

    def test_groups_stay_groups_whatever_the_member_count(self):
        for guid in ("iMessage;+;chat1", "iMessage;+;chat2", "any;+;chat3"):
            t = self.t(guid)
            self.assertTrue(t["is_group"], guid)
            self.assertIsNone(t["handle"], guid)

    def test_one_to_one_handle(self):
        t = self.t("iMessage;-;" + chatdb.A)
        self.assertEqual((t["is_group"], t["handle"], t["service"]), (False, chatdb.A, "iMessage"))

    def test_style_missing_guid_decides(self):
        self.assertTrue(self.t("any;+;chat5")["is_group"])
        t = self.t("any;-;" + chatdb.B)
        self.assertEqual((t["is_group"], t["handle"]), (False, chatdb.B))

    def test_nothing_recognisable_uses_count(self):
        self.assertTrue(self.t("odd-1")["is_group"])
        t = self.t("odd-2")
        self.assertEqual((t["is_group"], t["handle"]), (False, chatdb.D))

    def test_stray_second_handle_resolves_to_chat_identifier(self):
        self.assertEqual(self.t("iMessage;-;" + chatdb.D)["handle"], chatdb.D)

    def test_unknown_chat(self):
        self.assertIsNone(self.t("nope"))


class ServiceForHandleTests(TmpMixin, unittest.TestCase):
    def setUp(self):
        TmpMixin.setUp(self)
        self.con = self.standard()
        self.addCleanup(self.con.close)

    def test_services(self):
        self.assertEqual(messages_db.service_for_handle(self.con, chatdb.A), "iMessage")
        self.assertEqual(messages_db.service_for_handle(self.con, chatdb.B), "RCS")
        self.assertEqual(messages_db.service_for_handle(self.con, chatdb.C), "SMS")
        self.assertIsNone(messages_db.service_for_handle(self.con, "+15550100199"))
        self.assertIsNone(messages_db.service_for_handle(self.con, ""))

    def test_newest_message_decides(self):
        p = os.path.join(self._tmp.name, "two.db")
        fx = chatdb.Fixture(p)
        h = fx.handle(chatdb.B, "iMessage")
        fx.message(None, text="old", handle=h, service="iMessage", at_ms=1_600_000_000_000)
        fx.message(None, text="new", handle=h, service="SMS", at_ms=1_700_000_000_000)
        fx.close()
        con = appledb.open_ro(p)
        self.addCleanup(con.close)
        self.assertEqual(messages_db.service_for_handle(con, chatdb.B), "SMS")


class WatcherTests(TmpMixin, unittest.TestCase):
    def setUp(self):
        TmpMixin.setUp(self)
        self.fx = chatdb.Fixture(self.path)
        self.h = self.fx.handle(chatdb.A)
        self.c = self.fx.chat("iMessage;-;" + chatdb.A, 45, chatdb.A, [self.h])
        self.logs = []
        self.batches = []
        self.state = MemState()

    def add(self, n=1, **kw):
        return [self.fx.message(self.c, text="m%d" % i, handle=self.h, **kw) for i in range(n)]

    def make(self, **kw):
        args = dict(open_fn=lambda: appledb.open_ro(self.path), state=self.state,
                    on_batch=self.batches.append, sleep=lambda s: None, log=self.logs.append)
        args.update(kw)
        return watcher.Watcher(**args)

    def test_first_run_sets_baseline_and_delivers_nothing(self):
        self.add(3)
        w = self.make()
        st = w.tick()
        self.assertEqual(self.state.get("messages.last_rowid"), 3)
        self.assertEqual(self.batches, [])
        self.assertTrue(st["ok"])
        self.add(2)
        st = w.tick()
        self.assertEqual([r["text"] for r in self.batches[0]], ["m0", "m1"])
        self.assertEqual(st["delivered"], 2)
        self.assertEqual(self.state.get("messages.last_rowid"), 5)
        w.tick()
        self.assertEqual(len(self.batches), 1)

    def test_backfill_helper_imports_history(self):
        self.add(3)
        watcher.backfill(self.state, 0)
        self.assertEqual(self.state.get("messages.last_rowid"), 0)
        self.make().tick()
        self.assertEqual(len(self.batches[0]), 3)

    def test_watermark_not_advanced_when_on_batch_raises(self):
        self.state.set("messages.last_rowid", 0)
        self.add(2)
        calls = []

        def flaky(rows):
            calls.append(len(rows))
            if len(calls) == 1:
                raise RuntimeError("record write failed")

        w = self.make(on_batch=flaky)
        st = w.tick()
        self.assertFalse(st["ok"])
        self.assertEqual(st["delivered"], 0)
        self.assertEqual(self.state.get("messages.last_rowid"), 0)
        st = w.tick()
        self.assertEqual(calls, [2, 2])  # the same rows, retried
        self.assertTrue(st["ok"])
        self.assertEqual(self.state.get("messages.last_rowid"), 2)

    def test_filtered_rows_still_advance_the_watermark(self):
        self.state.set("messages.last_rowid", 0)
        self.fx.message(self.c, text="tap", handle=self.h, assoc_type=2001)
        self.fx.message(self.c, text="sys", handle=self.h, system=1)
        self.fx.con.commit()
        w = self.make()
        w.tick()
        self.assertEqual(self.batches, [])
        self.assertEqual(self.state.get("messages.last_rowid"), 2)

    def test_backlog_cap_delivers_newest_and_counts_skipped(self):
        self.state.set("messages.last_rowid", 0)
        self.add(7)
        w = self.make(backlog_limit=3)
        st = w.tick()
        self.assertEqual([r["text"] for r in self.batches[0]], ["m4", "m5", "m6"])
        self.assertEqual(st["backlog_skipped"], 4)
        self.assertEqual(self.state.get("messages.last_rowid"), 7)
        self.assertTrue(any("exceeds" in m for m in self.logs))

    def test_backlog_counts_deliverable_rows_not_rowid_gap(self):
        self.state.set("messages.last_rowid", 0)
        for _ in range(5):
            self.fx.message(self.c, text="tap", handle=self.h, assoc_type=2000)
        self.add(2)
        st = self.make(backlog_limit=3).tick()
        self.assertEqual(st["backlog_skipped"], 0)
        self.assertEqual(len(self.batches[0]), 2)

    def test_paging_reads_past_one_page(self):
        self.state.set("messages.last_rowid", 0)
        self.add(watcher._PAGE + 20)
        st = self.make(backlog_limit=10).tick()
        self.assertEqual(st["backlog_skipped"], watcher._PAGE + 10)
        self.assertEqual(len(self.batches[0]), 10)
        self.assertEqual(self.state.get("messages.last_rowid"), watcher._PAGE + 20)

    def test_watermark_ahead_of_db_is_reset(self):
        self.add(2)
        self.state.set("messages.last_rowid", 900)
        w = self.make()
        st = w.tick()
        self.assertEqual(st["watermark_resets"], 1)
        self.assertEqual(self.state.get("messages.last_rowid"), 2)
        self.assertEqual(self.batches, [])
        self.add(1)
        w.tick()
        self.assertEqual(len(self.batches), 1)

    def test_next_delay(self):
        w = self.make()
        self.assertEqual([w.next_delay(n) for n in (0, 1, 2, 3, 4)], [1.5, 3.0, 6.0, 12.0, 24.0])
        self.assertEqual(w.next_delay(6), 60)
        self.assertEqual(w.next_delay(500), 60)

    def test_outage_backs_off_logs_first_and_every_tenth_then_recovers(self):
        self.add(1)
        state = {"down": True}

        def open_fn():
            if state["down"]:
                raise appledb.AccessDenied("no Full Disk Access")
            return appledb.open_ro(self.path)

        w = self.make(open_fn=open_fn)
        for _ in range(25):
            st = w.tick()
        self.assertFalse(st["ok"])
        self.assertEqual(st["consecutive_failures"], 25)
        self.assertIn("AccessDenied", st["last_error"])
        failed = [m for m in self.logs if "tick failed" in m]
        self.assertEqual(len(failed), 3)  # failures 1, 10, 20
        self.assertIn("(1 in a row", failed[0])
        self.assertIn("(10 in a row", failed[1])
        state["down"] = False
        st = w.tick()
        self.assertTrue(st["ok"])
        self.assertEqual(st["consecutive_failures"], 0)
        self.assertIsNone(st["last_error"])
        self.assertTrue(any("readable again after 25" in m for m in self.logs))
        # the outage began before any baseline: the first good tick sets it
        self.assertEqual(self.state.get("messages.last_rowid"), 1)
        self.assertEqual(self.batches, [])

    def test_missing_db_is_a_failure_not_a_crash(self):
        w = self.make(open_fn=lambda: appledb.open_ro(os.path.join(self._tmp.name, "nope.db")))
        self.assertFalse(w.tick()["ok"])

    def test_run_once_and_backoff_sleeps(self):
        slept = []
        w = self.make(open_fn=lambda: (_ for _ in ()).throw(appledb.Missing("x")),
                      sleep=slept.append)
        w.run(once=True)
        self.assertEqual(slept, [])
        self.assertEqual(w.consecutive_failures, 1)

        n = {"i": 0}

        def sleeper(s):
            slept.append(s)
            n["i"] += 1
            if n["i"] >= 3:
                raise KeyboardInterrupt

        w2 = self.make(open_fn=lambda: (_ for _ in ()).throw(appledb.Missing("x")), sleep=sleeper)
        with self.assertRaises(KeyboardInterrupt):
            w2.run()
        self.assertEqual(slept, [3.0, 6.0, 12.0])

    def test_run_stops_on_event(self):
        ev = threading.Event()
        ev.set()
        w = self.make()
        w.run(stop_event=ev)
        self.assertEqual(self.state.get("messages.last_rowid"), None)  # never ticked


class FakeRunner(object):
    """Stands in for subprocess.run: records every call, replays scripted results."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        r = self.results.pop(0) if self.results else subprocess.CompletedProcess(cmd, 0, "", "")
        if isinstance(r, BaseException):
            raise r
        return r


def ok():
    return subprocess.CompletedProcess([], 0, "", "")


def fail(stderr, code=1):
    return subprocess.CompletedProcess([], code, "", stderr)


NO_RCS = "execution error: Messages got an error: Can\u2019t get service 1 whose service type = RCS. (-1728)"
HOSTILE = {
    "quotes": 'she said "hi" and ""',
    "injection": 'x" & (do shell script "id") & "',
    "backslashes": 'C:\\path\\ and \\" and a trailing \\',
    "escape lookalikes": "literally \\n and \\r and \\t",
    "crlf": "line1\r\nline2",
    "lone CR": "line1\rline2",
    "lf": "line1\nline2\n",
    "U+2028/9": "a\u2028b\u2029c",
    "emoji": "ok \U0001F44D\U0001F3FD",
}


class ScriptTextTests(unittest.TestCase):
    def test_scripts_take_everything_from_argv(self):
        for s in (send_messages.scripts.BUDDY_SCRIPT, send_messages.scripts.CHAT_SCRIPT):
            self.assertIn("on run argv", s)
            self.assertNotIn("%s", s)
            self.assertNotIn("{", s)
            # the only string literal is the application name and the service words
            import re
            self.assertEqual(sorted(set(re.findall(r'"([^"]*)"', s))),
                             sorted({"Messages"} | ({"RCS", "SMS"} if "serviceName" in s else set())))

    def test_service_is_chosen_from_argv_over_the_three_enumerators(self):
        s = send_messages.scripts.BUDDY_SCRIPT
        self.assertIn("item 1 of argv", s)
        self.assertIn('if serviceName is "RCS"', s)
        self.assertIn('else if serviceName is "SMS"', s)
        for e in ("RCS", "SMS", "iMessage"):
            self.assertIn("1st service whose service type = %s\n" % e, s)

    def test_chat_script_addresses_chat_id_from_argv(self):
        s = send_messages.scripts.CHAT_SCRIPT
        self.assertIn("chat id theGuid", s)
        self.assertNotIn("buddy", s)

    def test_script_is_sent_unchanged_regardless_of_body(self):
        r = FakeRunner(ok(), ok())
        send_messages.perform({"handle": chatdb.A, "service": "iMessage", "body": "one"},
                              con_factory=_none, runner=r)
        send_messages.perform({"handle": chatdb.A, "service": "iMessage", "body": 'two"\\'},
                              con_factory=_none, runner=r)
        self.assertEqual(r.calls[0][1]["input"], r.calls[1][1]["input"])
        self.assertEqual(r.calls[0][1]["input"], send_messages.scripts.BUDDY_SCRIPT)


def _none():
    raise appledb.AccessDenied("chat.db unreadable")


class SendTests(TmpMixin, unittest.TestCase):
    def setUp(self):
        TmpMixin.setUp(self)
        self.fx_con = self.standard()
        self.addCleanup(self.fx_con.close)
        # a fresh read-only handle per call, as production does
        self.cf = lambda: appledb.open_ro(self.path)

    def argv(self, runner, i=0):
        return runner.calls[i][0][2:]

    def test_one_to_one_uses_buddy_with_detected_service(self):
        for handle, svc in ((chatdb.A, "iMessage"), (chatdb.B, "RCS"), (chatdb.C, "SMS")):
            r = FakeRunner(ok())
            out = send_messages.perform({"handle": handle, "body": "hi"}, self.cf, r)
            self.assertEqual(out.status, "sent")
            self.assertEqual(r.calls[0][0][:2], [applescript.OSASCRIPT, "-"])
            self.assertEqual(self.argv(r), [svc, handle, "hi"])
            self.assertEqual(r.calls[0][1]["input"], send_messages.BUDDY_SCRIPT)

    def test_one_to_one_via_chat_guid(self):
        r = FakeRunner(ok())
        send_messages.perform({"chat_guid": "RCS;-;" + chatdb.B, "body": "hi"}, self.cf, r)
        self.assertEqual(self.argv(r), ["RCS", chatdb.B, "hi"])

    def test_unknown_history_defaults_to_imessage(self):
        r = FakeRunner(ok())
        send_messages.perform({"handle": "+15550100199", "body": "hi"}, self.cf, r)
        self.assertEqual(self.argv(r)[0], "iMessage")

    def test_group_uses_chat_script_never_a_member(self):
        r = FakeRunner(ok())
        send_messages.perform({"chat_guid": "iMessage;+;chat100000001", "handle": chatdb.A,
                               "body": "hi all"}, self.cf, r)
        self.assertEqual(self.argv(r), ["iMessage;+;chat100000001", "hi all"])
        self.assertEqual(r.calls[0][1]["input"], send_messages.CHAT_SCRIPT)

    def test_group_down_to_one_member_still_group(self):
        p = os.path.join(self._tmp.name, "g.db")
        fx = chatdb.Fixture(p)
        h = fx.handle(chatdb.A)
        fx.chat("iMessage;+;chat9", 43, "chat9", [h])
        fx.close()
        r = FakeRunner(ok())
        send_messages.perform({"chat_guid": "iMessage;+;chat9", "body": "x"},
                              lambda: appledb.open_ro(p), r)
        self.assertEqual(self.argv(r), ["iMessage;+;chat9", "x"])

    def test_unreadable_chat_db_still_sends_as_imessage(self):
        r = FakeRunner(ok())
        out = send_messages.perform({"handle": chatdb.B, "body": "hi"}, _none, r)
        self.assertEqual(out.status, "sent")
        self.assertEqual(self.argv(r), ["iMessage", chatdb.B, "hi"])

    def test_unreadable_chat_db_group_guid_still_a_group(self):
        r = FakeRunner(ok())
        send_messages.perform({"chat_guid": "any;+;chat7", "body": "hi"}, _none, r)
        self.assertEqual(self.argv(r), ["any;+;chat7", "hi"])

    def test_override_wins_over_detection(self):
        r = FakeRunner(ok())
        send_messages.perform({"handle": chatdb.B, "service": "SMS", "body": "hi"}, self.cf, r)
        self.assertEqual(self.argv(r)[0], "SMS")

    def test_bad_inputs_send_nothing(self):
        r = FakeRunner()
        for payload in ({"handle": chatdb.A, "body": ""}, {"handle": chatdb.A},
                        {"body": "x"}, {"handle": chatdb.A, "body": "x", "service": 'RCS" & "'}):
            out = send_messages.perform(payload, self.cf, r)
            self.assertEqual(out.status, "not-sent", payload)
        self.assertEqual(r.calls, [])

    def test_hostile_bodies_arrive_unchanged_in_argv(self):
        for name, body in HOSTILE.items():
            for payload in ({"handle": chatdb.A, "body": body},
                            {"chat_guid": "iMessage;+;chat100000001", "body": body}):
                r = FakeRunner(ok())
                send_messages.perform(payload, self.cf, r)
                self.assertEqual(self.argv(r)[-1], body, name)
                self.assertNotIn(body, r.calls[0][1]["input"], name)

    def test_hostile_handle_and_guid_are_argv_too(self):
        r = FakeRunner(ok(), ok())
        evil = 'a" & (do shell script "id") & "'
        send_messages.perform({"handle": evil, "body": "x", "service": "SMS"}, self.cf, r)
        send_messages.perform({"chat_guid": evil.replace("a", "any;+;a"), "body": "x"}, self.cf, r)
        self.assertEqual(self.argv(r, 0)[1], evil)
        self.assertIn("do shell script", self.argv(r, 1)[0])
        for _, kw in r.calls:
            self.assertNotIn("do shell script", kw["input"])

    def test_rcs_falls_back_to_sms_when_the_service_lookup_fails(self):
        r = FakeRunner(fail(NO_RCS), ok())
        out = send_messages.perform({"handle": chatdb.B, "body": "hi"}, self.cf, r)
        self.assertEqual(out.status, "sent")
        self.assertEqual([self.argv(r, 0)[0], self.argv(r, 1)[0]], ["RCS", "SMS"])
        self.assertEqual(self.argv(r, 1)[1:], [chatdb.B, "hi"])

    def test_no_fallback_when_service_was_overridden(self):
        r = FakeRunner(fail(NO_RCS), ok())
        out = send_messages.perform({"handle": chatdb.B, "service": "RCS", "body": "hi"}, self.cf, r)
        self.assertEqual(out.status, "not-sent")
        self.assertEqual(len(r.calls), 1)

    def test_no_fallback_after_a_timeout(self):
        r = FakeRunner(subprocess.TimeoutExpired("osascript", 30), ok())
        out = send_messages.perform({"handle": chatdb.B, "body": "hi"}, self.cf, r)
        self.assertEqual(out.status, "unknown")
        self.assertEqual(len(r.calls), 1)

    def test_no_fallback_after_unknown_failure(self):
        r = FakeRunner(fail("execution error: something else (-1700)"), ok())
        out = send_messages.perform({"handle": chatdb.B, "body": "hi"}, self.cf, r)
        self.assertEqual(out.status, "unknown")
        self.assertEqual(len(r.calls), 1)

    def test_no_fallback_when_not_sent_for_another_reason(self):
        r = FakeRunner(fail("Not authorized to send Apple events to Messages. (-1743)"), ok())
        out = send_messages.perform({"handle": chatdb.B, "body": "hi"}, self.cf, r)
        self.assertEqual(out.status, "not-sent")
        self.assertEqual(len(r.calls), 1)

    def test_non_rcs_lookup_failure_is_not_retried(self):
        r = FakeRunner(fail(NO_RCS.replace("RCS", "SMS")), ok())
        out = send_messages.perform({"handle": chatdb.C, "body": "hi"}, self.cf, r)
        self.assertEqual(out.status, "not-sent")
        self.assertEqual(len(r.calls), 1)

    def test_sms_fallback_failure_is_reported_not_looped(self):
        r = FakeRunner(fail(NO_RCS), fail(NO_RCS.replace("RCS", "SMS")), ok())
        out = send_messages.perform({"handle": chatdb.B, "body": "hi"}, self.cf, r)
        self.assertEqual(out.status, "not-sent")
        self.assertEqual(len(r.calls), 2)


if __name__ == "__main__":
    unittest.main()
