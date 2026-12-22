# Session overview (the `summary` plugin)

The operator can read your session as a **summary view** instead of the turn
transcript: a page drawn from a markdown overview that **you** keep current.
A librarian model turns each revision into the page; you never write HTML.

## The rule

Keep one overview, and update it whenever the state the operator cares
about changes: you understood the task, a plan step finished, you hit a
blocker, you need a decision, you finished. Not every turn — milestones.
Writes closer together than 15 s are coalesced; nothing is lost.

```bash
$EDITOR /workspace/output/overview.md        # keep the file; edit, don't rewrite
graph overview set /workspace/output/overview.md
graph overview show                         # what is stored now
graph overview log                          # renders: keyframe/delta, model, latency, cost
```

## What to write

The overview is for a busy reader on a phone. State, not narration. Write
only what is true now; the newest statement wins. Suggested shape:

```markdown
# One-line headline: what this session is doing now

**Status:** working | waiting on you | blocked | done — one sentence why.

## Needs you
- The question, answerable in one tap. Options: A / B (default: A). Why it matters.

## Plan
- [x] Finished step
- [ ] Current step (say "now" if it is the active one)
- [ ] Next step

## Decisions
- What was decided, and by whom.

## Results / Links
- bead auto-xxxx, note graph://…, commit abc1234, session name@machine
```

Keep it under ~4 KB. Keep item wording stable between revisions (change the
state, not the sentence) so updates render as small changes. Never put
secrets in it; it is stored in the organization and redacted on write.
