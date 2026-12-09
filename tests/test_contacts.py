# -*- coding: utf-8 -*-
"""contacts_db: multi-source union, de-duplication, labels, birthdays, vCard, read-only."""
import os
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BIN = os.path.join(ROOT, "content", "bin")
sys.path.insert(0, BIN)
sys.path.insert(0, os.path.join(HERE, "fixtures"))

import addressbook as fx  # noqa: E402
from rasa_apple_bridge import appledb, contacts_db  # noqa: E402

CRM_BIN = os.path.join(os.path.dirname(ROOT), "module-crm", "content", "bin")
HAVE_CRM = os.path.isdir(os.path.join(CRM_BIN, "rasa_crm"))

ANA_1 = "11111111-1111-4111-8111-111111111111:ABPerson"
ANA_2 = "22222222-2222-4222-8222-222222222222:ABPerson"


def sources():
    return {
        "": [  # the root database
            {"uid": ANA_1, "first": "Ana", "last": "Example", "title": "Engineer",
             "phones": [("_$!<Mobile>!$_", "(555) 010-0101")],
             "emails": [("_$!<Work>!$_", "Ana@Example.org")],
             "bday": (fx.apple_seconds(1985, 3, 12), None)},
            {"uid": "33333333-3333-4333-8333-333333333333:ABPerson", "first": "Michael",
             "last": "Sample", "phones": [("_$!<Home>!$_", "+1 555 010 0102")]},
            {"uid": "44444444-4444-4444-8444-444444444444:ABPerson", "first": "Pat",
             "last": "Quinn", "phones": [("_$!<Main>!$_", "555 010 0103")]},
        ],
        "Sources/A": [  # a second source: Ana again, and a nickname form of Michael
            {"uid": ANA_2, "first": "Ana", "middle": "Q", "last": "Example",
             "nickname": "Annie",
             "phones": [("_$!<iPhone>!$_", "+1 555 010 0101"),
                        ("Lake House", "+1 555 010 0110")],
             "emails": [("_$!<Home>!$_", "ana.home@example.org")]},
            {"uid": "55555555-5555-4555-8555-555555555555:ABPerson", "first": "Mike",
             "last": "Sample", "phones": [("_$!<Home>!$_", "(555) 010-0102")],
             "bday": (fx.apple_seconds(2001, 6, 7), 1604)},
        ],
        "Sources/B": [
            # a different person on the same landline: must NOT merge with Pat Quinn
            {"uid": "66666666-6666-4666-8666-666666666666:ABPerson", "first": "Sam",
             "last": "Quinn", "phones": [("_$!<Main>!$_", "+15550100103")]},
            # a company card, a nameless phone-only card, and an empty group-like row
            {"uid": "77777777-7777-4777-8777-777777777777:ABPerson", "org": "Example Org",
             "emails": [("_$!<Work>!$_", "info@example.org")]},
            {"uid": "88888888-8888-4888-8888-888888888888:ABPerson",
             "phones": [("", "+1 555 010 0199")]},
            {"uid": "99999999-9999-4999-8999-999999999999:ABGroup"},
            {"uid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa:ABPerson", "first": "Zed",
             "last": "O'Brien; Jr, \\ X", "org": "Line one\nLine two",
             "bday": (fx.apple_seconds(1990, 7, 8), None)},
        ],
    }


class ContactsReadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = fx.make_book(cls.tmp.name, sources())
        cls.cards = contacts_db.read_contacts(cls.dir)
        cls.by_name = {contacts_db.full_name(c): c for c in cls.cards}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_missing_directory_is_missing_not_empty(self):
        with self.assertRaises(appledb.Missing):
            contacts_db.read_contacts(os.path.join(self.dir, "nope"))

    def test_finds_root_and_source_databases(self):
        found = contacts_db.find_dbs(self.dir)
        self.assertEqual(len(found), 3)
        self.assertEqual(found, sorted(found))

    def test_empty_group_row_is_dropped(self):
        self.assertFalse([c for c in self.cards if c["uid"].startswith("99999999")])

    def test_same_person_in_two_sources_is_one_card(self):
        ana = [c for c in self.cards if c["last"] == "Example"]
        self.assertEqual(len(ana), 1)
        ana = ana[0]
        self.assertEqual(ana["uid"], ANA_1, "the lowest unique id is the stable one")
        self.assertEqual(ana["middle"], "Q")
        self.assertEqual(ana["nickname"], "Annie")
        self.assertEqual(ana["title"], "Engineer")
        # one number written two ways is one phone
        self.assertEqual(len([p for p in ana["phones"] if "010-0101" in p[1] or
                              "010 0101" in p[1]]), 1)
        self.assertEqual(len(ana["phones"]), 2)
        self.assertEqual(len(ana["emails"]), 2)

    def test_nickname_pair_on_one_number_merges(self):
        sample = [c for c in self.cards if c["last"] == "Sample"]
        self.assertEqual(len(sample), 1)
        self.assertEqual(sample[0]["first"], "Michael", "the fuller name wins")
        self.assertEqual(sample[0]["birthday"], "--06-07")

    def test_two_names_on_one_landline_stay_two_people(self):
        quinns = sorted(c["first"] for c in self.cards if c["last"] == "Quinn")
        self.assertEqual(quinns, ["Pat", "Sam"])

    def test_name_matching_rules(self):
        same = contacts_db.same_contact_name
        self.assertTrue(same("Mike Sample", "Michael Sample"))
        self.assertFalse(same("Ann Sample", "Anna Sample"))
        self.assertFalse(same("John Smith", "John Smith Jr"))
        self.assertFalse(same("John", "John Smith"))
        self.assertTrue(same("Jose Perez", "José Pérez"))

    def test_labels_map_to_plain_words(self):
        pl = contacts_db.plain_label
        self.assertEqual(pl("_$!<Mobile>!$_"), "mobile")
        self.assertEqual(pl("_$!<iPhone>!$_"), "mobile")
        self.assertEqual(pl("_$!<HomeFAX>!$_"), "home fax")
        self.assertEqual(pl("Lake House"), "lake house")
        self.assertEqual(pl(None), "")
        ana = self.by_name["Ana Example"]
        self.assertIn(("mobile", "(555) 010-0101"), ana["phones"])
        self.assertIn(("lake house", "+1 555 010 0110"), ana["phones"])
        self.assertIn(("work", "Ana@Example.org"), ana["emails"])

    def test_birthdays(self):
        self.assertEqual(self.by_name["Ana Example"]["birthday"], "1985-03-12")
        self.assertEqual(self.by_name["Zed O'Brien; Jr, \\ X"]["birthday"], "1990-07-08")
        self.assertIsNone(self.by_name["Pat Quinn"]["birthday"])

    def test_company_and_nameless_cards_survive_reading(self):
        self.assertIn("Example Org", self.by_name)
        nameless = [c for c in self.cards if not contacts_db.full_name(c)]
        self.assertEqual(len(nameless), 1)
        self.assertTrue(nameless[0]["uid"])

    def test_output_is_sorted_and_stable(self):
        again = contacts_db.read_contacts(self.dir)
        self.assertEqual(self.cards, again)
        keys = [(c["last"].lower(), c["first"].lower(), c["org"].lower(), c["uid"])
                for c in self.cards]
        self.assertEqual(keys, sorted(keys))

    def test_notes_are_not_part_of_a_card(self):
        for c in self.cards:
            self.assertNotIn("note", c)
            self.assertNotIn("notes", c)

    def test_a_write_through_the_reader_handle_raises(self):
        path = contacts_db.find_dbs(self.dir)[0]
        con = appledb.open_ro(path)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("INSERT INTO ZABCDRECORD (Z_PK, ZFIRSTNAME) VALUES (999, 'X')")
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("DELETE FROM ZABCDRECORD")
        finally:
            con.close()
        con = sqlite3.connect(path)
        n = con.execute("SELECT COUNT(*) FROM ZABCDRECORD").fetchone()[0]
        con.close()
        self.assertEqual(n, 3)


class VCardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = fx.make_book(cls.tmp.name, sources())
        cls.cards = contacts_db.read_contacts(cls.dir)
        cls.text = contacts_db.to_vcard(cls.cards)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_shape(self):
        self.assertTrue(self.text.startswith("BEGIN:VCARD\r\nVERSION:3.0\r\n"))
        self.assertNotIn("\n", self.text.replace("\r\n", ""))
        for line in self.text.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)

    def test_nameless_card_is_left_out(self):
        self.assertEqual(self.text.count("BEGIN:VCARD"),
                         len([c for c in self.cards if contacts_db.full_name(c)]))
        self.assertNotIn("555 010 0199", self.text)

    def test_vcard_uid(self):
        self.assertEqual(contacts_db.vcard_uid(ANA_1), "urn:uuid:11111111-1111-4111-8111-111111111111")
        self.assertEqual(contacts_db.vcard_uid("not a uuid:ABPerson"),
                         "urn:apple-contacts:not-a-uuid:ABPerson")

    def test_resync_text_is_identical(self):
        again = contacts_db.to_vcard(contacts_db.read_contacts(self.dir))
        self.assertEqual(self.text, again)

    @unittest.skipUnless(HAVE_CRM, "sibling module-crm is not checked out next to this repo")
    def test_round_trip_through_crm_parser(self):
        sys.path.insert(0, CRM_BIN)
        try:
            from rasa_crm import vcard as crm_vcard
        finally:
            sys.path.remove(CRM_BIN)
        incoming = crm_vcard.parse(self.text)
        by_fn = {i.fn: i for i in incoming}
        self.assertEqual(len(incoming), len(by_fn), "no duplicate cards in the file")
        ana = by_fn["Ana Example"]
        self.assertEqual(ana.uid, "urn:uuid:11111111-1111-4111-8111-111111111111")
        self.assertEqual(ana.name.get("given"), "Ana")
        self.assertEqual(ana.name.get("family"), "Example")
        self.assertEqual(ana.name.get("additional"), "Q")
        self.assertEqual(ana.nickname, ["Annie"])
        self.assertEqual(ana.title, "Engineer")
        self.assertEqual(ana.birthday, "1985-03-12")
        phones = {(p.get("label"), p["value"]) for p in ana.lists["phone"]}
        self.assertIn(("mobile", "(555) 010-0101"), phones)
        self.assertIn(("lake-house", "+1 555 010 0110"), phones)
        emails = {(e.get("label"), e["value"]) for e in ana.lists["email"]}
        self.assertIn(("work", "Ana@Example.org"), emails)
        self.assertIn(("home", "ana.home@example.org"), emails)
        # a year-less birthday survives as --MM-DD
        self.assertEqual(by_fn["Michael Sample"].birthday, "--06-07")
        # hostile characters in names round-trip exactly (a newline in the org becomes ", " in crm)
        zed = by_fn["Zed O'Brien; Jr, \\ X"]
        self.assertEqual(zed.name["family"], "O'Brien; Jr, \\ X")
        self.assertEqual(zed.org, "Line one, Line two")
        # a company card is an org
        self.assertEqual(by_fn["Example Org"].kind, "org")
        # re-sync: parsing the regenerated file gives the same UIDs
        again = crm_vcard.parse(contacts_db.to_vcard(contacts_db.read_contacts(self.dir)))
        self.assertEqual(sorted(i.uid for i in incoming), sorted(i.uid for i in again))


if __name__ == "__main__":
    unittest.main()
