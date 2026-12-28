# Librarians (the `librarians` plugin)

A librarian is a small job that reads what is new on this computer, again and
again, and reports what it finds. This plugin holds everything librarians have
in common. A librarian itself is one description, usually under 100 lines.

## What the framework does, and what a librarian supplies

| Step | The framework | A librarian supplies |
|---|---|---|
| Start | one loop, start limits (`agents/use_gate.py`), a switch for each computer | `name`, `label`, `every_s` |
| Input | reads only what is new, with one position for each librarian and log | `source`, for example `SessionLogs()` |
| Rules | calls them for every piece of text | `rules(piece)`, without a model |
| Model | packs pieces into calls, asks, checks the form of the reply | `Question`: primer, reply schema, `read`, `wants`, and `by`: local or plan |
| Result | one row for each result, with all its places | `Found`: an identity, and what may be stored |
| Afterwards | calls `found` with every row whose state is `new` | `found(rows)`, which gives each row another state |
| Figures | cost in the token ledger under `librarian.<name>`, one row a day in `librarian.day` | nothing |

## Write one

```python
from tools.dashboard.plugins.librarians.librarian import Found, Librarian
from tools.dashboard.plugins.librarians.sources import SessionLogs

def rules(piece):
    if "command not found" in piece.text:
        word = piece.text.partition(": command not found")[0].rsplit(None, 1)[-1]
        yield Found(identity=word, keep={"command": word}, piece=piece)

MISSING = Librarian(name="missing-commands", label="Commands that are missing",
                    every_s=3600, source=SessionLogs(), rules=rules)
```

1. Put it into a module of this plugin and name it in `service.librarians()`.
2. Test it with the fixtures `desk` and `engine` of `tests/test_librarians.py`:
   a real log file, a real database, and an engine that answers what you tell it.
3. Switch it on where it is to run:
   `graph set add librarian.setup#1 --key missing-commands --org machine --inline '{"on": true}'`

With a model, add `question=Question(primer=..., schema=..., read=...)`. `read`
gets the reply as an object and the block that was read, and yields `Found`.
A value that the model names must stand in the block: look for it there.

## Rules

- **`Found.keep` never holds a secret,** and no text from around one: a second
  secret beside it may have no form that anybody recognises. `identity` may be a
  secret, because only a keyed fingerprint of it is stored.
- **`by="local"` stays on this computer.** When the engine is away, the text
  waits. It is never sent to a company instead. Only an address of
  this computer or of one of its Docker networks is accepted.
- **Dictation comes first.** A run stops between two calls while a microphone
  is open, and goes on at the next run from the same place.
- **`found` may get the same row twice.** A row stays `new` until the librarian
  has given it another state, so what `found` does must be safe to repeat.
- One text that an engine never answers holds up only its own log, and only for
  three runs. Then it counts as unread.
- A run may break off at any moment. Results are stored before the position,
  so text can be read twice and a result is still one row.
- A new librarian starts where the logs end now. It does not read old ones.

## The engine

Any server that speaks the OpenAI-compatible call: llama.cpp, Ollama, vLLM.
It runs on this computer or in a container beside the dashboard.

```bash
graph set add librarian.setup#1 --key engine --org machine \
  --inline '{"endpoint": "http://ADDRESS/v1", "model": "NAME", "at_once": 4}'
```

Before a model reads for the librarian of passwords, measure it on that
computer: `python3 -m tools.dashboard.plugins.librarians.passwords.measure
http://ADDRESS/v1 NAME 4`. It reads invented passages only and prints what was
found, what was missed, false alarms and speed.

## Settings

- `librarian.setup` (this computer): the engine, and which librarians run.
- `librarian.finding` (this computer): one row for each result.
- `librarian.day` (all the operator's computers): a librarian's day.

Never write `librarian.finding` or `librarian.day` by hand.
