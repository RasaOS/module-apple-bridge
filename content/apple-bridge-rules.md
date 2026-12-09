# apple-bridge rules — `rasa.module.apple-bridge`

The bridge between one Mac's own Apple data and a RasaOS project. It reads
Messages, Mail, Calendar and Contacts into the record modules that own those
records, and it sends texts and email and creates calendar events — but only
one owner-approved action at a time. Every rule is tagged with the invariant
the tests prove, or marked *judgement*.

## 1. What the bridge owns, and what it does not

| Apple source | read from | lands in (owner of the record) | how |
|---|---|---|---|
| Messages | `~/Library/Messages/chat.db` | `rasa.module.messages` | `messages log --external-id chatdb:<guid>` |
| Mail | Mail's `Envelope Index` + `.emlx` files | `rasa.module.messages` | `messages import FILE.eml` (Message-ID dedupes) |
| Calendar | the Calendar database (`Calendar.sqlitedb`) | `rasa.module.schedule` | `schedule import FILE.ics --update` (UID matches) |
| Contacts | AddressBook `.abcddb` files (root + every `Sources/*`) | `rasa.module.crm` | `crm import FILE.vcf` |

The bridge owns only: the read adapters, the Messages watcher, the action
ledger, and the send/write actions. It keeps no messages, events or cards of
its own (AB-07). Each target module is a soft reference: when it is not
installed, that sync refuses and names the module to install.

## 2. Apple databases are read-only — AB-01

Every Apple database is opened through one function, with a SQLite
`mode=ro` URI and `PRAGMA query_only`. A write through that handle is
refused by SQLite itself. The bridge never copies, repairs, vacuums or
checkpoints an Apple database, and never opens one with `immutable=1`
(these are live WAL databases; immutable would read a torn snapshot).

## 3. Nothing is sent or written without the owner — AB-02..AB-05

Every send (Messages, Mail) and every write (Calendar) is an **action**:

```
request  ->  approve (owner)  ->  run: claim, then perform  ->  sent | not-sent | unknown
```

- **AB-02 — the owner approves, at a terminal.** `apple-bridge approve
  ACT-nnnn` shows exactly what will be performed and asks for the action's
  six-character code to be typed back. It refuses when stdin is not a TTY,
  so a pipe, a script or an assistant's shell cannot approve. A host with its
  own approval surface may call the ledger's `approve()` from its own code;
  that is a decision made in that host's code, not something typed.
- **AB-03 — approval binds the payload.** The approved digest (SHA-256 of
  the frozen payload) must equal the payload's digest when it runs. Edit
  anything and nothing is sent.
- **AB-04 — claim before send.** `claimed` is appended and fsynced under an
  exclusive lock before `osascript` starts. Two runs cannot both send.
- **AB-05 — never resent.** An action that reached `claimed` is never
  performed again. A timeout, a crash between claim and outcome, or an error
  not proven to be pre-flight is **unknown**: it may have gone out. Only the
  owner settles it (`resolve --sent | --not-sent`), and a retry is a new
  action, approved anew.
- `not-sent` is used only when the app refused before acting: Automation
  not granted (-1743), a lookup that failed (-1728: no such service, buddy,
  chat or calendar), the app could not launch (-600).

## 4. Allowlists fail closed — AB-08

`apple-bridge/config.json` starts with every source off and every action
allowlist empty. Empty means none:

- `sources.mail.accounts` — Mail accounts that may be read. Empty: none.
- `actions.mail_send_accounts` — accounts mail may be sent from. Empty: none.
- `actions.calendar_write` — calendars events may be created in. Empty: none.
- `actions.messages_send` — false until the owner sets it.

A message whose Mail account cannot be determined is not read. An unknown
config key is an error, so a typo cannot widen anything.

## 5. Values reach Apple apps as arguments — AB-06

Every AppleScript is an `on run argv` handler. Recipients, bodies,
subjects, chat ids and calendar names are passed as `osascript` arguments
and never spliced into script text, so quotes, backslashes, CR/LF and
Unicode separators arrive exactly as written. `osascript` is the only
process the bridge starts; the bridge opens no network connection.

## 6. Messages specifics

- **Polling, not file events** *(judgement, from field failure)*: file
  watches on `chat.db-wal` are unreliable — SQLite checkpoints recreate the
  WAL file and events under the protected Messages folder are inconsistent
  across machines; a watcher can look healthy and never fire. One indexed
  `MAX(ROWID)` query every 1.5 s is cheap and feels live.
- **Backoff**: after consecutive read failures (classically: Full Disk
  Access lost) the poll delay doubles up to 60 s, and only the first and
  every tenth failure is logged.
- **Backlog cap**: more than `watch.backlog_limit` (200) new messages in one
  drain delivers the newest 200 and counts the rest as skipped.
- **Watermark**: `apple-bridge/state.json` holds the last ROWID. It advances
  only after the records were written, so a refused write is retried, not
  lost. A watermark ahead of `chat.db` (moved project, rebuilt database) is
  reset to the newest row. The first run takes a baseline and imports no
  history.
- **Group vs 1:1** is `chat.style` (43 group, 45 one-to-one), then the
  guid, never the member count: a group whose other members left is still a
  group, and its send goes to the group.
- **Service**: a 1:1 send uses the service of that person's latest message.
  RCS falls back to SMS only when the RCS service lookup failed before
  sending, and only when the service was detected rather than chosen.
- Tapbacks, system rows and empty rows are not recorded.

## 7. Calendar specifics

- Read from the Calendar database, not through Calendar via AppleEvents:
  AppleEvent reads are slow, launch the app, and time out on large
  calendars.
- All-day events are dates; floating events (no zone) stay floating.
- Each calendar carries the account it belongs to.
- Writes go only to calendars in `actions.calendar_write`, with a long
  timeout: CalDAV/Google-backed calendars can take tens of seconds, and a
  timeout is unknown, never retried.

## 8. Permissions are per binary — AB-09 *(judgement)*

macOS grants Full Disk Access and Automation to the **exact executable**
that runs, not to a project or a user. `apple-bridge doctor` prints the real
path of the Python interpreter running it; that path is what gets the grant.
Under launchd it is the interpreter (or the `node` binary, for a Node host
that embeds this module) named in the plist's `ProgramArguments` — resolve
symlinks first (`/usr/bin/python3` is a shim; the grant must go to the real
interpreter it runs). Grant it in System Settings > Privacy & Security >
Full Disk Access (reads) and Automation (Messages, Mail, Calendar — sends
and writes). A new interpreter version is a new binary and needs the grant
again.

## 9. Privacy — AB-10

- The Element itself contains no personal data: no names, numbers,
  addresses, accounts or paths of any real person (`bin/check-manifest`
  greps for it).
- What the bridge reads stays in the project, in the records modules'
  files. The bridge sends nothing anywhere except the actions the owner
  approved.
- `.claude/apple-bridge-gate.md` is the project's judgement: what may be
  read, about whom, and who may approve.

## 10. macOS only

The bridge refuses on any other system. Tests run on fixture databases
(`APPLE_BRIDGE_FIXTURES=1`) and never touch `~/Library`.
