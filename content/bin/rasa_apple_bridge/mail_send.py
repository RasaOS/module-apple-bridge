# -*- coding: utf-8 -*-
"""mail_send — send one email through Mail.app (AppleScript).

Only ever called for an action the owner approved (actions.py); nothing here
decides to send. Every value reaches the script as an argv item of
`on run argv`, never spliced into the script text, so a subject or body
cannot break out of it. Recipients and the from-account are also checked in
code (one plain address each, no control characters), and a subject is one
line. Mail.app has to be signed in to the account; the first send from a
machine asks for Automation permission for Mail (a separate grant from
Messages), which is what a timeout usually means. A send that does not return
is Outcome.UNKNOWN and is never retried (applescript.run).

FAIL CLOSED: the sending account must be in actions.mail_send_accounts; an
empty list refuses every send, and perform() refuses when it is not handed
the list at all.

argv layout (documented because the script indexes it):
  1 sender  2 subject  3 body  4 N(to)  5 N(cc)  6 N(bcc)  then the to
  addresses, the cc addresses, the bcc addresses, in that order.
"""
import re

from . import applescript

ADDRESS = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$")
MAX_RECIPIENTS = 100

SEND_SCRIPT = """
on run argv
  set theSender to item 1 of argv
  set theSubject to item 2 of argv
  set theBody to item 3 of argv
  set nTo to (item 4 of argv) as integer
  set nCc to (item 5 of argv) as integer
  set nBcc to (item 6 of argv) as integer
  tell application "Mail"
    set msg to make new outgoing message with properties {subject:theSubject, content:theBody, visible:false, sender:theSender}
    set idx to 6
    repeat nTo times
      set idx to idx + 1
      set theAddress to item idx of argv
      tell msg to make new to recipient at end of to recipients with properties {address:theAddress}
    end repeat
    repeat nCc times
      set idx to idx + 1
      set theAddress to item idx of argv
      tell msg to make new cc recipient at end of cc recipients with properties {address:theAddress}
    end repeat
    repeat nBcc times
      set idx to idx + 1
      set theAddress to item idx of argv
      tell msg to make new bcc recipient at end of bcc recipients with properties {address:theAddress}
    end repeat
    send msg
  end tell
end run
""".strip()


def clean_address(value, what):
    """One plain address: no name part, no list, no control characters."""
    a = value.strip() if isinstance(value, str) else ""
    if len(a) > 254 or not ADDRESS.fullmatch(a):
        raise ValueError("%s is not a single plain email address" % what)
    return a


def clean_subject(value):
    s = value.strip() if isinstance(value, str) else ""
    if not s:
        raise ValueError("the subject is empty")
    if re.search(r"[\x00-\x1f\x7f  ]", s) or len(s) > 300:
        raise ValueError("the subject must be one line of at most 300 characters")
    return s


def check_allowed(account, allowlist):
    """Raise ValueError unless `account` is in the allowlist. Empty refuses everything."""
    want = {a.strip().lower() for a in (allowlist or []) if isinstance(a, str) and a.strip()}
    if not want:
        raise ValueError("no mail account is allowed to send (actions.mail_send_accounts is empty)")
    a = account.strip().lower() if isinstance(account, str) else ""
    if not a or a not in want:
        raise ValueError("mail account %r is not in actions.mail_send_accounts" % (account,))
    return a


def _recipients(value, what, required):
    if value is None:
        value = []
    if isinstance(value, str):
        raise ValueError("%s must be a list of addresses" % what)
    out = [clean_address(v, "a %s recipient" % what) for v in value]
    if required and not out:
        raise ValueError("there is no %s recipient" % what)
    return out


def build_argv(payload):
    """The osascript arguments (after the script) for a payload; ValueError if not one plain send."""
    account = clean_address(payload.get("account"), "the account")
    sender = clean_address(payload.get("from") or account, "the from-address")
    to = _recipients(payload.get("to"), "to", True)
    cc = _recipients(payload.get("cc"), "cc", False)
    bcc = _recipients(payload.get("bcc"), "bcc", False)
    if len(to) + len(cc) + len(bcc) > MAX_RECIPIENTS:
        raise ValueError("more than %d recipients" % MAX_RECIPIENTS)
    body = payload.get("body")
    body = body if isinstance(body, str) else ""
    if not body.strip():
        raise ValueError("the body is empty")
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    return [sender, clean_subject(payload.get("subject")), body,
            str(len(to)), str(len(cc)), str(len(bcc))] + to + cc + bcc


def perform(payload, runner=None, allowlist=None):
    """Hand one mail to Mail.app. Returns an applescript.Outcome.

    `allowlist` is actions.mail_send_accounts. Both the account and the
    from-address must be on it. Not passing it refuses (ValueError): there is
    no default that sends.
    """
    if allowlist is None:
        raise ValueError("perform() needs the mail_send_accounts allowlist; refusing to send")
    check_allowed(clean_address(payload.get("account"), "the account"), allowlist)
    argv = build_argv(payload)
    check_allowed(argv[0], allowlist)
    return applescript.run(SEND_SCRIPT, argv, runner=runner)
