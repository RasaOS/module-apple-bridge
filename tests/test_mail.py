# -*- coding: utf-8 -*-
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "content", "bin"))
sys.path.insert(0, os.path.join(HERE, "fixtures"))
sys.path.insert(0, HERE)
from siblings import sibling_bin  # noqa: E402
MESSAGES_BIN = sibling_bin("module-messages")

import maildb as fx  # noqa: E402
from rasa_apple_bridge import appledb, applescript, emlx, mail_db, mail_send  # noqa: E402


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ab-mail-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.f = fx.build(self.tmp)
        self.con = mail_db.open_index(self.f["root"])
        self.addCleanup(self.con.close)

    def read(self, allow, **kw):
        kw.setdefault("accounts_db", self.f["accounts_db"])
        return mail_db.read_messages(self.con, self.f["root"], allow, **kw)

    def ids(self, rows):
        return [r["rowid"] for r in rows]


class TestReader(Fixture):
    def test_find_index_picks_newest_version(self):
        base = os.path.join(self.tmp, "lib")
        for v in ("V9", "V10", "V2"):
            os.makedirs(os.path.join(base, v, "MailData"))
            open(os.path.join(base, v, "MailData", "Envelope Index"), "w").close()
        self.assertTrue(mail_db.find_envelope_index(base).endswith("V10/MailData/Envelope Index"))
        self.assertTrue(mail_db.find_envelope_index(self.f["root"]).endswith("Envelope Index"))
        with self.assertRaises(mail_db.MailUnavailable):
            mail_db.find_envelope_index(os.path.join(self.tmp, "nowhere"))

    def test_allowed_accounts_only_newest_first(self):
        i = self.f["ids"]
        rows = self.read([self.f["personal"], self.f["work"]], since_unix=fx.hours_ago(48))
        self.assertEqual(self.ids(rows), [i["m1"], i["m3"], i["m2"], i["partial"], i["nofile"]])
        self.assertEqual(rows[0]["account"], self.f["personal"])
        self.assertEqual(rows[0]["sender"], "ana@example.com")
        self.assertEqual(rows[2]["subject"], "Re: Invoice 100%_due")
        self.assertEqual(rows[0]["message_id"], "m1@example.com")
        for bad in ("other", "gone", "trash", "old", "legacy", "orphan"):
            self.assertNotIn(i[bad], self.ids(rows))

    def test_work_account_resolves_through_parent(self):
        rows = self.read([self.f["work"]])
        self.assertEqual(self.ids(rows), [self.f["ids"]["m3"]])

    def test_empty_allowlist_reads_nothing(self):
        self.assertEqual(self.read([]), [])
        self.assertEqual(self.read(["", "  "]), [])
        self.assertEqual(self.read(None), [])

    def test_unknown_account_reads_nothing(self):
        self.assertEqual(self.read(["nobody@example.com"]), [])

    def test_unresolvable_account_excluded_even_when_named_by_other(self):
        # the orphan uuid is not in Accounts4: it resolves to nothing, so it is excluded
        rows = self.read([self.f["personal"], self.f["work"]], since_unix=0)
        self.assertNotIn(self.f["ids"]["orphan"], self.ids(rows))

    def test_accounts_db_unreadable_fails_closed(self):
        rows = self.read([self.f["personal"]], accounts_db=os.path.join(self.tmp, "missing.sqlite"))
        self.assertEqual(rows, [])

    def test_account_url_with_address_works_when_allowed(self):
        rows = self.read(["legacy@example.com"])
        self.assertEqual(self.ids(rows), [self.f["ids"]["legacy"]])
        self.assertIsNone(rows[0]["emlx_path"])

    def test_uuid_in_allowlist_is_accepted(self):
        rows = self.read([fx.PERSONAL])
        self.assertIn(self.f["ids"]["m1"], self.ids(rows))
        # even with the Accounts database unreadable, a named uuid is still determined
        rows = self.read([fx.PERSONAL], accounts_db=os.path.join(self.tmp, "missing.sqlite"))
        self.assertIn(self.f["ids"]["m1"], self.ids(rows))

    def test_missing_file_gives_none_and_partial_is_found(self):
        rows = {r["rowid"]: r for r in self.read([self.f["personal"]])}
        i = self.f["ids"]
        self.assertIsNone(rows[i["nofile"]]["emlx_path"])
        self.assertIsNone(rows[i["nofile"]]["message_id"])
        self.assertTrue(rows[i["partial"]]["partial"])
        self.assertTrue(rows[i["partial"]]["emlx_path"].endswith("%d.partial.emlx" % i["partial"]))
        self.assertFalse(rows[i["m1"]]["partial"])

    def test_limit_and_since(self):
        self.assertEqual(len(self.read([self.f["personal"]], limit=1)), 1)
        rows = self.read([self.f["personal"]], since_unix=fx.hours_ago(3))
        self.assertEqual(self.ids(rows), [self.f["ids"]["m1"]])

    def test_list_accounts(self):
        accts = {a["id"]: a for a in mail_db.list_accounts(self.con, self.f["root"], self.f["accounts_db"])}
        self.assertEqual(accts[fx.PERSONAL]["address"], self.f["personal"])
        self.assertEqual(accts[fx.WORK]["address"], self.f["work"])
        self.assertEqual(accts[fx.PERSONAL]["mailboxes"], 2)
        orphan = accts["44444444-4444-4444-4444-444444444444"]
        self.assertIsNone(orphan["address"])
        self.assertEqual(orphan["label"], orphan["id"])
        self.assertEqual(accts["legacy@example.com"]["address"], "legacy@example.com")

    def test_schema_change_is_unavailable_not_empty(self):
        broken = os.path.join(self.tmp, "V11", "MailData")
        os.makedirs(broken)
        b = sqlite3.connect(os.path.join(broken, "Envelope Index"))
        b.execute("CREATE TABLE mailboxes (ROWID INTEGER PRIMARY KEY, url TEXT)")
        b.execute("INSERT INTO mailboxes (url) VALUES ('imap://%s/INBOX')" % fx.PERSONAL)
        b.commit()
        b.close()
        con = mail_db.open_index(os.path.join(self.tmp, "V11"))
        self.addCleanup(con.close)
        with self.assertRaises(mail_db.MailUnavailable):
            mail_db.read_messages(con, os.path.join(self.tmp, "V11"), [fx.PERSONAL],
                                  accounts_db=self.f["accounts_db"])

    def test_mailbox_path_and_account_key(self):
        self.assertEqual(mail_db.mailbox_path("imap://u/Deleted%20Messages"), "Deleted Messages")
        self.assertEqual(mail_db.account_key("imap://u%40example.com@host/INBOX"), "u@example.com")
        self.assertEqual(mail_db.account_key("garbage"), "")

    def test_writes_through_open_ro_raise(self):
        for con in (self.con, appledb.open_ro(self.f["accounts_db"])):
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("DELETE FROM mailboxes" if con is self.con else "DELETE FROM ZACCOUNT")
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("CREATE TABLE evil (x)")
            con.close() if con is not self.con else None


class TestEmlx(Fixture):
    def test_split_exact_bytes_and_ignores_plist(self):
        body = b"Subject: x\r\n\r\nhi\r\n"
        self.assertEqual(emlx.split(fx.emlx_bytes(body)), body)
        self.assertEqual(emlx.split(fx.emlx_bytes(body, trailer=b"")), body)

    def test_split_binary_bytes_survive(self):
        body = b"Subject: x\r\n\r\n\xff\xfe\x00bin\r\n"
        self.assertEqual(emlx.split(fx.emlx_bytes(body)), body)

    def test_bad_files_refused(self):
        for raw in (b"", b"no newline", b"abc\nbody", b"0\n", b"500\nshort"):
            with self.assertRaises(emlx.EmlxError):
                emlx.split(raw)

    def test_read_partial_file(self):
        p = fx.write_emlx(self.tmp, "acct", 777, b"Subject: p\r\n\r\npartial text\r\n", name="777.partial.emlx")
        self.assertTrue(emlx.is_partial(p))
        self.assertEqual(emlx.read_rfc822(p), b"Subject: p\r\n\r\npartial text\r\n")
        self.assertEqual(emlx.find_emlx(os.path.join(self.tmp, "acct"), "INBOX", 777), p)

    def test_find_emlx_guards(self):
        acct = os.path.join(self.tmp, fx.PERSONAL)
        self.assertIsNone(emlx.find_emlx(acct, "INBOX", 5555))
        self.assertIsNone(emlx.find_emlx(acct, "../x", 1))
        self.assertIsNone(emlx.find_emlx(acct, "INBOX/../../x", 1))

    def test_message_id(self):
        self.assertEqual(emlx.message_id(b"Message-ID: <a.b@example.com>\r\n\r\nx"), "a.b@example.com")
        self.assertEqual(emlx.message_id(b"Message-ID: bare@example.com\n\nx"), "bare@example.com")
        self.assertIsNone(emlx.message_id(b"Subject: none\r\n\r\nMessage-ID: <in-body@x>"))


class TestExport(Fixture):
    def test_export_bytes_identical(self):
        rows = self.read([self.f["personal"], self.f["work"]])
        out = os.path.join(self.tmp, "out")
        skipped = []
        paths = mail_db.export_eml(rows, out, skipped)
        by_id = {int(os.path.basename(p)[5:-4]): p for p in paths}
        names = {v: k for k, v in self.f["ids"].items()}
        for rid, p in by_id.items():
            with open(p, "rb") as fh:
                self.assertEqual(fh.read(), self.f["raw"][names[rid]])
        self.assertEqual(len(paths), 5)  # m1 m2 m3 partial + ... nofile skipped
        self.assertEqual([s[0] for s in skipped], [self.f["ids"]["nofile"]])

    def test_empty_allowlist_exports_nothing(self):
        out = os.path.join(self.tmp, "out")
        self.assertEqual(mail_db.export_eml(self.read([]), out), [])

    @unittest.skipUnless(os.path.isdir(os.path.join(MESSAGES_BIN, "rasa_messages")),
                         "module-messages not checked out beside this repo")
    def test_round_trip_through_messages_reader(self):
        sys.path.insert(0, MESSAGES_BIN)
        try:
            from rasa_messages import mail as M
        finally:
            sys.path.remove(MESSAGES_BIN)
        rows = self.read([self.f["personal"], self.f["work"]])
        out = os.path.join(self.tmp, "out")
        paths = mail_db.export_eml(rows, out)
        items, _notes = M.read_eml_files(paths, {"me@example.org"})
        by_ext = {i.external_id: i for i in items}
        for r in rows:
            if r["emlx_path"]:
                self.assertIn(r["message_id"], by_ext)  # external_id == Message-ID
        self.assertEqual(by_ext["m1@example.com"].subject, "Dinner Friday")
        self.assertEqual(by_ext["m1@example.com"].status, "received")
        self.assertEqual(by_ext["m3@example.com"].from_, "boss@example.org")
        # a second export + read yields the same ids: a re-import dedupes
        again, _ = M.read_eml_files(mail_db.export_eml(rows, os.path.join(self.tmp, "out2")),
                                    {"me@example.org"})
        self.assertEqual(sorted(i.external_id for i in again), sorted(by_ext))


class FakeRunner(object):
    def __init__(self, returncode=0, stderr=""):
        self.calls = []
        self.rc, self.err = returncode, stderr

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))

        class CP(object):
            returncode, stdout = self.rc, ""
            stderr = self.err
        return CP()


ME = "me@example.com"


def payload(**over):
    p = {"account": ME, "from": ME, "to": ["ana@example.org"], "cc": [], "bcc": [],
         "subject": "Dinner Friday", "body": "See you at 7."}
    p.update(over)
    return p


class TestSend(unittest.TestCase):
    def test_check_allowed(self):
        self.assertEqual(mail_send.check_allowed("ME@example.com", [ME]), ME)
        for allow in ([], None, [""], ["other@example.com"]):
            with self.assertRaises(ValueError):
                mail_send.check_allowed(ME, allow)
        with self.assertRaises(ValueError):
            mail_send.check_allowed("", [ME])

    def test_perform_refuses_without_allowlist_and_sends_nothing(self):
        r = FakeRunner()
        for allow in (None, [], ["other@example.com"]):
            with self.assertRaises(ValueError):
                mail_send.perform(payload(), runner=r, allowlist=allow)
        self.assertEqual(r.calls, [])

    def test_from_must_also_be_allowed(self):
        r = FakeRunner()
        with self.assertRaises(ValueError):
            mail_send.perform(payload(**{"from": "boss@example.org"}), runner=r, allowlist=[ME])
        self.assertEqual(r.calls, [])

    def test_sends_with_every_value_in_argv(self):
        r = FakeRunner()
        out = mail_send.perform(payload(to=["a@example.org", "b@example.org"], cc=["c@example.org"],
                                        bcc=["d@example.org"]), runner=r, allowlist=[ME])
        self.assertEqual(out.status, applescript.Outcome.SENT)
        cmd, kw = r.calls[0]
        self.assertEqual(cmd[:2], [applescript.OSASCRIPT, "-"])
        self.assertEqual(cmd[2:], [ME, "Dinner Friday", "See you at 7.", "2", "1", "1",
                                   "a@example.org", "b@example.org", "c@example.org", "d@example.org"])
        self.assertIn("on run argv", kw["input"])
        self.assertEqual(kw["input"], mail_send.SEND_SCRIPT)

    def test_hostile_strings_arrive_unchanged_in_argv(self):
        subj = 'Hi "there" \\ & do shell script "x" \' `id` $(id) ☃'
        body = 'line 1\nline 2 " & do shell script "x"\ntell application "Finder" to quit\\n\t end run'
        r = FakeRunner()
        mail_send.perform(payload(subject=subj, body=body.replace("\n", "\r\n")), runner=r, allowlist=[ME])
        cmd, kw = r.calls[0]
        self.assertEqual(cmd[3], subj)
        self.assertEqual(cmd[4], body)  # CRLF -> LF is the only change, as in the original
        self.assertNotIn("shell script", kw["input"])
        self.assertNotIn(subj, kw["input"])
        self.assertNotIn("ana@example.org", kw["input"])
        self.assertNotIn(ME, kw["input"])

    def test_lone_cr_normalised(self):
        r = FakeRunner()
        mail_send.perform(payload(body="a\rb"), runner=r, allowlist=[ME])
        self.assertEqual(r.calls[0][0][4], "a\nb")

    def test_rejects_malformed_values(self):
        bad = [
            payload(to=[]), payload(to="ana@example.org"), payload(to=["Ana <ana@example.org>"]),
            payload(to=["a@example.org, b@example.org"]), payload(to=["a@example.org\nBcc: x@example.org"]),
            payload(cc=["nope"]), payload(bcc=["a@b"]), payload(subject=""), payload(subject="a\nb"),
            payload(subject="a\rb"), payload(subject="x" * 301), payload(body="  \n"), payload(body=None),
            payload(to=["u%d@example.org" % n for n in range(101)]),
        ]
        for p in bad:
            r = FakeRunner()
            with self.assertRaises(ValueError, msg=repr(p)):
                mail_send.perform(p, runner=r, allowlist=[ME])
            self.assertEqual(r.calls, [])

    def test_outcomes(self):
        out = mail_send.perform(payload(), runner=FakeRunner(1, "execution error (-1743)"), allowlist=[ME])
        self.assertEqual(out.status, applescript.Outcome.NOT_SENT)
        out = mail_send.perform(payload(), runner=FakeRunner(1, "something odd"), allowlist=[ME])
        self.assertEqual(out.status, applescript.Outcome.UNKNOWN)

    def test_timeout_is_unknown(self):
        import subprocess

        def boom(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 1)
        out = mail_send.perform(payload(), runner=boom, allowlist=[ME])
        self.assertEqual(out.status, applescript.Outcome.UNKNOWN)


class TestNoNetworkNoStrays(unittest.TestCase):
    def test_sources_have_no_network_or_subprocess_imports(self):
        d = os.path.join(HERE, "..", "content", "bin", "rasa_apple_bridge")
        for name in ("mail_db.py", "emlx.py", "mail_send.py"):
            with open(os.path.join(d, name), encoding="utf-8") as fh:
                src = fh.read()
            for bad in ("smtplib", "import socket", "urllib.request", "import subprocess", "http.client"):
                self.assertNotIn(bad, src, name)


if __name__ == "__main__":
    unittest.main()
