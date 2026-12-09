"""Where the sibling record modules are, for round-trip tests.

$RASA_SIBLINGS (a folder holding module-messages/, module-schedule/,
module-crm/ clones), else the folder this repo sits in. Tests that need a
sibling skip when it is absent.
"""
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sibling(name):
    base = os.environ.get("RASA_SIBLINGS") or os.path.dirname(REPO)
    return os.path.join(base, name)


def sibling_bin(name):
    return os.path.join(sibling(name), "content", "bin")
