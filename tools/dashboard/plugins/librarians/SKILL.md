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
| Request | one request in Central for each result, or one for many; the answer, once, on the computer that has the text | `ask`: title, facts, and two answers |
| Or instead | calls `found` with every row whose state is `new` | `found(rows)`, which gives each row another state |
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

## Ask the operator

```python
from tools.dashboard.plugins.librarians.librarian import Answer, Ask

def install(row):
    ...                                  # do it; safe to do twice
    return "Installed"

ASK = Ask(title=lambda row: "A command is missing", facts=lambda row: [("Command", row["keep"]["command"])],
          yes=Answer("Install it", True, install), no=Answer("Not needed", False, lambda row: "It isn't reported again."),
          effect="It is installed for new sessions on this computer.",
          many="{n} commands are missing", line=lambda row: row["keep"]["command"])
```

Give it to the librarian as `ask=ASK`. The dialog, the saving of the answer and
the retry after a restart are the framework's.

- Two answers that lead to different work. Closing the request decides nothing.
- `do` returns what was done, in a few words the operator reads. When it can't
  be done now, `raise NotYet("...")`: it is tried again at every run.
- Four or more new results of one run become one request with a list.
- The request is copied to the operator's other computers, so it holds no
  secret. `shown(row)` reads the text when the request is opened.
- What the operator has to know before they answer and what depends on the
  moment goes into `now(row)`: one sentence, made when the request is opened.
- **What can't be undone touches as little as possible.** Act on the places that
  were found, and on others only when they can't be anything else. Write what
  you changed to `row["touched"]`.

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
- **Give a question a `probe`:** a text and what the model has to find in it. It
  is asked first in every run. An engine that answers can still find nothing,
  and then the text waits and isn't lost.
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

## Work that starts when something changes

A librarian that runs when something changes can set itself off: its feedback
makes somebody change the thing, and that change makes it run again. `pace.py`
holds the rules against that, for each target, such as one document:

1. It waits until the target has not changed for ten minutes.
2. After feedback it looks once more, at what changed alone.
3. Then the target rests, until a third of it is new or a day has gone by.
4. It never looks more than four times a day, whatever changes.

Store the small dictionary that `looked` returns with your results. Before a
run call `decide(pace, state, units, changed_at=..., now=...)`; it says whether
to look, at which units, and otherwise when to ask again. Call `tried` when a
look failed, so that it counts as well, and
`gave_feedback(state)` when somebody was told. A unit is a sentence, by
`units(text)`; for something other than text give your own list.

The start limit counts over all targets. Ask for a start with
`use_gate.admit(use, ..., wait=True)`: at the limit it is refused, nothing
stops, and the work keeps its place with you. Report how much waits after each
pass with `use_gate.line(use, n, org=...)`. When that has grown for three hours
in a row the use stops and the operator is asked. Name the target in `trigger`
(`note:<id>` or `session:<name>`).

The document reviews (`plugins/summary/document_review.py`) work this way. They
use these parts, and keep their own store and loop.
