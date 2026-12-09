# RasaOS Module · Apple Bridge

`rasa.module.apple-bridge` · contract 1.3.0 · macOS only · Apache-2.0

- **Version:** 0.1.0

Bring a Mac's own Apple data into a RasaOS project, and act through Apple's
apps only with the owner's approval.

| reads (read-only) | into |
|---|---|
| Messages `chat.db` | [`rasa.module.messages`](https://github.com/RasaOS/module-messages) |
| Mail Envelope Index + `.emlx` | `rasa.module.messages` |
| Calendar database | [`rasa.module.schedule`](https://github.com/RasaOS/module-schedule) |
| AddressBook `.abcddb` | [`rasa.module.crm`](https://github.com/RasaOS/module-crm) |

| performs (owner-approved, once) | through |
|---|---|
| send a drafted text (iMessage, SMS, RCS, groups) | Messages |
| send a drafted email from an allowlisted account | Mail |
| create an event in an allowlisted calendar | Calendar |

## Install

```sh
git clone https://github.com/RasaOS/module-apple-bridge
module-apple-bridge/bin/init /path/to/project
# plus whichever record modules you want filled:
#   module-messages/bin/init, module-schedule/bin/init, module-crm/bin/init
/path/to/project/.claude/bin/apple-bridge doctor
```

Then, in the project:

1. `apple-bridge doctor` names the interpreter that needs **Full Disk
   Access** (reads) and **Automation** (sends/writes). macOS grants these to
   that exact binary — see `.claude/apple-bridge-rules.md` §8 and
   `apple-bridge/launchd.plist.example`.
2. Turn sources on in `apple-bridge/config.json` (all start off).
3. `apple-bridge sync all`, or run `apple-bridge watch` under launchd.

## Sending

```sh
.claude/bin/messages draft --kind imessage --to "+1 555 010 0100" --body "On my way"
.claude/bin/apple-bridge request send MSG-0001      # anyone, the assistant included
.claude/bin/apple-bridge approve ACT-0001           # the owner, at a terminal, types the code
.claude/bin/apple-bridge run ACT-0001               # claimed, performed once, recorded as sent
```

A send that times out or fails in an unexplained way is **unknown**: it is
never sent again; the owner checks the app and runs `resolve`.

## The rules

`content/apple-bridge-rules.md` (installed as `.claude/apple-bridge-rules.md`)
is the law, invariants AB-01..AB-10. `bin/check-manifest` is the release
gate; `python3 -m unittest discover -s tests -t .` runs the fixture-database
tests (no test touches `~/Library`).
