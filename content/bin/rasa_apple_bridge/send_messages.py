# -*- coding: utf-8 -*-
"""send_messages — send one message through Messages.app by AppleScript.

Requires Messages.app signed in and Automation permission for the binary that
runs this. The caller (actions.py) owns approval; this module only sends.

Addressing: Apple identifies a 1:1 chat by the recipient handle and a group by
`chat.guid`. So a group is sent with `chat id <guid>` (never to one member:
that would land in the member's private thread), and a 1:1 with
`buddy <handle> of <service>`.

NO STRING BUILDING: the body, handle, service name and chat guid all travel as
argv to an `on run argv` handler (see applescript.py). There is no escaping
function to get wrong, so quotes, backslashes, CRLF, a lone CR and U+2028 in a
body arrive exactly as written.

Service selection: with no override, the service is whatever this handle's
newest message used (chat.db). An Android contact is reached on RCS or SMS, not
as a failing iMessage. If chat.db cannot be read the send must still go out
rather than fail on the lookup, so the default is iMessage.

RCS -> SMS fallback has exactly one trigger: the RCS attempt returned
NOT-SENT and the error is the service lookup failing (this Mac has no RCS
service), which happens before anything is sent, so SMS is safe to try. It is
never done after an UNKNOWN outcome, and a timeout is always UNKNOWN: the
message may already have gone out, and sending again would deliver it twice.
It is also never done when the caller chose the service explicitly.
"""
import re
import sqlite3
import types

from rasa_apple_bridge import appledb, applescript, messages_db

DEFAULT_DB = "~/Library/Messages/chat.db"
SERVICES = ("iMessage", "SMS", "RCS")

# `service type` is an enumerator (iMessage / SMS / RCS), not text, so it cannot
# be set from an argv string directly. An if/else over the three literal
# enumerators, chosen by comparing argv text to a fixed word, keeps every user
# value in argv while using the exact `1st service whose service type = RCS`
# form that works against Messages. Anything that is not RCS or SMS selects
# iMessage; perform() validates the name before it gets here.
BUDDY_SCRIPT = """on run argv
  set serviceName to item 1 of argv
  set theHandle to item 2 of argv
  set theBody to item 3 of argv
  tell application "Messages"
    if serviceName is "RCS" then
      set targetService to 1st service whose service type = RCS
    else if serviceName is "SMS" then
      set targetService to 1st service whose service type = SMS
    else
      set targetService to 1st service whose service type = iMessage
    end if
    set targetBuddy to buddy theHandle of targetService
    send theBody to targetBuddy
  end tell
end run
"""

# `chat id` is looked up across all services, so no service is chosen here.
CHAT_SCRIPT = """on run argv
  set theGuid to item 1 of argv
  set theBody to item 2 of argv
  tell application "Messages"
    set targetChat to a reference to chat id theGuid
    send theBody to targetChat
  end tell
end run
"""

scripts = types.SimpleNamespace(BUDDY_SCRIPT=BUDDY_SCRIPT, CHAT_SCRIPT=CHAT_SCRIPT)

_RCS_LOOKUP_FAILED = re.compile(r"Can.t get (?:1st )?service.*RCS")


def _default_con():
    return appledb.open_ro(DEFAULT_DB)


def _lookup(con_factory, chat_guid, handle):
    """(is_group, handle, detected_service) from chat.db; tolerant of it being unreadable."""
    target = None
    detected = None
    try:
        con = (con_factory or _default_con)()
    except Exception:  # noqa: BLE001 - an unreadable chat.db must not block a send
        con = None
    if con is not None:
        try:
            if chat_guid:
                target = messages_db.chat_target(con, chat_guid)
            who = (target or {}).get("handle") or handle
            if who and not (target or {}).get("is_group"):
                detected = messages_db.service_for_handle(con, who)
        except sqlite3.Error:
            pass
        finally:
            close = getattr(con, "close", None)
            if close:
                close()
    if target is not None:
        return target["is_group"], target["handle"] or handle, detected
    # Not in chat.db (or unreadable): fall back to the guid's own form.
    is_group = bool(chat_guid) and messages_db.chat_is_group(None, chat_guid, 0)
    return is_group, handle, detected


def perform(payload, con_factory=None, runner=None):
    """Send payload {chat_guid?, handle?, body, service?}. Returns applescript.Outcome."""
    body = payload.get("body")
    if not isinstance(body, str) or not body:
        return applescript.Outcome(applescript.Outcome.NOT_SENT, "empty body")
    override = payload.get("service")
    if override is not None and override not in SERVICES:
        return applescript.Outcome(applescript.Outcome.NOT_SENT,
                                   "unknown service %r (expected one of %s)"
                                   % (override, ", ".join(SERVICES)))
    chat_guid = payload.get("chat_guid")
    is_group, who, detected = _lookup(con_factory, chat_guid, payload.get("handle"))
    if is_group:
        return applescript.run(CHAT_SCRIPT, [chat_guid, body], runner=runner)
    if not who:
        return applescript.Outcome(applescript.Outcome.NOT_SENT,
                                   "no recipient: give a handle or a known chat_guid")
    service = override or detected or "iMessage"
    out = applescript.run(BUDDY_SCRIPT, [service, who, body], runner=runner)
    if (service == "RCS" and override is None and out.status == applescript.Outcome.NOT_SENT
            and _RCS_LOOKUP_FAILED.search(out.detail or "")):
        return applescript.run(BUDDY_SCRIPT, ["SMS", who, body], runner=runner)
    return out
