# -*- coding: utf-8 -*-
"""mail_db — Mail.app's Envelope Index, read-only, in place.

All SQL against Mail's database lives here. Message BODIES are not in the
index: emlx.py reads those from the .emlx files, and export_eml() writes them
out as .eml files for `messages import`.

Layout (Mail "V10", macOS 26; table and column names are Apple's):
  <root>/V10/MailData/Envelope Index   WAL mode: opened in place through
                                       appledb.open_ro, never copied (a copy
                                       would miss what is still in the WAL)
  <root>/V10/<account uuid>/<Mailbox>.mbox/<store uuid>/Data/<d>/<d>/Messages/<ROWID>.emlx
messages(sender -> addresses, subject -> subjects, mailbox -> mailboxes.url,
date_received in Unix seconds, deleted, read, flagged). A mailbox url is
`imap://<account uuid>/INBOX`; older Mail puts the address in the url
(`imap://user%40host@host/...`).

An account's email address is NOT in this database. It comes from
Accounts4.sqlite (ZIDENTIFIER = the uuid, ZUSERNAME = the address), read
here too, also through appledb.open_ro. Mail's account is often an IMAP child
of a Google account: the child has no ZUSERNAME and the address is on its
PARENT. Reading the child alone resolved no account at all on a real Mac,
and the reader returned no mail, so the parent join is load-bearing.

FAIL CLOSED. The allowlist (sources.mail.accounts) names the accounts that
may be read, by address or by account uuid. An empty allowlist reads nothing.
A mailbox whose account cannot be determined (Accounts database unreadable,
uuid not in it, url unparsable) is excluded, never included by default.
An account named by its uuid in the allowlist needs no address lookup.
Trash, deleted-messages, junk, spam and bin mailboxes are skipped, and so are
rows flagged deleted.

The schema is Apple's and changes between Mail versions: a missing table or
column raises MailUnavailable, so the caller says so instead of reporting
"no mail".
"""
import os
import re
import sqlite3
from urllib.parse import unquote

from . import appledb, emlx

ACCOUNTS_DB = "~/Library/Accounts/Accounts4.sqlite"
EXCLUDED_BOXES = re.compile(r"(^|/)(trash|deleted messages|junk|spam|bin)(/|$)", re.I)
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://([^/]*)/(.*)$", re.I)


class MailUnavailable(Exception):
    """Mail's data is missing or not shaped as expected (not the same as no mail)."""


# ── locating ───────────────────────────────────────────────────────────────

def version_root(mail_root):
    """The folder that holds MailData/ and the account folders.

    `mail_root` is normally ~/Library/Mail, which holds V<n> folders; the
    newest wins. A folder that already contains MailData/ is used as is.
    """
    mail_root = os.path.expanduser(mail_root)
    if os.path.isdir(os.path.join(mail_root, "MailData")):
        return mail_root
    try:
        versions = [d for d in os.listdir(mail_root) if re.fullmatch(r"V\d+", d)]
    except OSError:
        raise MailUnavailable("no Mail folder at %s (is Mail set up on this Mac, and does "
                              "this process have Full Disk Access?)" % mail_root)
    if not versions:
        raise MailUnavailable("no V<n> folder under %s" % mail_root)
    versions.sort(key=lambda d: int(d[1:]))
    return os.path.join(mail_root, versions[-1])


def find_envelope_index(mail_root):
    p = os.path.join(version_root(mail_root), "MailData", "Envelope Index")
    if not os.path.exists(p):
        raise MailUnavailable("Mail's Envelope Index was not found at %s" % p)
    return p


def open_index(mail_root):
    return appledb.open_ro(find_envelope_index(mail_root))


# ── urls and accounts ──────────────────────────────────────────────────────

def mailbox_path(url):
    """`imap://<uuid>/INBOX` -> `INBOX` (percent-decoded)."""
    m = _URL.match(url or "")
    return unquote(m.group(2)) if m else ""


def account_key(url):
    """`imap://<uuid>/INBOX` -> `<uuid>`; `imap://user%40host@host/..` -> `user@host`."""
    m = _URL.match(url or "")
    host = m.group(1) if m else ""
    at = host.rfind("@")
    return unquote(host[:at] if at >= 0 else host)


def account_addresses(accounts_db=None):
    """{account uuid (lower) -> lower-case address} from Accounts4.sqlite.

    Any failure to read returns {}: no uuid resolves, so no account is
    allowed. That is the fail-closed direction.
    """
    out = {}
    try:
        con = appledb.open_ro(accounts_db or ACCOUNTS_DB)
    except (appledb.Missing, appledb.AccessDenied, sqlite3.Error):
        return out
    try:
        rows = con.execute(
            "SELECT a.ZIDENTIFIER AS id, COALESCE(a.ZUSERNAME, p.ZUSERNAME) AS user "
            "FROM ZACCOUNT a LEFT JOIN ZACCOUNT p ON p.Z_PK = a.ZPARENTACCOUNT "
            "WHERE a.ZIDENTIFIER IS NOT NULL "
            "AND COALESCE(a.ZUSERNAME, p.ZUSERNAME) IS NOT NULL").fetchall()
        for r in rows:
            out[str(r["id"]).lower()] = str(r["user"]).lower()
    except sqlite3.Error:
        return {}
    finally:
        con.close()
    return out


def _mailboxes(con):
    try:
        return [(int(r["id"]), r["url"] or "") for r in
                con.execute("SELECT ROWID AS id, url FROM mailboxes")]
    except sqlite3.OperationalError as exc:
        raise MailUnavailable("Mail's Envelope Index did not have the expected tables "
                              "(a Mail update changed it?): %s" % exc)


def list_accounts(con, mail_root, accounts_db=None):
    """Every account that has a mailbox in the index, allowed or not.

    Returns [{id, address, label, mailboxes}]. `id` is the account uuid (or
    the address for an old-style url); `address` is the resolved address or
    None; `label` is the address when known, else the id. Listing is for the
    owner choosing what to put in the allowlist, so it reads no messages.
    """
    addrs = account_addresses(accounts_db)
    seen = {}
    for _rowid, url in _mailboxes(con):
        key = account_key(url)
        if not key:
            continue
        entry = seen.setdefault(key.lower(), {"id": key, "address": None, "mailboxes": 0})
        entry["mailboxes"] += 1
        entry["address"] = key.lower() if "@" in key else addrs.get(key.lower())
    out = []
    for entry in seen.values():
        entry["label"] = entry["address"] or entry["id"]
        out.append(entry)
    out.sort(key=lambda e: e["label"])
    return out


def _allowed_boxes(con, allowlist, accounts_db):
    want = {a.strip().lower() for a in (allowlist or []) if isinstance(a, str) and a.strip()}
    if not want:
        return {}
    addrs = account_addresses(accounts_db)
    out = {}
    for rowid, url in _mailboxes(con):
        key = account_key(url)
        if not key:
            continue
        address = key.lower() if "@" in key else addrs.get(key.lower())
        # allowed by address, or by naming the account uuid itself
        if not ((address and address in want) or key.lower() in want):
            continue
        if EXCLUDED_BOXES.search(mailbox_path(url)):
            continue
        out[rowid] = {"url": url, "account": address or key.lower(), "key": key}
    return out


# ── reading ────────────────────────────────────────────────────────────────

def read_messages(con, mail_root, accounts_allowlist, since_unix=None, limit=200,
                  accounts_db=None):
    """Header rows of allowed accounts' messages, newest first.

    Each row: rowid, account (address), mailbox, message_id, subject, sender,
    date_received_unix, read, flagged, partial, emlx_path (None when the file
    is not on disk: not downloaded, or the index is stale). message_id is
    taken from the .emlx headers (the index stores it as an opaque id), so it
    is None exactly when emlx_path is None.
    """
    boxes = _allowed_boxes(con, accounts_allowlist, accounts_db)
    if not boxes:
        return []
    ids = sorted(boxes)
    where = ["m.deleted = 0", "m.mailbox IN (%s)" % ",".join("?" * len(ids))]
    params = list(ids)
    if since_unix is not None:
        where.append("m.date_received >= ?")
        params.append(int(since_unix))
    params.append(max(1, min(int(limit), 5000)))
    try:
        rows = con.execute(
            "SELECT m.ROWID AS id, a.address AS address, a.comment AS comment, "
            "m.subject_prefix AS prefix, s.subject AS subject, m.date_received AS date, "
            "m.mailbox AS mailbox, m.read AS read, m.flagged AS flagged "
            "FROM messages m "
            "LEFT JOIN addresses a ON a.ROWID = m.sender "
            "LEFT JOIN subjects s ON s.ROWID = m.subject "
            "WHERE " + " AND ".join(where) + " ORDER BY m.date_received DESC, m.ROWID DESC LIMIT ?",
            params).fetchall()
    except sqlite3.OperationalError as exc:
        raise MailUnavailable("Mail's Envelope Index did not have the expected tables "
                              "(a Mail update changed it?): %s" % exc)
    root = version_root(mail_root)
    out = []
    for r in rows:
        box = boxes.get(r["mailbox"])
        if box is None:
            continue  # cannot happen (the WHERE limits it); never include on doubt
        mailbox = mailbox_path(box["url"])
        path = _find(root, box["key"], mailbox, r["id"])
        mid = None
        if path:
            try:
                mid = emlx.message_id(emlx.read_rfc822(path))
            except (OSError, emlx.EmlxError):
                path = None
        out.append({
            "rowid": r["id"],
            "account": box["account"],
            "mailbox": mailbox,
            "message_id": mid,
            "subject": "%s%s" % (r["prefix"] or "", r["subject"] or ""),
            "sender": r["address"] or "",
            "sender_name": r["comment"] or "",
            "date_received_unix": r["date"] or 0,
            "read": r["read"] == 1,
            "flagged": r["flagged"] == 1,
            "partial": bool(path) and emlx.is_partial(path),
            "emlx_path": path,
        })
    return out


def _find(root, account_key_, mailbox, rowid):
    """The account folder is named by the account uuid; match case-insensitively."""
    try:
        hit = next((d for d in os.listdir(root) if d.lower() == account_key_.lower()), None)
    except OSError:
        return None
    if not hit:
        return None
    return emlx.find_emlx(os.path.join(root, hit), mailbox, rowid)


def export_eml(rows, out_dir, skipped=None):
    """Write each row's message as `mail-<rowid>.eml`: the .emlx body, byte for byte.

    Rows without an emlx_path, or whose file no longer reads, are left out
    (and appended to `skipped` as (rowid, why) when a list is given).
    Returns the written paths, ready for `messages import FILE.eml ...`.
    """
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for r in rows:
        path = r.get("emlx_path")
        if not path:
            if skipped is not None:
                skipped.append((r.get("rowid"), "no .emlx on disk"))
            continue
        try:
            data = emlx.read_rfc822(path)
        except (OSError, emlx.EmlxError) as exc:
            if skipped is not None:
                skipped.append((r.get("rowid"), str(exc)))
            continue
        dest = os.path.join(out_dir, "mail-%d.eml" % int(r["rowid"]))
        with open(dest, "wb") as fh:
            fh.write(data)
        written.append(dest)
    return written
