# -*- coding: utf-8 -*-
"""applescript — the only place this module starts a process (osascript).

ARGV ONLY. Every value that reaches an Apple app — a recipient, a body, a
subject, a chat id, a calendar name — is passed as an argument to `on run
argv`, never spliced into script text. There is no escaping to get wrong:
a quote, a backslash, a newline or a lone CR in a body arrives exactly as
written (invariant AB-06; tests feed the scripts hostile strings).

Outcomes, which decide whether anything may be tried again:
  * Sent      osascript exited 0
  * NotSent   osascript failed in a way that proves nothing went out
              (the app refused before acting: Automation denied, the
              service does not exist on this Mac)
  * Unknown   anything else, and always a timeout. Never retried.
"""
import os
import re
import subprocess

DEFAULT_TIMEOUT = 30.0
OSASCRIPT = "/usr/bin/osascript"

# Errors raised before the app does anything. Each is matched on stderr.
#   -1743  errAEEventNotPermitted: Automation not granted for this binary
#   -1728  errAENoSuchObject: a lookup (service, buddy, chat id, calendar)
#          failed, so the send/make command never ran
#   -600   the application is not running and could not be launched
_PREFLIGHT = [
    re.compile(r"\(-1743\)"),
    re.compile(r"Not authori[sz]ed to send Apple events"),
    re.compile(r"Can.t get (?:1st )?service"),
    re.compile(r"\(-1728\)"),
    re.compile(r"\(-600\)"),
]


class Outcome(object):
    SENT = "sent"
    NOT_SENT = "not-sent"
    UNKNOWN = "unknown"

    def __init__(self, status, detail=""):
        self.status = status
        self.detail = detail

    def __repr__(self):
        return "Outcome(%s, %r)" % (self.status, self.detail)


def run(script, argv, timeout=None, runner=None):
    """Run `script` (an `on run argv` handler) with argv. Returns an Outcome.

    `runner` replaces subprocess.run in tests; it receives the same args.
    """
    if "on run argv" not in script:
        raise ValueError("an apple-bridge script must take its values from argv")
    timeout = timeout or float(os.environ.get("APPLE_BRIDGE_SEND_TIMEOUT", DEFAULT_TIMEOUT))
    cmd = [OSASCRIPT, "-"] + [str(a) for a in argv]
    run_ = runner or subprocess.run
    try:
        cp = run_(cmd, input=script, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Outcome(Outcome.UNKNOWN, "osascript did not finish in %ss; it may have been "
                       "sent (never retried)" % timeout)
    except OSError as exc:
        return Outcome(Outcome.NOT_SENT, "osascript could not start: %s" % exc)
    if cp.returncode == 0:
        return Outcome(Outcome.SENT, (cp.stdout or "").strip())
    err = (cp.stderr or "").strip()
    if is_preflight(err):
        return Outcome(Outcome.NOT_SENT, err.splitlines()[0] if err else "refused")
    return Outcome(Outcome.UNKNOWN, err.splitlines()[0] if err else "exit %d" % cp.returncode)


def is_preflight(stderr):
    return any(p.search(stderr or "") for p in _PREFLIGHT)
