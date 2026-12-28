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
- The screens don't add up calls. `token_usage_sums` holds them by quarter
  hour, session, account, use and model; triggers on `token_usage` keep it in
  step in the same transaction, and it is trimmed to ten days. Never drop it
  without its three triggers: no call could be recorded. The next sweep fills
  it from `token_usage` when it isn't there.
- How a plan's percentage went over seven days is in
  `dashboard.harness.usage-history` (personal, one row for each account, only
  changes); `dashboard.harness.usage` has the newest reading alone.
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

`/tokens` draws `/api/tokens/screen` and nothing else: numbers, times, stored
names and enums. The page owns its fixed words (`TOKENS_WORDS` in page.js).

- `days`, `background`, `sessions`, `others`, `left`: `week.py`. The page sends
  the operator's own eight midnights; a day is theirs, not UTC's.
- Plan use is in hundredths of one week of all plans together, an estimate; it
  is null while no plan has used enough to tell. Null is drawn as a dash, never
  as zero.
- `working`: `running.py`, split into sessions and background work.
- `history`: `history.py`, from the settled days, which are UTC days.
- `machines[].missing` names what a machine did not answer.

To add something, add a field with a source first, then the same name to
`tests/jsdom/screen_state.py`; a test holds the two to the same names.

## What background work was busy with

`/api/tokens/work` (`work.py`) is behind the list in the view of one kind of
background work. It adds up the starts recorded by `agents/use_gate.py` by what
they were for: whoever calls `use_gate.admit` says it as `trigger="note:<id>"`
or `trigger="session:<name>"`. Without one, a start is only counted.
`/tokens?work=<use>&at=<epoch seconds>` opens that view on that day; the front
page's card about work that stopped itself links there.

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
GET /api/tokens/screen?days=                                    # the Spend screen's view state; days: eight midnights, epoch seconds
GET /api/tokens/week/local?days=&readings=&openrouter_at=       # one machine's seven days; fleet remote route
GET /api/tokens/work?use=&since=&until=                           # what one kind of background work was busy with; /local is one machine
GET /api/tokens/running                                         # now, last and next 12 hours, lined up, most started today
GET /api/tokens/running/local?at=                               # one machine; fleet remote route
POST /api/tokens/hours {items: {id: [name@machine]}}              # what each item's sessions used in the last twelve hours
GET /api/tokens/plan?account=                                   # one plan over its last seven days
GET /api/tokens/local?since=&until=&bucket=&account=&session=   # one machine; fleet remote route
```
