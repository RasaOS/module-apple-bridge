# -*- coding: utf-8 -*-
"""rasa_apple_bridge — the installed package behind .claude/bin/apple-bridge.

Readers open Apple databases read-only (appledb); the only process this
package starts is osascript (applescript); every send or write goes through
the approval ledger (actions); records land in the modules that own them
(sink).
"""
VERSION = "0.1.0"
