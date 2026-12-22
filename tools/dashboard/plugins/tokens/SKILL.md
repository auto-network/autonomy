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
- A call names its **use**, the kind of work it was for, and **who pays**:
  `plan` (a subscription), `api` (an account charged per call) or `local` (a
  model on our own hardware). Everything on the page is about plan calls; the
  summary returns the other two beside them, in `api` and `local`.
- Question reviews and session summaries leave no transcript. They are
  recorded where they are made, as soon as the reply arrives.
- Grok sessions run on an API key, so their calls are `api`. Those recorded
  before calls named their payer (December 2026) stay counted as `plan`: the
  figures of a day that has closed do not change.
- A `limit` row is the provider refusing a call for usage (HTTP 429, "out of
  usage credits", "hit your weekly limit"). It is the evidence that an account
  was spent, even when its weekly reading said otherwise.
- Each closed UTC day is settled into `dashboard.tokens.rollup` (personal,
  keyed `<day>:<machine>`), rewritten only when the day's totals change.
- Calls are recorded only where the session ran; the summary asks every
  active machine and lists any that do not answer.

## What is running

`/api/tokens/running` counts dispatched runs plus sessions in the middle of a
turn, on every machine. `hours` holds the most at once per hour; entries with
`estimated: true` are a guess, the median of that weekday and hour over four
weeks, and `n` is null with under 14 days of history. A component that holds
work back registers with `running.report_delays` so that it shows as lined up.

## The Spend screen

`/tokens?view=spend` draws `/api/tokens/spend` and nothing else. The state
holds numbers, times, stored names and enums; the page owns a short list of
labels. To add something, add a field with a source to `spend_state.py` first.
The page test fails on any visible word that is neither a label nor a value.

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
- Dollars appear only for `api` calls, and only as the provider reported
  them. A call it gave no cost for is counted in `cost_unknown`, never as $0.
- `openrouter` in the summary is OpenRouter's own account of the key: today's
  spend, the cap that refuses first, the balance left, and `unexplained`, the
  part of today that no recorded call accounts for. It is null when a machine
  did not answer. Sessions can call OpenRouter directly, so it is rarely zero.
- A plan has no dollar figure: nobody is billed per call. What a kind of work
  used is a **share** of the plan's use, estimated with published prices
  (`tools/dashboard/model_prices.py`). Never add plan, api and local together.

## HTTP surface

```text
GET /api/tokens/summary?range=today|48h|7d|30d|90d&bucket=3600|86400&account=&session=
GET /api/tokens/spend                                           # the Spend screen's view state; every field: spend_state.py
GET /api/tokens/running                                         # now, last and next 12 hours, lined up, most started today
GET /api/tokens/running/local?at=                               # one machine; fleet remote route
GET /api/tokens/local?since=&until=&bucket=&account=&session=   # one machine; fleet remote route
```
