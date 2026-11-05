# Tokens (the `tokens` plugin)

One sentence explains the product: **every billed model call, counted once,
charged to the account it ran on** — the /tokens page answers "is tracking
live", "what did we spend over time", "which sessions spent it", and "what
happened to this account in the last hours".

## The model

- The ledger is `token_usage` in each machine's `dashboard.db`: one row per
  billed call, keyed by the call's own identity (Claude's message id; Codex's
  running total within its transcript). Reading a transcript again records
  nothing new, so the count survives restarts, replays and compactions.
- The writer is the sweeper (`tools/dashboard/token_ledger.py`), every minute,
  over every transcript a session owns: the main transcript, Claude
  subagents' files, Codex forks. Its first pass on a machine is the backfill.
- A call is charged to the account of the session's launch before it
  (`session_accounts`). A call older than the earliest launch on record is
  **unattributed** — a real bucket, never coalesced into an account.
- A `limit` row is the provider refusing a call for usage (HTTP 429, "out of
  usage credits", "hit your weekly limit"). It is the evidence that an account
  was spent, even when its weekly reading said otherwise.
- Each closed UTC day is settled into `dashboard.tokens.rollup` (personal,
  keyed `<day>:<machine>`), rewritten only when the day's totals change.
- Calls are recorded only where the session ran; the summary asks every
  active machine and lists any that do not answer.

## Session verbs

```bash
graph tokens                       # last 30 days, fleet-wide
graph tokens --range today         # since 00:00 UTC, hourly
graph tokens --account <id>        # one account ('unattributed' for the bucket)
graph tokens --session <tmux-name> # one session
graph tokens --json
```

Operator authority only: an organization session is refused.

## Rules that keep the record honest

- Never write `token_usage` or `dashboard.tokens.rollup` rows by hand.
- Token counts are components, not a total: input, cache write, cache read
  and output are priced an order of magnitude apart. Do not add them up into
  one "tokens" number when the question is spend.
- No dollar figures yet: the accounts are subscriptions, and an API-price
  estimate would be a number nobody pays.

## HTTP surface

```text
GET /api/tokens/summary?range=today|48h|7d|30d|90d&bucket=3600|86400&account=&session=
GET /api/tokens/local?since=&until=&bucket=&account=&session=   # one machine; fleet remote route
```
