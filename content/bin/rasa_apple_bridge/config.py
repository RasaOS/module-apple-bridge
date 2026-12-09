# -*- coding: utf-8 -*-
"""config — apple-bridge/config.json (project-owned) and apple-bridge/state.json.

Fail closed: every source is off until the owner turns it on, and every
allowlist that gates a send or a write is empty, which means "none". A
missing key reads as its default below; an unknown key is an error, so a
typo cannot silently widen anything.
"""
import copy
import json
import os

SCHEMA = "rasa.module.apple-bridge/1"

DEFAULTS = {
    "schema": SCHEMA,
    "sources": {
        "messages": {"enabled": False, "db": "~/Library/Messages/chat.db"},
        "contacts": {"enabled": False, "dir": "~/Library/Application Support/AddressBook"},
        "calendar": {
            "enabled": False,
            "db": "~/Library/Group Containers/group.com.apple.calendar/Calendar.sqlitedb",
            "days_back": 30,
            "days_ahead": 180,
            "calendars": [],
        },
        "mail": {
            "enabled": False,
            "root": "~/Library/Mail",
            "accounts_db": "~/Library/Accounts/Accounts4.sqlite",
            "accounts": [],
            "days_back": 30,
        },
    },
    "actions": {
        "messages_send": False,
        "mail_send_accounts": [],
        "calendar_write": [],
    },
    "watch": {"interval_seconds": 1.5, "max_backoff_seconds": 60, "backlog_limit": 200},
}


class ConfigError(Exception):
    pass


def _merge(base, over, where):
    out = copy.deepcopy(base)
    for k, v in over.items():
        if k not in base:
            raise ConfigError("%s: unknown key '%s' (known: %s)" % (where, k, ", ".join(base)))
        if isinstance(base[k], dict):
            if not isinstance(v, dict):
                raise ConfigError("%s.%s must be an object" % (where, k))
            out[k] = _merge(base[k], v, "%s.%s" % (where, k))
        else:
            if type(v) is not type(base[k]) and not (isinstance(base[k], float) and
                                                     isinstance(v, int)):
                raise ConfigError("%s.%s must be %s" % (where, k, type(base[k]).__name__))
            out[k] = v
    return out


def path(root):
    return os.path.join(root, "apple-bridge", "config.json")


def load(root):
    p = path(root)
    if not os.path.exists(p):
        return copy.deepcopy(DEFAULTS)
    with open(p, encoding="utf-8") as fh:
        try:
            raw = json.load(fh)
        except ValueError as exc:
            raise ConfigError("%s is not JSON: %s" % (p, exc))
    if raw.get("schema") != SCHEMA:
        raise ConfigError("%s: schema must be %s" % (p, SCHEMA))
    return _merge(DEFAULTS, raw, "config")


class State(object):
    """Watermarks and other bookkeeping the bridge owns (never records)."""

    def __init__(self, root):
        self.path = os.path.join(root, "apple-bridge", "state.json")

    def read(self):
        if not os.path.exists(self.path):
            return {}
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def get(self, key, default=None):
        return self.read().get(key, default)

    def set(self, key, value):
        data = self.read()
        data[key] = value
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
