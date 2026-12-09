# CLAUDE.md — `rasa.module.apple-bridge`

Per-repo working contract for sessions opened inside this folder. Extends the
user's global CLAUDE.md and the workspace (tenant) CLAUDE.md; does not
override them.

> **No identity header is installed.** A mounted module is a capability a
> project pulled in; it does not speak for the project. No `/whoami`,
> `/sync`, `/promote`, identity stamp or vendored source clone (the
> `rasa.module.tasks` v1.0.0 precedent).

## What this is

A `module`-kind Element: read a Mac's own Messages, Mail, Calendar and
Contacts into records, and send/write through Apple's apps only as
owner-approved actions. The law is `content/apple-bridge-rules.md`
(invariants AB-01..AB-10).

## The load-bearing ideas — do not erode them

1. **Records belong to other modules.** Texts and mail go to
   `rasa.module.messages`, events to `rasa.module.schedule`, cards to
   `rasa.module.crm`, through their own programs (`sink.py`). Never add a
   record store here, and never make them `requires.elements[]`.
2. **Read-only Apple databases.** `appledb.open_ro` is the only opener
   (gate check 9 enforces `sqlite3.connect` nowhere else).
3. **One process boundary.** `applescript.run` (osascript, argv only) and
   `sink.run` (the record modules' programs) are the only process starts.
   No network, ever.
4. **Approve, claim, perform once.** `actions.py`. Never add a retry, an
   auto-approve, an env var that skips the TTY, or a path that sends
   without a ledger entry. Unknown stays unknown until the owner resolves it.
5. **Fail closed.** Sources off, allowlists empty, unknown config keys are
   errors.
6. **Nothing personal.** Fixtures use 555 numbers and example domains; gate
   check 10 enforces it repo-wide.

## Before a version bump

`bin/check-manifest` must print `Shippable` (it runs the tests, including the
install smoke, which needs `module-messages`, `module-schedule` and
`module-crm` checked out beside this repo or in `$RASA_SIBLINGS`; set
`$RASA_SCHEMA_DIR` for the canonical schema validator).

## Not proven yet

The four AppleScripts compile (`osacompile`, in the tests) but have not been
run against the real apps from this package. The Calendar reader's
cancelled/declined/Recurrence columns were written from knowledge of Apple's
schema, not checked against a live database; the reader tolerates their
absence.
