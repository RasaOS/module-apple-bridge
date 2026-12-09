# -*- coding: utf-8 -*-
"""sink — hands what the readers found to the record modules that own it.

The bridge keeps no records of its own. Each Apple source lands in the
Element that already owns that kind of record, through that Element's own
installed program, so its validation, dedupe and history apply unchanged:

  Messages (chat.db)        -> rasa.module.messages   `messages log --external-id`
  Mail (Envelope + .emlx)   -> rasa.module.messages   `messages import FILE.eml`
  Calendar                  -> rasa.module.schedule   `schedule import FILE.ics --update`
  Contacts (AddressBook)    -> rasa.module.crm        `crm import FILE.vcf`

These are soft references (never requires.elements[]): a missing module is
a clear refusal naming what to install, not a crash.
"""
import json
import os
import subprocess

OWNERS = {
    "messages": "rasa.module.messages",
    "schedule": "rasa.module.schedule",
    "crm": "rasa.module.crm",
}


class SinkError(Exception):
    pass


def tool_path(root, tool):
    return os.path.join(root, ".claude", "bin", tool)


def available(root, tool):
    return os.access(tool_path(root, tool), os.X_OK)


def run(root, tool, args, stdin=None, runner=None):
    """Run a record module's program with --root and --json. Returns (code, data, stderr)."""
    path = tool_path(root, tool)
    if not os.access(path, os.X_OK):
        raise SinkError("%s is not installed in this project (no .claude/bin/%s); install %s "
                        "to keep these records" % (OWNERS.get(tool, tool), tool,
                                                    OWNERS.get(tool, tool)))
    verb, rest = args[0], list(args[1:])
    cmd = [path, verb, "--root", root, "--json"] + rest
    env = dict(os.environ, RASA_ACTOR=os.environ.get("RASA_ACTOR", "apple-bridge"))
    run_ = runner or subprocess.run
    cp = run_(cmd, input=stdin, capture_output=True, text=True, env=env)
    data = None
    out = (cp.stdout or "").strip()
    if out:
        try:
            data = json.loads(out)
        except ValueError:
            data = {"text": out}
    return cp.returncode, data, (cp.stderr or "").strip()
