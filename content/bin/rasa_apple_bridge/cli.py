# -*- coding: utf-8 -*-
"""cli — `.claude/bin/apple-bridge`: read this Mac's Apple data into records, and
perform owner-approved Apple actions.

  apple-bridge doctor                    what this Mac allows, and the binary to grant
  apple-bridge sync messages|mail|calendar|contacts|all
  apple-bridge watch                     poll Messages continuously (launchd-friendly)
  apple-bridge request send MSG-nnnn     ask to send a rasa.module.messages draft
  apple-bridge request event ...         ask to create an event in an allowlisted calendar
  apple-bridge actions                   the action ledger
  apple-bridge approve ACT-nnnn          (owner, at a terminal) approve one action
  apple-bridge run ACT-nnnn              claim and perform an approved action, once
  apple-bridge cancel ACT-nnnn
  apple-bridge resolve ACT-nnnn --sent|--not-sent   (owner) settle an unknown outcome

The law is .claude/apple-bridge-rules.md.
"""
import argparse
import datetime as _dt
import json
import os
import platform
import sys
import tempfile
import time

from . import VERSION
from . import actions as A
from . import appledb
from . import config as C
from . import sink

STATE_ROWID = "messages.last_rowid"
STATE_THREADS = "messages.threads"          # THR id -> chat.db chat guid
STATE_MAIL = "mail.last_received"


class Refusal(Exception):
    pass


# ── output ────────────────────────────────────────────────────────────────
def _out(a, human, data):
    if getattr(a, "json", False):
        sys.stdout.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(human.rstrip("\n") + "\n")


def _root(a, bin_dir):
    if a.root:
        return os.path.abspath(a.root)
    # .claude/bin/apple-bridge -> the project is two levels up
    return os.path.dirname(os.path.dirname(os.path.abspath(bin_dir)))


def _require_macos(a):
    if platform.system() != "Darwin" and not os.environ.get("APPLE_BRIDGE_FIXTURES"):
        raise Refusal("apple-bridge runs on macOS only (this is %s)" % platform.system())


def _src(cfg, name):
    s = cfg["sources"][name]
    if not s["enabled"]:
        raise Refusal("the %s source is off; turn it on in apple-bridge/config.json "
                      "(sources.%s.enabled) — every source is off until the owner says so"
                      % (name, name))
    return s


# ── doctor ────────────────────────────────────────────────────────────────
def cmd_doctor(ctx, a):
    cfg = ctx["cfg"]
    exe = os.path.realpath(sys.executable)
    lines = ["apple-bridge %s" % VERSION,
             "macOS: %s" % (platform.mac_ver()[0] or "no (apple-bridge is macOS-only)"),
             "interpreter (grant Full Disk Access + Automation to THIS path): %s" % exe]
    data = {"version": VERSION, "macos": platform.mac_ver()[0] or None, "interpreter": exe,
            "sources": {}}
    checks = [("messages", lambda s: s["db"]),
              ("calendar", lambda s: s["db"]),
              ("contacts", lambda s: s["dir"]),
              ("mail", lambda s: s["root"])]
    for name, where in checks:
        s = cfg["sources"][name]
        p = os.path.expanduser(where(s))
        if not s["enabled"]:
            status = "off"
        else:
            status = _probe(name, p)
        data["sources"][name] = {"enabled": s["enabled"], "path": p, "status": status}
        lines.append("  %-9s %-4s %s  (%s)" % (name, "on" if s["enabled"] else "off", status, p))
    acts = cfg["actions"]
    lines.append("actions: messages_send=%s  mail_send_accounts=%d  calendar_write=%d"
                 % (acts["messages_send"], len(acts["mail_send_accounts"]),
                    len(acts["calendar_write"])))
    lines.append("Automation (Messages, Mail, Calendar) cannot be probed without acting; the "
                 "first approved action prompts for it, or fails not-sent (-1743).")
    data["actions"] = acts
    _out(a, "\n".join(lines), data)
    return 0


def _probe(name, p):
    try:
        if name == "contacts":
            from . import contacts_db
            n = len(contacts_db.read_contacts(p))
            return "readable (%d cards)" % n
        if name == "mail":
            from . import mail_db
            p = mail_db.find_envelope_index(p)
        con = appledb.open_ro(p)
        con.close()
        return "readable"
    except appledb.AccessDenied:
        return "NO ACCESS (Full Disk Access missing for the interpreter)"
    except appledb.Missing:
        return "not found"
    except Exception as exc:  # doctor reports, it does not fail
        return "error: %s" % exc


# ── sync ──────────────────────────────────────────────────────────────────
def _log_message(ctx, row):
    """One chat.db row -> `messages log`. Returns 'new', 'dupe' or raises."""
    root, state = ctx["root"], ctx["state"]
    args = ["log", "--kind", row["kind"], "--at", appledb.iso_ms(row["at_ms"]),
            "--external-id", "chatdb:%s" % row["guid"], "--stdin"]
    others = [h for h in row["participants"] if h]
    if row["is_from_me"]:
        args.append("--sent")
        for h in others:
            args += ["--to", h]
    else:
        sender = row["handle"] or (others[0] if len(others) == 1 else None)
        if not sender:
            return "skip"
        args += ["--from", sender]
        for h in others:
            if h != sender:
                args += ["--to", h]
    threads = state.get(STATE_THREADS, {})
    known = [t for t, g in threads.items() if g == row["chat_guid"]]
    if known:
        args += ["--thread", known[0]]
    elif row["is_group"] and row.get("chat_name"):
        args += ["--subject", row["chat_name"]]
    body = row["text"] or ""
    code, data, err = sink.run(root, "messages", args, stdin=body)
    if code != 0:
        if "is already" in err and "external id" in err:
            return "dupe"
        raise sink.SinkError("messages log refused %s: %s" % (row["guid"], err or data))
    thr = (data or {}).get("thread")
    if thr and row["chat_guid"] and thr not in threads:
        threads[thr] = row["chat_guid"]
        state.set(STATE_THREADS, threads)
    return "new"


def sync_messages(ctx, once=True, stop=None):
    from . import messages_db
    from . import watcher as W
    s = _src(ctx["cfg"], "messages")
    counts = {"new": 0, "dupe": 0, "skip": 0}

    def on_batch(rows):
        for r in rows:
            counts[_log_message(ctx, r)] += 1

    w_cfg = ctx["cfg"]["watch"]
    w = W.Watcher(lambda: appledb.open_ro(s["db"]), ctx["state"], on_batch,
                  interval=w_cfg["interval_seconds"], max_backoff=w_cfg["max_backoff_seconds"],
                  backlog_limit=w_cfg["backlog_limit"],
                  log=lambda m: sys.stderr.write("[apple-bridge] %s\n" % m))
    if once:
        status = w.tick()
        return dict(status, **counts)
    w.run(stop_event=stop)
    return counts


def sync_mail(ctx):
    from . import mail_db
    s = _src(ctx["cfg"], "mail")
    if not s["accounts"]:
        raise Refusal("sources.mail.accounts is empty: no account is read until one is "
                      "listed (fail closed). `apple-bridge mail-accounts` lists them.")
    con = appledb.open_ro(mail_db.find_envelope_index(s["root"]))
    since = ctx["state"].get(STATE_MAIL) or (time.time() - s["days_back"] * 86400)
    rows = mail_db.read_messages(con, os.path.expanduser(s["root"]), s["accounts"], since, 500,
                                 accounts_db=os.path.expanduser(s["accounts_db"]))
    if not rows:
        return {"imported": 0, "files": 0}
    with tempfile.TemporaryDirectory(prefix="apple-bridge-mail-") as tmp:
        paths = mail_db.export_eml(rows, tmp)
        if not paths:
            return {"imported": 0, "files": 0}
        code, data, err = sink.run(ctx["root"], "messages", ["import"] + paths)
    if code != 0:
        raise sink.SinkError("messages import refused: %s" % (err or data))
    newest = max(r["date_received_unix"] for r in rows)
    ctx["state"].set(STATE_MAIL, newest)
    return {"imported": (data or {}).get("imported"), "files": len(paths),
            "already_imported": (data or {}).get("already_imported")}


def sync_calendar(ctx):
    from . import calendar_db
    s = _src(ctx["cfg"], "calendar")
    con = appledb.open_ro(s["db"])
    now = time.time()
    events = calendar_db.read_events(con, now - s["days_back"] * 86400,
                                     now + s["days_ahead"] * 86400, s["calendars"] or None)
    if not events:
        return {"events": 0}
    with tempfile.TemporaryDirectory(prefix="apple-bridge-cal-") as tmp:
        p = os.path.join(tmp, "calendar.ics")
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(calendar_db.to_ics(events))
        code, data, err = sink.run(ctx["root"], "schedule", ["import", p, "--update"])
    if code != 0:
        raise sink.SinkError("schedule import refused: %s" % (err or data))
    return {"events": len(events), "result": data}


def sync_contacts(ctx):
    from . import contacts_db
    s = _src(ctx["cfg"], "contacts")
    cards = contacts_db.read_contacts(s["dir"])
    if not cards:
        return {"cards": 0}
    with tempfile.TemporaryDirectory(prefix="apple-bridge-ab-") as tmp:
        p = os.path.join(tmp, "contacts.vcf")
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(contacts_db.to_vcard(cards))
        code, data, err = sink.run(ctx["root"], "crm", ["import", p])
    if code != 0:
        raise sink.SinkError("crm import refused: %s" % (err or data))
    return {"cards": len(cards), "result": data}


SYNCS = {"messages": sync_messages, "mail": sync_mail, "calendar": sync_calendar,
         "contacts": sync_contacts}


def cmd_sync(ctx, a):
    _require_macos(a)
    names = list(SYNCS) if a.source == "all" else [a.source]
    results, failed = {}, False
    for n in names:
        if a.source == "all" and not ctx["cfg"]["sources"][n]["enabled"]:
            results[n] = {"skipped": "off"}
            continue
        try:
            results[n] = SYNCS[n](ctx)
        except (Refusal, sink.SinkError, appledb.AccessDenied, appledb.Missing) as exc:
            results[n] = {"error": str(exc)}
            failed = True
    human = "\n".join("%-9s %s" % (n, json.dumps(r, ensure_ascii=False)) for n, r in results.items())
    _out(a, human, results)
    return 1 if failed else 0


def cmd_watch(ctx, a):
    _require_macos(a)
    sync_messages(ctx, once=False)
    return 0


def cmd_mail_accounts(ctx, a):
    from . import mail_db
    s = ctx["cfg"]["sources"]["mail"]
    root = os.path.expanduser(s["root"])
    con = appledb.open_ro(mail_db.find_envelope_index(root))
    accts = mail_db.list_accounts(con, root, accounts_db=os.path.expanduser(s["accounts_db"]))
    _out(a, "\n".join("%s  %s" % (x.get("id"), x.get("label") or "") for x in accts), accts)
    return 0


# ── requests ──────────────────────────────────────────────────────────────
TEXT_KINDS = ("imessage", "sms", "mms", "rcs")


def _draft(ctx, msg_id):
    code, data, err = sink.run(ctx["root"], "messages", ["show", msg_id])
    if code != 0 or not data:
        raise Refusal("cannot read %s: %s" % (msg_id, err or "no such message"))
    fm = data.get("frontmatter") or {}
    if fm.get("status") != "draft":
        raise Refusal("%s is %s; only a draft is sent" % (msg_id, fm.get("status")))
    return data, fm


def _thread_title(ctx, thr):
    if not thr:
        return ""
    code, data, _ = sink.run(ctx["root"], "messages", ["show", thr])
    return (data or {}).get("title") or "" if code == 0 else ""


def _literal(addr, msg_id):
    if not isinstance(addr, str) or addr.startswith("CARD-"):
        raise Refusal("%s addresses %s; a send needs the literal address (redraft with it)"
                      % (msg_id, addr))
    return addr


def cmd_request_send(ctx, a):
    cfg = ctx["cfg"]
    data, fm = _draft(ctx, a.msg)
    kind = fm.get("kind")
    body = (data.get("body") or "").strip("\n")
    if not body:
        raise Refusal("%s has no body" % a.msg)
    to = [_literal(x, a.msg) for x in (fm.get("to") or [])]
    if kind in TEXT_KINDS:
        if not cfg["actions"]["messages_send"]:
            raise Refusal("actions.messages_send is false in apple-bridge/config.json")
        payload = {"msg_id": a.msg, "body": body, "to": to}
        guid = ctx["state"].get(STATE_THREADS, {}).get(data.get("thread"))
        if len(to) == 1:
            payload["handle"] = to[0]           # routes a 1:1 even if chat.db is unreadable
        if guid:
            payload["chat_guid"] = guid
        elif len(to) != 1:
            raise Refusal("%s is to %d people and its thread was never seen in Messages; a new "
                          "group cannot be started from here" % (a.msg, len(to)))
        kind_name = "message.send"
    elif kind == "email":
        from . import mail_send
        account = a.account
        if not account:
            raise Refusal("an email send names the Mail account to send from: --account "
                          "<address> (see `apple-bridge mail-accounts`)")
        try:
            mail_send.check_allowed(account, cfg["actions"]["mail_send_accounts"])
        except ValueError as exc:
            raise Refusal(str(exc))
        payload = {"msg_id": a.msg, "account": account, "from": fm.get("from"), "to": to,
                   "cc": [_literal(x, a.msg) for x in fm.get("cc") or []],
                   "bcc": [_literal(x, a.msg) for x in fm.get("bcc") or []],
                   "subject": a.subject or _thread_title(ctx, data.get("thread")), "body": body}
        try:
            mail_send.build_argv(payload)
        except ValueError as exc:
            raise Refusal("%s cannot be sent as it is: %s" % (a.msg, exc))
        kind_name = "mail.send"
    else:
        raise Refusal("%s is %s; apple-bridge sends texts and email only" % (a.msg, kind))
    return _request(ctx, a, kind_name, payload)


def cmd_request_event(ctx, a):
    from . import calendar_write
    try:
        calendar_write.check_allowed(a.calendar, ctx["cfg"]["actions"]["calendar_write"])
    except ValueError as exc:
        raise Refusal(str(exc))
    payload = {"calendar": a.calendar, "title": a.title, "start": a.start, "end": a.end,
               "all_day": bool(a.all_day), "location": a.location or "", "notes": a.notes or ""}
    if a.evt:
        payload["evt_id"] = a.evt
    return _request(ctx, a, "calendar.create", payload)


def _request(ctx, a, kind, payload):
    by = os.environ.get("RASA_ACTOR") or "unknown"
    act, dig = ctx["ledger"].request(kind, payload, by)
    _out(a, "%s requested (%s). The owner approves it at a terminal:\n"
            "  .claude/bin/apple-bridge approve %s" % (act, kind, act),
         {"action": act, "kind": kind, "digest": dig, "state": "requested"})
    return 0


# ── approve / run / cancel / resolve ──────────────────────────────────────
def _show_payload(p):
    keys = [k for k in ("kind", "msg_id", "account", "from", "to", "cc", "bcc", "handle",
                        "chat_guid", "subject", "calendar", "title", "start", "end", "all_day",
                        "location") if p.get(k) not in (None, "", [])]
    lines = ["  %-9s %s" % (k, p[k]) for k in keys]
    for k in ("body", "notes"):
        if p.get(k):
            lines.append("  %s:" % k)
            lines += ["    | " + ln for ln in p[k].splitlines() or [""]]
    return "\n".join(lines)


def cmd_approve(ctx, a):
    owner = A.require_owner_tty()
    led = ctx["ledger"]
    p = led.payload(a.act)
    dig = A.digest(p)
    sys.stdout.write("%s — exactly this will be performed:\n%s\n" % (a.act, _show_payload(p)))
    sys.stdout.write("Type %s to approve it (anything else declines): " % A.code_of(dig))
    sys.stdout.flush()
    typed = sys.stdin.readline().strip()
    led.approve(a.act, owner, typed)
    _out(a, "%s approved by %s. Perform it with: apple-bridge run %s" % (a.act, owner, a.act),
         {"action": a.act, "state": "approved", "by": owner})
    return 0


def _performer(ctx, kind):
    """(precheck, perform) for an action kind. precheck runs before the claim."""
    acts = ctx["cfg"]["actions"]
    if kind == "message.send":
        from . import send_messages
        s = ctx["cfg"]["sources"]["messages"]

        def precheck(p):
            if not acts["messages_send"]:
                raise ValueError("actions.messages_send is false")
            if not (p.get("body") and (p.get("chat_guid") or p.get("handle"))):
                raise ValueError("a text send needs a body and a chat or a handle")

        def perform(p):
            return send_messages.perform(p, con_factory=lambda: appledb.open_ro(s["db"]))
        return precheck, perform
    if kind == "mail.send":
        from . import mail_send

        def precheck(p):
            mail_send.check_allowed(p["account"], acts["mail_send_accounts"])
            mail_send.build_argv(p)

        def perform(p):
            return mail_send.perform(p, allowlist=acts["mail_send_accounts"])
        return precheck, perform
    if kind == "calendar.create":
        from . import calendar_write

        def precheck(p):
            calendar_write.check_allowed(p["calendar"], acts["calendar_write"])

        def perform(p):
            return calendar_write.perform(p, allowlist=acts["calendar_write"])
        return precheck, perform
    raise Refusal("unknown action kind %s" % kind)


def cmd_run(ctx, a):
    _require_macos(a)
    led = ctx["ledger"]
    p = led.payload(a.act)
    precheck, perform = ctx.get("performer", _performer)(ctx, p["kind"])
    by = os.environ.get("RASA_ACTOR") or "unknown"
    status, detail = led.execute(a.act, by, perform, precheck=precheck)
    data = {"action": a.act, "state": status, "detail": detail}
    if status == "sent" and p.get("msg_id"):
        code, _, err = sink.run(ctx["root"], "messages", ["mark-sent", p["msg_id"],
                                                          "--note", "sent by apple-bridge %s"
                                                          % a.act])
        data["recorded"] = code == 0
        if code != 0:
            data["record_error"] = err
    human = "%s %s%s" % (a.act, status, (": " + detail) if detail else "")
    if status == "unknown":
        human += ("\nThe outcome is UNKNOWN: it may have gone out. It will never be sent again. "
                  "Check the app, then: apple-bridge resolve %s --sent | --not-sent" % a.act)
    _out(a, human, data)
    return 0 if status == "sent" else 1


def cmd_cancel(ctx, a):
    ctx["ledger"].cancel(a.act, os.environ.get("RASA_ACTOR") or "unknown", a.note or "")
    _out(a, "%s cancelled" % a.act, {"action": a.act, "state": "cancelled"})
    return 0


def cmd_resolve(ctx, a):
    owner = A.require_owner_tty()
    ctx["ledger"].resolve(a.act, owner, a.sent, a.note or "")
    st = "resolved-sent" if a.sent else "resolved-not-sent"
    _out(a, "%s %s" % (a.act, st), {"action": a.act, "state": st})
    return 0


def cmd_actions(ctx, a):
    rows = ctx["ledger"].list()
    human = "\n".join("%s  %-15s %-17s %s  code %s" % (r["action"], r["kind"], r["state"],
                                                      r["at"], r["code"]) for r in rows)
    _out(a, human or "no actions", rows)
    return 0


# ── main ──────────────────────────────────────────────────────────────────
def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", help="project root (default: the project that owns this tool)")
    common.add_argument("--json", action="store_true", help="machine-readable output")
    ap = argparse.ArgumentParser(prog="apple-bridge", description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", action="version", version="apple-bridge %s" % VERSION)
    sub = ap.add_subparsers(dest="verb", required=True)
    sub.add_parser("doctor", parents=[common], help="what this Mac allows; the binary to grant")
    p = sub.add_parser("sync", parents=[common], help="read one source (or all) into records")
    p.add_argument("source", choices=list(SYNCS) + ["all"])
    sub.add_parser("watch", parents=[common], help="poll Messages until stopped")
    sub.add_parser("mail-accounts", parents=[common], help="list Mail's accounts (for the allowlists)")
    rq = sub.add_parser("request", help="ask for a send or a write (the owner approves)")
    rs = rq.add_subparsers(dest="what", required=True)
    p = rs.add_parser("send", parents=[common], help="send a rasa.module.messages draft")
    p.add_argument("msg", metavar="MSG-nnnn")
    p.add_argument("--account", help="email: the Mail account (address) to send from")
    p.add_argument("--subject", help="email: the subject (default: the thread title)")
    p = rs.add_parser("event", parents=[common], help="create an event in an allowlisted calendar")
    p.add_argument("--calendar", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--start", required=True, help="ISO date or datetime")
    p.add_argument("--end", required=True, help="ISO date or datetime")
    p.add_argument("--all-day", action="store_true")
    p.add_argument("--location")
    p.add_argument("--notes")
    p.add_argument("--evt", metavar="EVT-nnnn", help="the rasa.module.schedule event it mirrors")
    for verb, h in (("approve", "(owner, at a terminal) approve an action"),
                    ("run", "claim and perform an approved action, once"),
                    ("cancel", "cancel a requested or approved action")):
        p = sub.add_parser(verb, parents=[common], help=h)
        p.add_argument("act", metavar="ACT-nnnn")
        if verb == "cancel":
            p.add_argument("--note")
    p = sub.add_parser("resolve", parents=[common], help="(owner) settle an unknown outcome")
    p.add_argument("act", metavar="ACT-nnnn")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--sent", dest="sent", action="store_true")
    g.add_argument("--not-sent", dest="sent", action="store_false")
    p.add_argument("--note")
    sub.add_parser("actions", parents=[common], help="list actions and their states")
    return ap


VERBS = {"doctor": cmd_doctor, "sync": cmd_sync, "watch": cmd_watch,
         "mail-accounts": cmd_mail_accounts, "approve": cmd_approve, "run": cmd_run,
         "cancel": cmd_cancel, "resolve": cmd_resolve, "actions": cmd_actions}


def main(argv=None, bin_dir=None, extra=None):
    a = build_parser().parse_args(argv)
    root = _root(a, bin_dir or os.path.dirname(os.path.abspath(sys.argv[0])))
    try:
        ctx = {"root": root, "cfg": C.load(root), "state": C.State(root),
               "ledger": A.Ledger(root)}
        ctx.update(extra or {})
        if a.verb == "request":
            fn = cmd_request_send if a.what == "send" else cmd_request_event
        else:
            fn = VERBS[a.verb]
        return fn(ctx, a)
    except (Refusal, A.Refusal, C.ConfigError, sink.SinkError, appledb.AccessDenied,
            appledb.Missing) as exc:
        sys.stderr.write("apple-bridge: %s\n" % exc)
        return 2
    except KeyboardInterrupt:
        return 130
