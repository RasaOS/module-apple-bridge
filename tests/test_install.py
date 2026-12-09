# -*- coding: utf-8 -*-
"""Install smoke: bin/init this module and the three record modules into a
scratch project, point the config at fixture databases, and drive the
INSTALLED program end to end — sync every source into real records, request
a send, refuse an approval without a terminal, approve as the owner, run once
(with a fake performer: nothing is sent), and check every module's validator
still passes. Skips when the sibling modules are not checked out."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "content", "bin"))
sys.path.insert(0, os.path.join(HERE, "fixtures"))
sys.path.insert(0, HERE)

from siblings import sibling  # noqa: E402
import addressbook  # noqa: E402
import calendardb  # noqa: E402
import chatdb  # noqa: E402
import maildb  # noqa: E402
from rasa_apple_bridge import actions as A, applescript, cli  # noqa: E402

SIBLINGS = ("module-messages", "module-schedule", "module-crm")
HAVE = all(os.path.exists(os.path.join(sibling(s), "bin", "init")) for s in SIBLINGS)


def rj(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def wj(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


@unittest.skipUnless(HAVE, "module-messages, module-schedule and module-crm are not checked out "
                           "next to this repo (or in $RASA_SIBLINGS)")
class InstallSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="ab-install-")
        cls.proj = os.path.join(cls.tmp, "project")
        os.makedirs(cls.proj)
        for name in SIBLINGS + (None,):
            init = os.path.join(sibling(name) if name else REPO, "bin", "init")
            cp = sh([init, cls.proj])
            assert cp.returncode == 0, (name, cp.stdout, cp.stderr)
        cls.bin = os.path.join(cls.proj, ".claude", "bin")
        cls.env = dict(os.environ, APPLE_BRIDGE_FIXTURES="1", RASA_ACTOR="tester",
                       PYTHONDONTWRITEBYTECODE="1")
        # the record modules' own declarations: who "I" am on text, the home timezone
        with open(os.path.join(cls.proj, "messages", "messages.config.yml"), "a") as fh:
            fh.write("\nidentities:\n  - {id: cell, channel: text, address: +1 555 010 0100}\n"
                     "  - {id: home, channel: email, address: me.personal@example.com}\n"
                     "timezone: America/New_York\n")
        with open(os.path.join(cls.proj, "schedule", "schedule.config.yml"), "a") as fh:
            fh.write("\ntimezone: America/New_York\n")
        # fixture Apple data
        data = os.path.join(cls.tmp, "apple")
        os.makedirs(data)
        cls.chat = os.path.join(data, "chat.db")
        fx, cls.ids = chatdb.standard(cls.chat)
        fx.close()
        cls.ab = addressbook.make_book(os.path.join(data, "AddressBook"), {
            "": [{"uid": "11111111-1111-1111-1111-111111111111:ABPerson", "first": "Ana",
                  "last": "Example", "phones": [("_$!<Mobile>!$_", "+1 555 010 0101")],
                  "emails": [("_$!<Home>!$_", "ana@example.com")]}],
            "Sources/S1": [{"uid": "22222222-2222-2222-2222-222222222222:ABPerson",
                            "first": "Bo", "last": "Sample", "org": "Sample Co",
                            "phones": [("_$!<Work>!$_", "+1 555 010 0102")]}]})
        cls.cal = os.path.join(data, "Calendar.sqlitedb")
        b = calendardb.Builder(cls.cal)
        b.store(1, "Person@Example.org")
        b.calendar(1, "CAL-PERSONAL", "Personal", 1, "/cal/person/events/", 0)
        b.item("u-allday", "Holiday", "2026-10-12T00:00:00Z", "2026-10-12T23:59:59Z", all_day=1)
        b.item("u-timed", "Dentist", "2026-10-13T14:00:00Z", "2026-10-13T15:00:00Z",
               tz="America/New_York")
        b.close()
        cls.mail = maildb.build(os.path.join(data, "Mail"))
        cfg = rj(os.path.join(cls.proj, "apple-bridge", "config.json"))
        s = cfg["sources"]
        s["messages"].update(enabled=True, db=cls.chat)
        s["contacts"].update(enabled=True, dir=cls.ab)
        s["calendar"].update(enabled=True, db=cls.cal, days_back=4000, days_ahead=4000)
        s["mail"].update(enabled=True, root=os.path.join(data, "Mail"),
                         accounts_db=cls.mail["accounts_db"], accounts=[cls.mail["personal"]],
                         days_back=4000)
        cfg["actions"]["messages_send"] = True
        wj(os.path.join(cls.proj, "apple-bridge", "config.json"), cfg)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def bridge(self, *args):
        return sh([os.path.join(self.bin, "apple-bridge")] + list(args) + ["--json"],
                  env=self.env, stdin=subprocess.DEVNULL)

    def tool(self, name, *args):
        return sh([os.path.join(self.bin, name)] + list(args), env=self.env,
                  cwd=self.proj, stdin=subprocess.DEVNULL)

    def test_0_installed_files(self):
        for rel in (".claude/bin/apple-bridge", ".claude/bin/rasa_apple_bridge/appledb.py",
                    ".claude/apple-bridge-rules.md", ".claude/apple-bridge-gate.md",
                    ".claude/skills/apple-bridge/SKILL.md", "apple-bridge/config.json",
                    "apple-bridge/launchd.plist.example",
                    # the record modules' programs are still there (directory-mirror overlays)
                    ".claude/bin/messages", ".claude/bin/schedule", ".claude/bin/crm"):
            self.assertTrue(os.path.exists(os.path.join(self.proj, rel)), rel)
        self.assertFalse(os.path.exists(os.path.join(self.proj, "content")))

    def test_1_doctor(self):
        cp = self.bridge("doctor")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        d = json.loads(cp.stdout)
        self.assertTrue(os.path.isabs(d["interpreter"]))
        self.assertEqual(d["sources"]["messages"]["status"], "readable")

    def test_2_messages_baseline_then_backfill_then_idempotent(self):
        cp = self.bridge("sync", "messages")
        self.assertEqual(cp.returncode, 0, cp.stderr + cp.stdout)
        first = json.loads(cp.stdout)["messages"]
        self.assertEqual(first["new"], 0)                  # first run: baseline, no history
        state = os.path.join(self.proj, "apple-bridge", "state.json")
        st = rj(state)
        st["messages.last_rowid"] = 0                      # the documented backfill
        wj(state, st)
        cp = self.bridge("sync", "messages")
        self.assertEqual(cp.returncode, 0, cp.stderr + cp.stdout)
        res = json.loads(cp.stdout)["messages"]
        self.assertEqual(res["new"], 6, res)               # plain, blob, rcs, mms, group in/out
        cp = self.tool("messages", "threads", "--all", "--json")
        self.assertEqual(cp.returncode, 0, cp.stderr)
        threads = json.loads(cp.stdout)
        threads = threads if isinstance(threads, list) else threads.get("threads", [])
        self.assertEqual(len(threads), 4, cp.stdout)      # three 1:1 chats and one group
        # again from 0: everything is a dupe, nothing new
        st = rj(state)
        st["messages.last_rowid"] = 0
        wj(state, st)
        cp = self.bridge("sync", "messages")
        res = json.loads(cp.stdout)["messages"]
        self.assertEqual((res["new"], res["dupe"]), (0, 6), res)
        cp = self.tool("check-messages")
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)

    def test_3_calendar_contacts_mail(self):
        for src in ("calendar", "contacts", "mail"):
            cp = self.bridge("sync", src)
            self.assertEqual(cp.returncode, 0, "%s: %s %s" % (src, cp.stdout, cp.stderr))
        for src in ("calendar", "contacts", "mail"):            # re-sync: no duplicates
            cp = self.bridge("sync", src)
            self.assertEqual(cp.returncode, 0, "%s again: %s %s" % (src, cp.stdout, cp.stderr))
        ev = json.loads(self.tool("schedule", "list", "--json").stdout)
        self.assertEqual(len(ev if isinstance(ev, list) else ev.get("events", ev)), 2, ev)
        cards = self.tool("crm", "contact", "list", "--json")
        self.assertEqual(cards.returncode, 0, cards.stderr)
        self.assertEqual(len(json.loads(cards.stdout)), 2, cards.stdout)
        for check in ("check-schedule", "check-crm", "check-messages"):
            cp = self.tool(check)
            self.assertEqual(cp.returncode, 0, check + cp.stdout + cp.stderr)

    def test_4_send_needs_the_owner_and_happens_once(self):
        cp = self.tool("messages", "draft", "--kind", "imessage", "--to", chatdb.A,
                       "--body", 'On my way — "10 min"', "--json")
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        msg = json.loads(cp.stdout)["id"]
        cp = self.bridge("request", "send", msg)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        act = json.loads(cp.stdout)["action"]
        # an assistant's shell is not a terminal: approval refuses
        cp = sh([os.path.join(self.bin, "apple-bridge"), "approve", act], env=self.env,
                input="whatever\n")
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("interactive terminal", cp.stderr)
        cp = self.bridge("run", act)                       # unapproved: refused
        self.assertNotEqual(cp.returncode, 0)
        # the owner approves (the ledger call a TTY approval makes)
        led = A.Ledger(self.proj)
        led.approve(act, "owner", A.code_of(A.digest(led.payload(act))))
        performed = []

        def performer(ctx, kind):
            return (lambda p: None), (lambda p: performed.append(p) or
                                      applescript.Outcome(applescript.Outcome.SENT))
        rc = cli.main(["run", act, "--root", self.proj, "--json"],
                      extra={"performer": performer})
        self.assertEqual(rc, 0)
        self.assertEqual(len(performed), 1)
        self.assertEqual(performed[0]["body"], 'On my way — "10 min"')
        self.assertEqual(performed[0].get("handle") or performed[0].get("chat_guid") and
                         chatdb.A, chatdb.A)
        shown = json.loads(self.tool("messages", "show", msg, "--json").stdout)
        self.assertEqual(shown["frontmatter"]["status"], "sent")
        rc = cli.main(["run", act, "--root", self.proj], extra={"performer": performer})
        self.assertNotEqual(rc, 0)                         # never twice
        self.assertEqual(len(performed), 1)

    def test_5_fail_closed_requests(self):
        cp = self.bridge("request", "event", "--calendar", "Personal", "--title", "x",
                         "--start", "2026-10-14T10:00", "--end", "2026-10-14T11:00")
        self.assertNotEqual(cp.returncode, 0)              # calendar_write is empty
        self.assertIn("calendar", cp.stderr.lower())


if __name__ == "__main__":
    unittest.main()
