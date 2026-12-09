# -*- coding: utf-8 -*-
"""The shared core: the action ledger (AB-02..AB-05), the osascript boundary
(AB-06), fail-closed config (AB-08) and the read-only opener (AB-01)."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "content", "bin"))

from rasa_apple_bridge import actions as A  # noqa: E402
from rasa_apple_bridge import appledb, applescript, config as C  # noqa: E402


class FakeTTY(object):
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        return self.tty


def outcome(status, detail=""):
    return applescript.Outcome(status, detail)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ab-core-")
        self.led = A.Ledger(self.root)
        self.payload = {"msg_id": "MSG-0001", "handle": "+1 555 010 0101", "body": "hi \"there\""}

    def tearDown(self):
        shutil.rmtree(self.root)

    def _approved(self):
        act, dig = self.led.request("message.send", self.payload, "assistant")
        self.led.approve(act, "owner", A.code_of(dig))
        return act

    def test_lifecycle_sent_once(self):
        act = self._approved()
        calls = []
        st, _ = self.led.execute(act, "owner", lambda p: calls.append(p) or outcome("sent"))
        self.assertEqual(st, "sent")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["body"], 'hi "there"')
        events = [r["event"] for r in self.led.history(act)]
        self.assertEqual(events, ["requested", "approved", "claimed", "sent"])
        with self.assertRaises(A.Refusal):          # AB-05: never twice
            self.led.execute(act, "owner", lambda p: outcome("sent"))
        self.assertEqual(len(calls), 1)

    def test_unapproved_is_never_performed(self):
        act, _ = self.led.request("message.send", self.payload, "assistant")
        with self.assertRaises(A.Refusal):
            self.led.execute(act, "assistant", lambda p: self.fail("performed unapproved"))

    def test_wrong_code_approves_nothing(self):
        act, dig = self.led.request("message.send", self.payload, "assistant")
        with self.assertRaises(A.Refusal):
            self.led.approve(act, "owner", "000000" if A.code_of(dig) != "000000" else "111111")
        self.assertEqual(self.led.state(act), "requested")

    def test_payload_edited_after_approval_is_refused(self):   # AB-03
        act = self._approved()
        p = os.path.join(self.root, "apple-bridge", "actions", act + ".json")
        data = json.load(open(p))
        data["body"] = "something else"
        json.dump(data, open(p, "w"))
        with self.assertRaises(A.Refusal):
            self.led.execute(act, "owner", lambda p: self.fail("sent an edited payload"))
        self.assertEqual(self.led.state(act), "approved")

    def test_payload_edited_before_approval_is_refused(self):
        act, dig = self.led.request("message.send", self.payload, "assistant")
        p = os.path.join(self.root, "apple-bridge", "actions", act + ".json")
        data = json.load(open(p))
        data["handle"] = "+1 555 010 0199"
        json.dump(data, open(p, "w"))
        with self.assertRaises(A.Refusal):
            self.led.approve(act, "owner", A.code_of(dig))

    def test_claim_is_on_disk_before_perform(self):              # AB-04
        act = self._approved()
        seen = {}

        def perform(p):
            seen["state"] = A.Ledger(self.root).state(act)
            return outcome("sent")
        self.led.execute(act, "owner", perform)
        self.assertEqual(seen["state"], "claimed")

    def test_crash_after_claim_is_never_resent(self):           # AB-05
        act = self._approved()
        st, detail = self.led.execute(act, "owner", lambda p: 1 / 0)
        self.assertEqual(st, "unknown")
        self.assertIn("ZeroDivisionError", detail)
        with self.assertRaises(A.Refusal):
            self.led.execute(act, "owner", lambda p: outcome("sent"))
        self.led.resolve(act, "owner", sent=False, note="checked the app")
        self.assertEqual(self.led.state(act), "resolved-not-sent")
        with self.assertRaises(A.Refusal):
            self.led.execute(act, "owner", lambda p: outcome("sent"))

    def test_precheck_refuses_without_claiming(self):
        act = self._approved()

        def precheck(p):
            raise ValueError("allowlist narrowed")
        with self.assertRaises(A.Refusal):
            self.led.execute(act, "owner", lambda p: self.fail("performed"), precheck=precheck)
        self.assertEqual(self.led.state(act), "approved")

    def test_two_runs_cannot_both_send(self):
        act = self._approved()
        sent = []
        gate = threading.Event()

        def slow(p):
            gate.wait(2)
            sent.append(1)
            return outcome("sent")
        errors = []

        def go(fn):
            try:
                A.Ledger(self.root).execute(act, "owner", fn)
            except A.Refusal as exc:
                errors.append(exc)
        t1 = threading.Thread(target=go, args=(slow,))
        t1.start()
        t2 = threading.Thread(target=go, args=(lambda p: sent.append(2) or outcome("sent"),))
        t2.start()
        gate.set()
        t1.join()
        t2.join()
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(errors), 1)

    def test_cancel_and_list(self):
        act, _ = self.led.request("calendar.create", {"calendar": "Home", "title": "x"}, "a")
        self.led.cancel(act, "owner")
        rows = self.led.list()
        self.assertEqual(rows[0]["state"], "cancelled")
        with self.assertRaises(A.Refusal):
            self.led.approve(act, "owner", rows[0]["code"])

    def test_unknown_kind_refused(self):
        with self.assertRaises(A.Refusal):
            self.led.request("contacts.delete", {}, "a")

    def test_owner_tty_required(self):                            # AB-02
        with self.assertRaises(A.Refusal):
            A.require_owner_tty(FakeTTY(False))
        self.assertTrue(A.require_owner_tty(FakeTTY(True)))


class Proc(object):
    def __init__(self, code, out="", err=""):
        self.returncode, self.stdout, self.stderr = code, out, err


class AppleScriptTests(unittest.TestCase):
    SCRIPT = "on run argv\n  return item 1 of argv\nend run"

    def run_with(self, result):
        seen = {}

        def runner(cmd, **kw):
            seen["cmd"], seen["input"] = cmd, kw.get("input")
            if isinstance(result, Exception):
                raise result
            return result
        return applescript.run(self.SCRIPT, ["a \"b\" \\ c\r\nd e"], runner=runner), seen

    def test_values_travel_as_argv_untouched(self):
        out, seen = self.run_with(Proc(0, "ok"))
        self.assertEqual(out.status, "sent")
        self.assertEqual(seen["cmd"][:2], ["/usr/bin/osascript", "-"])
        self.assertEqual(seen["cmd"][2], "a \"b\" \\ c\r\nd e")
        self.assertEqual(seen["input"], self.SCRIPT)

    def test_timeout_is_unknown(self):
        out, _ = self.run_with(subprocess.TimeoutExpired("osascript", 30))
        self.assertEqual(out.status, "unknown")

    def test_preflight_errors_are_not_sent(self):
        for err in ("execution error: Not authorized to send Apple events to Messages. (-1743)",
                    "execution error: Can't get service 1 whose service type = RCS. (-1728)",
                    "execution error: Messages got an error: Application isn't running. (-600)"):
            out, _ = self.run_with(Proc(1, "", err))
            self.assertEqual(out.status, "not-sent", err)

    def test_other_errors_are_unknown(self):
        out, _ = self.run_with(Proc(1, "", "execution error: Messages got an error: (-1708)"))
        self.assertEqual(out.status, "unknown")

    def test_interpolated_scripts_refused(self):
        with self.assertRaises(ValueError):
            applescript.run('tell application "Messages" to send "x"', [], runner=lambda *a, **k: 0)

    @unittest.skipUnless(os.path.exists("/usr/bin/osacompile"), "macOS only")
    def test_package_scripts_compile(self):
        """Every shipped script compiles (osacompile does not run it, so nothing is sent)."""
        from rasa_apple_bridge import calendar_write, mail_send, send_messages
        scripts = [v for mod in (send_messages, mail_send, calendar_write)
                   for k, v in vars(mod).items() if k.endswith("SCRIPT") and isinstance(v, str)]
        self.assertGreaterEqual(len(scripts), 4)
        tmp = tempfile.mkdtemp(prefix="ab-osa-")
        try:
            for i, s in enumerate(scripts):
                cp = subprocess.run(["/usr/bin/osacompile", "-o", os.path.join(tmp, "%d.scpt" % i),
                                     "-e", s], capture_output=True, text=True)
                self.assertEqual(cp.returncode, 0, cp.stderr + "\n" + s)
        finally:
            shutil.rmtree(tmp)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ab-cfg-")
        os.makedirs(os.path.join(self.root, "apple-bridge"))

    def tearDown(self):
        shutil.rmtree(self.root)

    def write(self, data):
        json.dump(data, open(C.path(self.root), "w"))

    def test_defaults_fail_closed(self):                         # AB-08
        cfg = C.load(self.root)
        self.assertTrue(all(not s["enabled"] for s in cfg["sources"].values()))
        self.assertFalse(cfg["actions"]["messages_send"])
        self.assertEqual(cfg["actions"]["mail_send_accounts"], [])
        self.assertEqual(cfg["actions"]["calendar_write"], [])
        self.assertEqual(cfg["sources"]["mail"]["accounts"], [])

    def test_unknown_key_is_an_error(self):
        self.write({"schema": C.SCHEMA, "actions": {"mail_send_acounts": ["x@example.org"]}})
        with self.assertRaises(C.ConfigError):
            C.load(self.root)

    def test_wrong_type_is_an_error(self):
        self.write({"schema": C.SCHEMA, "actions": {"messages_send": "yes"}})
        with self.assertRaises(C.ConfigError):
            C.load(self.root)

    def test_seed_matches_defaults(self):
        seed = os.path.join(HERE, "..", "seed", "apple-bridge", "config.json.template")
        self.assertEqual(json.load(open(seed)), C.DEFAULTS)


class ReadOnlyTests(unittest.TestCase):
    def test_writes_through_open_ro_raise(self):                 # AB-01
        tmp = tempfile.mkdtemp(prefix="ab-ro-")
        try:
            p = os.path.join(tmp, "x.db")
            con = sqlite3.connect(p)
            con.execute("create table t(a)")
            con.commit()
            con.close()
            ro = appledb.open_ro(p)
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("insert into t values(1)")
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("create table u(b)")
        finally:
            shutil.rmtree(tmp)

    def test_missing(self):
        with self.assertRaises(appledb.Missing):
            appledb.open_ro("/nonexistent-dir-for-test/x.db")

    def test_apple_time(self):
        self.assertEqual(appledb.chat_date_to_unix_ms(0), None)
        self.assertEqual(appledb.chat_date_to_unix_ms(1), (978307200 + 1) * 1000)
        self.assertEqual(appledb.chat_date_to_unix_ms(1_000_000_000_000_000),
                         1_000_000_000 + 978307200000)
        self.assertEqual(appledb.iso_utc(978307200), "2001-01-01T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
