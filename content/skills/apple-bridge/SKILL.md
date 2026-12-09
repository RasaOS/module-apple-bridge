---
name: apple-bridge
description: Bring this Mac's Apple data into the project and ask for Apple actions — sync Messages, Mail, Calendar or Contacts into records (rasa.module.messages, rasa.module.schedule, rasa.module.crm), check what the Mac allows, request that a drafted text or email be sent, or request a calendar event. You only REQUEST; the owner approves each action at their terminal and then it runs once. Writes go through .claude/bin/apple-bridge. Use for "/apple-bridge", "sync my texts", "pull in my calendar", "import my contacts", "send that draft", "put it on my calendar", "why can't it read Messages".
---

# /apple-bridge — Apple data in, approved actions out

The law is `.claude/apple-bridge-rules.md`. This skill executes it; if they
ever disagree, the rules win.

## Before anything

1. Read `.claude/apple-bridge-gate.md` — what may be read, about whom, and
   what you may request. If it rules something out, stop and say so.
2. Run `.claude/bin/apple-bridge doctor` when a source fails. It names the
   exact interpreter that needs Full Disk Access; say that path to the
   person, don't guess.

## Reading

- `.claude/bin/apple-bridge sync messages|mail|calendar|contacts|all`
- A source that is off stays off until the person turns it on in
  `apple-bridge/config.json`. Do not turn it on for them without being asked.
- The records land in the modules that own them; read them with those
  modules' skills (`/threads`, `/agenda`, the crm skills), not here.

## Sending and writing — you request, the owner approves

1. Draft with `/message` (rasa.module.messages) as usual.
2. `.claude/bin/apple-bridge request send MSG-nnnn` (email: `--account <id>`),
   or `request event --calendar <name> --title ... --start ... --end ...`.
3. Tell the person the action id and that they approve it themselves:
   `.claude/bin/apple-bridge approve ACT-nnnn` in their own terminal. You
   cannot approve it — the command refuses without a terminal — and you
   never try to work around that.
4. After they approve: `.claude/bin/apple-bridge run ACT-nnnn`.

Never say a message was sent unless `run` printed `sent`. If it printed
`unknown`, say exactly that: it may have gone out, it will not be sent
again, and the person checks the app and runs `resolve`.
