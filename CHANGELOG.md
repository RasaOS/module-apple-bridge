# Changelog — rasa.module.apple-bridge

## 0.1.0 — 2026-12-09

First release. Generalized from a private Mac assistant's Apple layer and
rewritten in Python standard library to match the record modules it feeds.

- Read-only readers for Messages (chat.db, attributedBody, group/1:1 by
  chat.style, iMessage/SMS/RCS/MMS), Mail (Envelope Index + .emlx, account
  allowlist fail-closed), Calendar (the Calendar database, all-day and
  floating events, account per calendar) and Contacts (every AddressBook
  .abcddb, unioned and de-duplicated).
- Sinks into rasa.module.messages, rasa.module.schedule and rasa.module.crm
  through their own importers (soft references).
- The Messages watcher: ROWID polling, backoff, backlog cap, watermark reset.
- Owner-approved actions: request, TTY approval with a typed code, payload
  digest, claim-before-send, never resent, owner-resolved unknowns.
- Sends through Messages (1:1 and group, RCS→SMS fallback only before
  sending) and Mail; event creation in allowlisted calendars.
- `apple-bridge doctor` names the binary that needs Full Disk Access and
  Automation; a launchd example documents the per-binary grant.
