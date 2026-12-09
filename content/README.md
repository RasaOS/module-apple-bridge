# content/ — what rasa.module.apple-bridge installs

| source | lands at | policy |
|---|---|---|
| `apple-bridge-rules.md` | `.claude/apple-bridge-rules.md` | file-replace |
| `skills/apple-bridge/` | `.claude/skills/apple-bridge/` | directory-mirror |
| `bin/apple-bridge`, `bin/rasa_apple_bridge/` | `.claude/bin/` | directory-mirror |

The package, by concern:

| file | concern |
|---|---|
| `appledb.py` | the one read-only opener for Apple databases; Apple time |
| `applescript.py` | the one process boundary: argv-only osascript, sent / not-sent / unknown |
| `actions.py` | the approval ledger: request, approve, claim, perform once, resolve |
| `config.py` | `apple-bridge/config.json` (fail closed) and `state.json` |
| `sink.py` | hands records to rasa.module.messages / schedule / crm |
| `messages_db.py`, `attributedbody.py`, `watcher.py`, `send_messages.py` | Messages |
| `mail_db.py`, `emlx.py`, `mail_send.py` | Mail |
| `calendar_db.py`, `calendar_write.py` | Calendar |
| `contacts_db.py` | Contacts |
| `cli.py` | the `apple-bridge` verbs |
