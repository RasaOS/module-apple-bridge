# -*- coding: utf-8 -*-
"""actions — every send and every write to an Apple app goes through here.

An action is requested (by anyone, the assistant included), approved by the
owner, CLAIMED, and only then performed. The ledger is append-only:

  apple-bridge/actions.tsv          one line per event, fsynced
  apple-bridge/actions/ACT-nnnn.json the exact payload, frozen at request

Lifecycle (the last event of an action is its state):

  requested -> approved -> claimed -> sent | not-sent | unknown
  requested | approved -> cancelled
  claimed | unknown -> resolved-sent | resolved-not-sent   (owner only)

The rules this file enforces (invariants AB-02..AB-05):
  AB-02  approval is the owner's: it needs an interactive terminal and the
         action's code typed back. A shell an assistant drives is not a TTY.
  AB-03  approval binds the payload: the approved digest must equal the
         digest of the payload file at execute time, or nothing is sent.
  AB-04  claim before send: `claimed` is on disk (fsync) before osascript
         starts, under an exclusive lock, so two runs cannot both send.
  AB-05  never resent: an action that reached `claimed` is never performed
         again. A timeout, a crash between claim and outcome, or an
         unrecognised error is `unknown`, and only the owner can say what
         happened (resolve). A new attempt is a new action, approved anew.

A host with its own approval surface (a phone app, a kernel) may call
approve() from its own code path; that is the host's decision, made in code,
not something typed into a shell.
"""
import contextlib
import datetime as _dt
import fcntl
import getpass
import hashlib
import json
import os
import re
import sys

HEADER = "at\taction\tevent\tby\tdigest\tdetail\n"
RX_ACT = re.compile(r"^ACT-\d{4,}$")
TERMINAL = ("sent", "not-sent", "cancelled", "resolved-sent", "resolved-not-sent")
KINDS = ("message.send", "mail.send", "calendar.create")


class Refusal(Exception):
    pass


def digest(payload):
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def code_of(dig):
    """The short code the owner types back to approve: 6 hex characters."""
    return dig[:6]


def _now():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(text):
    return " ".join(str(text or "").split())[:300]


class Ledger(object):
    def __init__(self, root):
        self.dir = os.path.join(root, "apple-bridge")
        self.path = os.path.join(self.dir, "actions.tsv")
        self.payloads = os.path.join(self.dir, "actions")

    # ── storage ────────────────────────────────────────────────────────────
    @contextlib.contextmanager
    def locked(self):
        os.makedirs(self.payloads, exist_ok=True)
        fd = os.open(os.path.join(self.dir, ".actions.lock"), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def rows(self):
        if not os.path.exists(self.path):
            return []
        out = []
        with open(self.path, encoding="utf-8") as fh:
            for i, line in enumerate(fh):
                if i == 0 and line.startswith("at\t"):
                    continue
                parts = line.rstrip("\n").split("\t")
                if len(parts) != 6:
                    raise Refusal("%s line %d is malformed; the ledger is append-only, "
                                  "do not edit it by hand" % (self.path, i + 1))
                out.append(dict(zip(("at", "action", "event", "by", "digest", "detail"), parts)))
        return out

    def _append(self, act, event, by, dig, detail=""):
        new = not os.path.exists(self.path)
        with open(self.path, "a", encoding="utf-8") as fh:
            if new:
                fh.write(HEADER)
            fh.write("\t".join((_now(), act, event, _clean(by), dig, _clean(detail))) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def states(self):
        st = {}
        for r in self.rows():
            st.setdefault(r["action"], []).append(r)
        return st

    def history(self, act):
        h = self.states().get(act)
        if not h:
            raise Refusal("no action %s" % act)
        return h

    def state(self, act):
        return self.history(act)[-1]["event"]

    def payload(self, act):
        p = os.path.join(self.payloads, act + ".json")
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)

    def _mint(self):
        n = 0
        for a in self.states():
            n = max(n, int(a.split("-")[1]))
        return "ACT-%04d" % (n + 1)

    # ── verbs ──────────────────────────────────────────────────────────────
    def request(self, kind, payload, by):
        if kind not in KINDS:
            raise Refusal("unknown action kind %s" % kind)
        payload = dict(payload, kind=kind)
        dig = digest(payload)
        with self.locked():
            act = self._mint()
            p = os.path.join(self.payloads, act + ".json")
            with open(p, "x", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, sort_keys=True, ensure_ascii=False)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._append(act, "requested", by, dig, kind)
        return act, dig

    def approve(self, act, approver, typed_code):
        with self.locked():
            st = self.state(act)
            if st != "requested":
                raise Refusal("%s is %s; only a requested action can be approved" % (act, st))
            dig = digest(self.payload(act))
            if dig != self.history(act)[0]["digest"]:
                raise Refusal("%s: the payload changed after it was requested; cancel it and "
                              "request again" % act)
            if typed_code != code_of(dig):
                raise Refusal("the code does not match %s; nothing approved" % act)
            self._append(act, "approved", approver, dig)
        return dig

    def cancel(self, act, by, note=""):
        with self.locked():
            st = self.state(act)
            if st not in ("requested", "approved"):
                raise Refusal("%s is %s; only a requested or approved action can be cancelled"
                              % (act, st))
            self._append(act, "cancelled", by, "-", note)

    def resolve(self, act, owner, sent, note=""):
        with self.locked():
            st = self.state(act)
            if st not in ("claimed", "unknown"):
                raise Refusal("%s is %s; only an unknown (or interrupted) action is resolved"
                              % (act, st))
            self._append(act, "resolved-sent" if sent else "resolved-not-sent", owner, "-", note)

    def execute(self, act, by, perform, precheck=None):
        """Claim `act`, then call perform(payload) -> applescript.Outcome.

        precheck(payload), when given, runs BEFORE the claim: anything it
        raises refuses the run with nothing claimed (an allowlist that was
        narrowed after approval, a payload the sender cannot build). After
        the claim every exception is an unknown outcome.

        Returns (outcome_status, detail). The claim is written and synced
        before perform is called; the outcome line after it returns.
        """
        with self.locked():
            hist = self.history(act)
            st = hist[-1]["event"]
            if any(r["event"] == "claimed" for r in hist):
                raise Refusal("%s was already claimed (%s); it is never performed twice" % (act, st))
            if st != "approved":
                raise Refusal("%s is %s; only an approved action is performed" % (act, st))
            payload = self.payload(act)
            approved = [r for r in hist if r["event"] == "approved"][-1]["digest"]
            if digest(payload) != approved:
                raise Refusal("%s: the payload no longer matches what was approved; nothing sent"
                              % act)
            if precheck is not None:
                try:
                    precheck(payload)
                except Exception as exc:
                    raise Refusal("%s not run, nothing claimed: %s" % (act, exc))
            self._append(act, "claimed", by, approved)
            try:
                outcome = perform(payload)
                status, detail = outcome.status, outcome.detail
            except Exception as exc:  # after the claim, an exception is an unknown outcome
                status, detail = "unknown", "%s: %s" % (type(exc).__name__, exc)
            self._append(act, status, by, approved, detail)
        return status, detail

    def list(self):
        out = []
        for act, hist in sorted(self.states().items()):
            out.append({"action": act, "kind": hist[0]["detail"], "state": hist[-1]["event"],
                        "at": hist[-1]["at"], "digest": hist[0]["digest"],
                        "code": code_of(hist[0]["digest"])})
        return out


def require_owner_tty(stdin=None):
    """AB-02: approvals and resolutions need a person at a terminal."""
    stdin = stdin or sys.stdin
    if not (hasattr(stdin, "isatty") and stdin.isatty()):
        raise Refusal("approval needs the owner at an interactive terminal; it cannot be "
                      "given through a pipe, a script or an assistant's shell")
    return getpass.getuser()
