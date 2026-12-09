# -*- coding: utf-8 -*-
"""contacts_db — read the macOS address book (AddressBook .abcddb) and write vCard.

Why a direct read: Contacts.app keeps one SQLite file per source (iCloud,
Exchange, CardDAV, "On My Mac") under Sources/<UUID>/, plus one at the root,
and the layout has shifted across macOS versions. So the reader walks the
whole tree for *.abcddb instead of hard-coding paths, and takes the UNION: a
person saved in two sources must not appear twice, and two different people
who share a landline must not be merged.

Read-only, always: every file is opened through appledb.open_ro (mode=ro plus
query_only), so a bug here cannot alter the user's address book. Notes are
deliberately NOT read: free-text notes in Contacts are private long-form text
and are not part of what a CRM import needs.

Re-sync idempotence: every card carries a stable UID (the AddressBook unique
id), and `crm import` dedupes on vCard UID. Re-running the export and the
import updates the same cards instead of duplicating them. When one person
exists in several sources, the lowest unique id is the UID, so the choice does
not depend on the order the disk lists the files.
"""
import os
import re
import sqlite3
import unicodedata
import uuid as _uuid

from . import appledb

#: Apple uses year 1604 as the placeholder for "month and day only".
BIRTHDAY_YEAR_UNKNOWN = 1604
MAX_DEPTH = 5

# Apple's built-in label tokens look like _$!<Mobile>!$_. Map them to plain words.
_LABEL_WRAP = re.compile(r"^_\$!<(.*)>!\$_$", re.S)
_LABEL_ALIASES = {
    "iphone": "mobile", "cell": "mobile", "cellular": "mobile",
    "homefax": "home fax", "workfax": "work fax", "otherfax": "fax",
    "main": "main", "other": "other", "pager": "pager",
}


def plain_label(raw):
    """_$!<Mobile>!$_ -> 'mobile'; a user-typed label is kept, lower-cased; none -> ''."""
    if not raw:
        return ""
    s = _LABEL_WRAP.sub(r"\1", str(raw).strip()).strip().lower()
    s = re.sub(r"\s+", " ", s)
    return _LABEL_ALIASES.get(s, s)


# ---------------------------------------------------------------- phones

_EXT = re.compile(r"\s*(?:x|ext\.?|extension|#)\s*\d{1,6}$", re.I)


def phone_e164(raw):
    """A phone in one comparable form ('+15550100101'), '' when it has no digits.

    The one place a phone's shape is decided, so "(555) 010-0101" and
    "+1 555 010 0101" meet. A number written with its country code keeps it;
    a bare 10-digit number, or 11 starting with 1, is taken as North American.
    An extension is not part of the number.
    """
    trimmed = _EXT.sub("", (raw or "").strip())
    digits = re.sub(r"\D", "", trimmed)
    if not digits:
        return ""
    if trimmed.startswith("+"):
        return "+" + digits
    if digits.startswith("00") and len(digits) > 10:
        return "+" + digits[2:]
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return "+" + digits


# ---------------------------------------------------------------- names

# Listed, never guessed: a prefix is not enough ("Ann"/"Anna" with one surname
# are often two people sharing a household number).
_NICKNAMES = [
    ("wes", "wesley"), ("mike", "michael"), ("bob", "robert"), ("rob", "robert"),
    ("bill", "william"), ("will", "william"), ("jim", "james"), ("jimmy", "james"),
    ("joe", "joseph"), ("tom", "thomas"), ("dave", "david"), ("dan", "daniel"),
    ("chris", "christopher"), ("matt", "matthew"), ("steve", "steven"),
    ("steve", "stephen"), ("tony", "anthony"), ("andy", "andrew"),
    ("kate", "katherine"), ("kathy", "katherine"), ("liz", "elizabeth"),
    ("beth", "elizabeth"), ("jen", "jennifer"), ("jenny", "jennifer"),
    ("sam", "samuel"), ("ben", "benjamin"), ("nick", "nicholas"),
    ("rick", "richard"), ("dick", "richard"), ("ted", "edward"), ("ed", "edward"),
    ("charlie", "charles"), ("chuck", "charles"), ("pat", "patrick"),
    ("pete", "peter"), ("ken", "kenneth"),
]
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


def _tokens(name):
    s = unicodedata.normalize("NFD", name or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).split()


def _same_first(a, b):
    return a == b or any((a == n and b == f) or (b == n and a == f) for n, f in _NICKNAMES)


def same_contact_name(a, b):
    """Do two names on one handle belong to ONE person?

    Same after case, accents and punctuation; or the shorter (two or more
    words) is contained in the longer; or the surname matches and the first
    names are a listed nickname pair. A lone first name never matches a fuller
    one, two different first names with one surname never match, and a
    generational suffix (Jr, III) must be on both or neither: contact cards
    cannot say who those are, so they stay separate rather than being merged
    wrongly.
    """
    ta, tb = _tokens(a), _tokens(b)
    if sorted(t for t in ta if t in _SUFFIXES) != sorted(t for t in tb if t in _SUFFIXES):
        return False
    ta = [t for t in ta if t not in _SUFFIXES]
    tb = [t for t in tb if t not in _SUFFIXES]
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    s, l = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(s) < 2:
        return False
    if all(t in l for t in s):
        return True
    return _same_first(s[0], l[0]) and s[-1] == l[-1]


def full_name(card):
    parts = [p for p in (card.get("first"), card.get("last")) if p]
    if parts:
        return " ".join(parts)
    return card.get("nickname") or card.get("org") or ""


# ---------------------------------------------------------------- reading

def find_dbs(root):
    """Every .abcddb under root (depth-capped), sorted so the result never
    depends on the order the disk lists files."""
    root = os.path.expanduser(root)
    if not os.path.isdir(root):
        raise appledb.Missing("no AddressBook directory at %s" % root)
    found = []
    base_depth = root.rstrip(os.sep).count(os.sep)
    for here, dirs, files in os.walk(root):
        if here.rstrip(os.sep).count(os.sep) - base_depth >= MAX_DEPTH:
            dirs[:] = []
        for f in files:
            if f.endswith(".abcddb"):
                found.append(os.path.join(here, f))
    return sorted(found)


def _birthday(apple_seconds, explicit_year):
    """ZBIRTHDAY (Apple seconds, UTC fields) -> 'YYYY-MM-DD', '--MM-DD' or None."""
    if apple_seconds is None:
        return None
    try:
        import datetime as dt
        d = dt.datetime.fromtimestamp(float(apple_seconds) + appledb.APPLE_EPOCH_UNIX,
                                      tz=dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    if explicit_year and explicit_year != BIRTHDAY_YEAR_UNKNOWN:
        year = explicit_year
    elif explicit_year is None and d.year != BIRTHDAY_YEAR_UNKNOWN:
        year = d.year
    else:
        return "--%02d-%02d" % (d.month, d.day)
    return "%04d-%02d-%02d" % (year, d.month, d.day)


def _rows(con, sql):
    try:
        return con.execute(sql).fetchall()
    except sqlite3.OperationalError:
        # Schema differences across macOS versions degrade to "no such field".
        return []


def _columns(con, table):
    try:
        return {r[1] for r in con.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.Error:
        return set()


def _read_one(path):
    con = appledb.open_ro(path)
    try:
        cols = _columns(con, "ZABCDRECORD")
        if not cols:
            return []

        def col(name, alias=None):
            return ("%s AS %s" % (name, alias or name)) if name in cols else \
                   ("NULL AS %s" % (alias or name))
        recs = _rows(con, "SELECT Z_PK AS pk, %s FROM ZABCDRECORD" % ", ".join([
            col("ZUNIQUEID", "uid"), col("ZFIRSTNAME", "first"), col("ZMIDDLENAME", "middle"),
            col("ZLASTNAME", "last"), col("ZORGANIZATION", "org"), col("ZNICKNAME", "nickname"),
            col("ZJOBTITLE", "title"), col("ZBIRTHDAY", "bday"),
            col("ZBIRTHDAYYEAR", "bday_year")]))
        by_pk = {}
        for r in recs:
            card = {
                "uid": r["uid"] or None,
                "first": (r["first"] or "").strip(), "middle": (r["middle"] or "").strip(),
                "last": (r["last"] or "").strip(), "nickname": (r["nickname"] or "").strip(),
                "org": (r["org"] or "").strip(), "title": (r["title"] or "").strip(),
                "phones": [], "emails": [],
                "birthday": _birthday(r["bday"], r["bday_year"]),
                "_src": path,
            }
            by_pk[r["pk"]] = card
        for r in _rows(con, "SELECT ZOWNER AS o, ZFULLNUMBER AS v, %s FROM ZABCDPHONENUMBER "
                            "WHERE ZFULLNUMBER IS NOT NULL ORDER BY Z_PK"
                       % ("ZLABEL AS l" if "ZLABEL" in _columns(con, "ZABCDPHONENUMBER")
                          else "NULL AS l")):
            c = by_pk.get(r["o"])
            if c is not None and r["v"].strip():
                c["phones"].append((plain_label(r["l"]), r["v"].strip()))
        for r in _rows(con, "SELECT ZOWNER AS o, ZADDRESS AS v, %s FROM ZABCDEMAILADDRESS "
                            "WHERE ZADDRESS IS NOT NULL ORDER BY Z_PK"
                       % ("ZLABEL AS l" if "ZLABEL" in _columns(con, "ZABCDEMAILADDRESS")
                          else "NULL AS l")):
            c = by_pk.get(r["o"])
            if c is not None and r["v"].strip():
                c["emails"].append((plain_label(r["l"]), r["v"].strip()))
        # Group rows and other non-person records carry no name and no handle.
        return [c for c in by_pk.values()
                if full_name(c) or c["phones"] or c["emails"]]
    finally:
        con.close()


def _handles(card):
    h = set()
    for _l, v in card["phones"]:
        e = phone_e164(v)
        if e:
            h.add(e)
    for _l, v in card["emails"]:
        h.add(v.lower())
    return h


def _fuller(a, b):
    ka = (len(_tokens(full_name(a))), len(full_name(a)))
    kb = (len(_tokens(full_name(b))), len(full_name(b)))
    return b if kb > ka else a


def _merge(a, b):
    """One person seen twice: the fuller card wins fields, handles are unioned."""
    base, other = (b, a) if _fuller(a, b) is b else (a, b)
    out = dict(base)
    for k in ("first", "middle", "last", "nickname", "org", "title"):
        if not out[k]:
            out[k] = other[k]
    out["birthday"] = base["birthday"] or other["birthday"]
    for key, norm in (("phones", phone_e164), ("emails", lambda v: v.lower())):
        seen, merged = set(), []
        for lab, val in list(base[key]) + list(other[key]):
            n = norm(val)
            if n in seen:
                continue
            seen.add(n)
            merged.append((lab, val))
        out[key] = merged
    uids = [u for u in (a["uid"], b["uid"]) if u]
    out["uid"] = min(uids) if uids else None
    return out


def read_contacts(dir_path):
    """Contacts across the root db and Sources/*/ dbs -> [dict], de-duplicated, sorted.

    Each dict: uid, first, last, middle, nickname, org, title, phones
    [(label, value)], emails [(label, value)], birthday ('YYYY-MM-DD',
    '--MM-DD' or None). Notes are excluded on purpose.

    Merging: the same unique id is the same card. Beyond that, two cards are
    one person only when they share a phone or email AND their names agree
    (same_contact_name, or one has no name at all). Two different names on one
    number stay two cards.
    """
    cards = []
    for path in find_dbs(dir_path):
        cards.extend(_read_one(path))
    cards.sort(key=lambda c: (c["_src"], c["uid"] or ""))

    # 1) same unique id
    by_uid, rest = {}, []
    for c in cards:
        if c["uid"] and c["uid"] in by_uid:
            by_uid[c["uid"]] = _merge(by_uid[c["uid"]], c)
        elif c["uid"]:
            by_uid[c["uid"]] = c
        else:
            rest.append(c)
    cards = list(by_uid.values()) + rest

    # 2) same person in two sources: shared handle + agreeing names
    merged = True
    while merged:
        merged = False
        owner = {}
        for i, c in enumerate(cards):
            for h in _handles(c):
                j = owner.setdefault(h, i)
                if j == i:
                    continue
                o = cards[j]
                na, nb = full_name(o), full_name(c)
                if (not na or not nb) or same_contact_name(na, nb):
                    cards[j] = _merge(o, c)
                    del cards[i]
                    merged = True
                    break
            if merged:
                break

    out = []
    for c in cards:
        c = dict(c)
        c.pop("_src", None)
        if not c["uid"]:
            seed = "|".join([full_name(c).lower()] + sorted(_handles(c)))
            c["uid"] = "nouid:" + _uuid.uuid5(_uuid.NAMESPACE_URL,
                                              "rasa-apple-bridge/contact/" + seed).hex
        out.append(c)
    out.sort(key=lambda c: (c["last"].lower(), c["first"].lower(), c["org"].lower(), c["uid"]))
    return out


# ---------------------------------------------------------------- vCard

def vcard_uid(raw):
    """AddressBook unique id -> a stable vCard UID without spaces.

    'E1F0...-...:ABPerson' -> 'urn:uuid:e1f0...' when the id is a UUID; any other
    id is carried verbatim under urn:apple-contacts:.
    """
    base = (raw or "").split(":", 1)[0]
    try:
        return "urn:uuid:%s" % _uuid.UUID(base)
    except ValueError:
        return "urn:apple-contacts:" + re.sub(r"\s+", "-", raw or "")


def _esc(s):
    s = (s or "").replace("\r\n", "\n").replace("\r", "\n")
    return s.replace("\\", "\\\\").replace(";", "\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line):
    """RFC 6350 sec. 3.2: at most 75 octets a line, never split inside a character."""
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


_STD_TYPES = {"phone": {"home": "home", "work": "work", "mobile": "cell", "fax": "fax",
                        "pager": "pager"},
              "email": {"home": "home", "work": "work"}}


def to_vcard(cards):
    """cards (read_contacts output) -> vCard 3.0 text, CRLF lines.

    Accepted by `crm import FILE.vcf`, which dedupes on UID. A label that is not
    a standard TYPE travels as a property group plus X-ABLabel, the way Apple's
    own export carries it. A card with no name, nickname or organization has
    nothing to title a CRM card with, so it is left out of the file.
    """
    lines = []
    for c in cards:
        fn = full_name(c)
        if not fn:
            continue
        lines += ["BEGIN:VCARD", "VERSION:3.0"]
        lines.append(_fold("FN:" + _esc(fn)))
        lines.append(_fold("N:%s;%s;%s;;" % (_esc(c.get("last")), _esc(c.get("first")),
                                            _esc(c.get("middle")))))
        if c.get("nickname"):
            lines.append(_fold("NICKNAME:" + _esc(c["nickname"])))
        if c.get("org"):
            lines.append(_fold("ORG:" + _esc(c["org"])))
            if not (c.get("first") or c.get("last") or c.get("nickname")):
                lines.append("X-ABShowAs:COMPANY")
        if c.get("title"):
            lines.append(_fold("TITLE:" + _esc(c["title"])))
        group = 0
        for prop, key in (("TEL", "phones"), ("EMAIL", "emails")):
            kind = "phone" if prop == "TEL" else "email"
            for label, value in c.get(key) or []:
                std = _STD_TYPES[kind].get(label)
                if label and std is None:
                    group += 1
                    lines.append(_fold("item%d.%s:%s" % (group, prop, _esc(value))))
                    lines.append(_fold("item%d.X-ABLabel:%s" % (group, _esc(label))))
                elif std:
                    lines.append(_fold("%s;TYPE=%s:%s" % (prop, std, _esc(value))))
                else:
                    lines.append(_fold("%s:%s" % (prop, _esc(value))))
        if c.get("birthday"):
            lines.append("BDAY:" + c["birthday"])
        lines.append(_fold("UID:" + vcard_uid(c["uid"])))
        lines.append("END:VCARD")
    return "".join(l + "\r\n" for l in lines)
