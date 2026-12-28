# Autonomy Network

AGI platform project. See `musings/README.md` for founding vision docs.

## Project Structure

```
musings/              — vision docs, design notes, research reports
agents/               — agent infrastructure
  shared/             — shared prompt blocks (tool guidelines, experience report, etc.)
  templates/          — per-agent prompt templates
  Dockerfile          — base agent container image (planned)
tools/                — utility tools, each with its own TOOL.md
  graph/              — knowledge graph: SQLite + FTS5, CLI via `graph` command
  scraper/            — stealth browser + DOM extraction for ChatGPT/Claude.ai
  dashboard/          — web UI: bead board, session monitor, graph explorer (planned)
  analytics/          — session log analysis, tool use metrics (planned)
data/                 — extracted/collected data
  orgs/               — per-org knowledge graph DBs (autonomy.db, anchore.db, …; gitignored). data/graph.db is a dead pre-org-split remnant
  chatgpt/            — scraped ChatGPT conversations (.json, .md)
  claude/             — scraped Claude.ai conversations (.json, .md)
.beads/               — Beads issue tracker (Dolt-backed, local state gitignored)
.venv/                — Python 3.12 virtualenv
.browser_profile/     — persistent Chromium profile (login sessions survive restarts)
```

## Tools Index

| Tool | Path | CLI | Description |
|------|------|-----|-------------|
| Graph | `tools/graph/` | `graph <cmd>` | Knowledge graph with FTS5 search, 6000+ sources, project scoping |
| Scraper | `tools/scraper/` | HTTP REPL :8765 | Stealth browser + DOM extraction for ChatGPT/Claude.ai |
| Dashboard | `tools/dashboard/` | `dashboard-mock` | Web UI for beads, sessions, graph, monitoring |
| Brand | `tools/brand/` | `python3 -m tools.brand.build` | Brand book: the one Autonomy icon in every official form, its colors, typefaces and name. Never draw the A again |
| Analytics | `tools/analytics/` | (planned) | Session log analysis, tool use metrics |

Each tool has a `TOOL.md` describing its purpose, usage, and architecture.

## Key CLIs

### Knowledge Graph (`graph`)
| Command | What | Example |
|---------|------|---------|
| `graph search "query"` | Compact source-level FTS; visibly broadens only after zero strict hits | `graph search "CVSS fuzzing" --only-org widgets-ng` |
| `graph search "query" --or` | Match ANY term instead of all | `graph search "auth login session" --or` |
| `graph search "query" --verbose` | Show every matching excerpt (high-volume) | `graph search "auth" --verbose` |
| `graph search "query" --type <kind>` | Scope by source kind (comma-separated: session, note, bead, …); composes with --tag / --state | `graph search "terminate" --type session` |
| `graph read <src_id\|tmux_name>` | Read full source content (tmux names like `auto-0506-001257` auto-resolve) | `graph read dc4c73ee --max-chars 2000` / `graph read auto-0506-001257` |
| `graph read <src_id> --save <path>` | Export raw content to file for editing | `graph read abc123 --save /tmp/notes/abc123.md` |
| `graph context <src_id\|tmux_name> <turn>` | Show turns around a search hit | `graph context 8cdc1d85 286 --window 3` |
| `graph context <src_id\|tmux_name> last` | Show latest turns of a source | `graph context auto-0506-001257 last --window 5` |
| `graph tail <src_id\|tmux_name> [N]` | Last N turns of a session (default 10) | `graph tail auto-0506-001257 20` |
| `graph sources` | List sources | `graph sources --type docs` |
| `graph sources --verbose` | List sources with file paths | `graph sources -v --limit 5` |
| `graph attention` | Show human input chronologically | `graph attention --last 10` |
| `graph note "text"` | Write a note — only when asked, or when the note is the deliverable (a design, decision or runbook) | `graph note -c - --tags design < decision.md` |
| `graph note "text" --attach <file>` | Create note with file attachment | `graph note "Screenshot: ![desc]({1})" --attach /tmp/shot.png` |
| `graph note -c - --attach ...` | Multi-attachment note (use `![alt]({1})`, `![alt]({2})`) | `graph note -c - --attach img1.png --attach img2.png < note.txt` |
| `graph attach <file>` | Store file as graph attachment | `graph attach /tmp/screenshot.png --source 7bf1d812 --turn 5` |
| `graph attachment <id>` | Show attachment metadata | `graph attachment 7c0c8c82` |
| `graph attachments [source_id]` | List attachments | `graph attachments 45869b69` |
| `graph comment <src_id> "text"` | Add a comment to a note | `graph comment f6c6c43e "fix step 3 wording"` |
| `graph comment integrate <id>` | Mark comment as rolled into note body | `graph comment integrate df5f1546` |
| `graph note update <src_id>` | Update a note (versioned, non-destructive) | `graph note update f6c6c43e -c - --integrate df5f < new.txt` |
| `graph read <src_id>@N` | Read a specific version of a note | `graph read f6c6c43e@1` |
| `graph read <src_id>@` | List all versions with timestamps | `graph read f6c6c43e@` |
| `graph link <bead> <src>` | Create provenance edge | `graph link auto-5kj 8cdc1d85 -r conceived_at -t 286` |
| `graph bead "title"` | Create bead with provenance link | `graph bead "Fix X" --source 8cdc1d85 --turns 286` |
| `graph agent-runs` | Discover and ingest subagent traces | `graph agent-runs --list` |
| `graph sessions --all` | Ingest latest session data (107ms) | Run before searching for recent content |
| `graph sessions --status` | Compact session status table with SOURCE column (live-only; add `--since` to include recent dead sessions). Pass the tmux name straight to `graph tail`/`context`/`read`. | `graph sessions --status --since 12h` |
| `graph sessions --status --topics` | Same table, with each session's topic lines (set via `graph set-topics`) appended under its row. Useful when LABEL has drifted and the actual work-in-progress is only visible in topics. | `graph sessions --status -T --since 6h` |
| `graph wait <bead-id>` | Block until a dispatched bead completes | `graph wait auto-x7wr --timeout 900` |
| `graph dispatch` | Show running/queued dispatch state | `graph dispatch runs --failed` |
| `graph dispatch status <bead-id>` | Post-dispatch detail: decision, experience, session links | `graph dispatch status auto-yz29` |
| `graph dispatch runs --completed` | Filter to completed (DONE) runs only | `graph dispatch runs --completed --limit 10` |
| `graph dispatch runs --primer` | Rich per-run output: title, commit, diff, scores, merge state | `graph dispatch runs --primer --completed` |
| `graph primer <bead-id>` | Dynamic context primer for a bead (description + pitfalls + provenance) | `graph primer auto-n9qa` |
| `graph ui-design "title" <dir>` | Create Design Studio design from HTML files + live-watch for changes | `graph ui-design "Input redesign" /tmp/cards/` |
| `graph ui-design --list [query]` | List/search the design library (org-scoped to the caller) before creating | `graph ui-design --list "session card"` |
| `graph ui-design --pull <design_id> <dir>` | Pull an existing design's variants + fixture into `<dir>` to revise, then re-append | `graph ui-design --pull 3c7e290b /tmp/cards/` |
| `graph session-auth` | Mint an operator-approved dashboard UI session (approval → wait → redeem → cookie jar; `--browser` injects into agent-browser) | `graph session-auth --browser` |
| `graph mission <verb>` | Drive a structured Mission Control mission: `list/status/items/add/update/state/retire/style` (stdin via `--body -`) | `graph mission state relay checkpoint-e proven --note "…"` |
| `graph dropbox list` / `graph dropbox get <id>` | List/materialize the global iPhone screenshot dropbox — the operator's phone drops a screenshot in (org-unscoped, time-correlated); any session lists the newest and pulls one by id or unique prefix | `graph dropbox get a19dc43e --output-dir /workspace/output` |
| `graph set-label "text"` | Set a working title for the current session | `graph set-label "Passkey auth design"` |
| `graph session-memory [session[@machine]] [--set GB] [--default GB]` | A session's memory limit and use; `--set` changes the limit without a restart, `--default` this machine's for new sessions (operator authority) | `graph session-memory auto-1223-045743@SJC --set 32` |
| `graph group create\|join\|leave\|list\|show\|rename\|invite\|dissolve` | Session groups — the Session Board's columns (`/sessions/board`). A session joins its lane in writing; `graph crosstalk send group:<slug>` messages the whole lane | `graph group join deploy --tab crypto` |
| `graph notes --since <dur>` | List notes by recency with duration filter | `graph notes --since 1h --tags pitfall` |
| `graph crosstalk` | CrossTalk message log (default) | `graph crosstalk --since 1h --session auto-0323-022132` |
| `graph crosstalk send <target> "msg"` | Send message to a session | `graph crosstalk send auto-0325-123456 "check this"` |
| `graph crosstalk broadcast "msg"` | Send message to all live sessions | `graph crosstalk broadcast "deploy in 5m"` |
| `graph dispatch stats` | Aggregate statistics: success rate, tooling scores, top failures | `graph dispatch stats --since 7d` |
| `graph dispatch stats --trend` | Weekly trend with direction indicators | `graph dispatch stats --trend` |
| `graph dispatch stats --by-image` | Break down stats by container image | `graph dispatch stats --by-image` |
| `graph dispatch watch` | Block until next dispatch completes | `graph dispatch watch --timeout 300` |
| `graph collab topics` | List tags with descriptions and note counts | `graph collab topics` |
| `graph collab tag-describe <tag> "desc"` | Set or update a tag description | `graph collab tag-describe pitfall "Operational hazards..."` |
| `graph thought "text"` | Capture a raw idea with optional provenance | `graph thought "auth needs passkeys" --tags auth` |
| `graph thoughts` | List recent thoughts | `graph thoughts --since 1h` |
| `graph thread create "title"` | Create a thought thread | `graph thread create "Passkey auth design" -p 1` |
| `graph thread park <id>` | Park a thread | `graph thread park abc123` |
| `graph thread done <id>` | Mark thread as done | `graph thread done abc123` |
| `graph thread assign <cap> <thr>` | Assign capture to thread | `graph thread assign cap123 thr456` |
| `graph thread` / `graph threads` | List active threads | `graph threads --all` |
| `graph set list` | List all known set_ids visible to caller | `graph set list` |
| `graph set members <set_id>` | List resolved members of a set | `graph set members dashboard.agent-actions` |
| `graph set show <id>` | Show a single Setting in detail | `graph set show eb54d2c6-8d` |
| `graph set read <set_id> <key>` | Resolved effective payload for a member | `graph set read dashboard.agent-actions bead.dry-run-implement` |
| `graph set schema <set_id>` | Print the registered schema for a set_id | `graph set schema dashboard.agent-actions` |
| `graph set example <set_id>` | Emit a stub JSON payload for a registered schema | `graph set example dashboard.agent-actions` |
| `graph set add <set_id>#<rev> --key <key> --from <file>` | Create **or update** a base Setting — writes the whole payload, upserting in place when the key exists | `graph set add dashboard.agent-actions#2 --key bead.ask-question --from action.json` |
| `graph set override <id> --inline '{...}'` | Patch selected fields of an existing Setting, leaving the rest alone | `graph set override 40d144a4-b5 --inline '{"image":"session-bench-harness"}'` |
| `graph set exclude / deprecate / remove` | Lifecycle commands | `graph set --help` for full list |
| `graph set find <noun>` | Search schemas by topic | `graph set find action` |
| `graph set migrate <set_id> --target <rev>` | Rewrite stored rows up to a target schema revision | `graph set migrate dashboard.agent-actions --target 2` |

When to read or author a Setting (e.g. dashboard actions, coordinator config, workspace policies), prefer `graph set` over hitting the dashboard HTTP API — it's faster, surfaces the schema, and gives you a stub via `graph set example`.

### Changing an existing Setting

Two ways, and picking the right one matters:

- **`graph set add`** when you have the complete payload. It upserts: the base row is updated in place, keeping its id and `created_at`. Re-running it is safe and is the normal way to revise a Setting.
- **`graph set override`** when you only want to change some fields. It writes a patch layered over the base; the resolved value is base + patches, newest patch winning per field.

Two rules that will otherwise cost you an hour:

- **Never override an override.** Only patches attached to the *base* are applied. Aim at the base (`graph set show <id>` reports `supersedes`) or at the newest override, which is retargeted to the base for you. Overriding an older, superseded revision is refused.
- **Verify what resolved, not what was written.** A write reporting success is not proof the value took effect — check with `graph set read <set_id> <key>`, or resolve it through the consuming code.

### Beads (`bd`)
| Command | What | Example |
|---------|------|---------|
| `bd ready` | Show beads with no blockers | |
| `bd show <id>` | Show bead details | `bd show auto-5kj` |
| `graph bead "title"` | Create bead with provenance link (preferred over `bd create`) | `graph bead "Fix X" -p 1 --source 8cdc1d85 --turns 286 -d - < desc.txt` |
| `bd dep tree <id>` | Show dependency tree | |
| `bd close <id> --reason "..."` | Close a completed bead | |

### Mock Dashboard (`dashboard-mock`)

Invoke as `python3 -m tools.dashboard.mock_server` or `./tools/dashboard/bin/dashboard-mock`.

| Command | What | Example |
|---------|------|---------|
| `dashboard-mock start` | Start mock server (self-daemonizing) | `dashboard-mock start --port 8082` |
| `dashboard-mock start --fixture <path>` | Start with custom fixture data | `dashboard-mock start --port 8082 --fixture /tmp/f.json` |
| `dashboard-mock stop` | Stop mock server via PID file | `dashboard-mock stop --port 8082` |
| `dashboard-mock status` | Check if mock server is running | `dashboard-mock status --port 8082` |

## Workflows

### When you discover something important during a conversation
```bash
graph sessions --all                          # refresh (107ms)
graph search "the key phrase"                 # find the turn
graph bead "Title" -p 1 \                     # create bead with provenance
  --source <src_id> --turns <N> \
  -d - < /tmp/desc.txt                         # use -d - for long descriptions (avoids shell quoting)
```

### When updating a living note
```bash
graph read <src_id>                          # body + open comments (the default)
graph read <src_id> --all-comments           # also include comments already integrated — needed for a synthesis pass
# Write a clean new version synthesizing everything
graph note update <src_id> -c - --integrate <cid1> --integrate <cid2> < /tmp/revised.txt
```

### When making surgical edits to a note
```bash
graph read <src_id> --save /tmp/notes/<src_id>.md   # export raw content
# ... use Edit tool on the file ...
graph note update <src_id> -c - < /tmp/notes/<src_id>.md   # push changes back
```

Note: `graph note` and `graph note update` auto-save to `/tmp/graph-notes/{source_id}.md`.

### Choosing a bead's harness and model at dispatch

Two independent levers decide *how* a bead runs. Both are set via **bead
labels** — there is no per-bead flag on `graph dispatch approve` (see
`graph dispatch approve --help`).

- **Harness** (`claude`, `codex` or `grok`) — selected indirectly. A bead label
  that matches a workspace's `dispatch_labels` routes the bead to that
  workspace, and the workspace's declared `harness` is used. A bead matching no
  workspace runs the rig default (`claude`).

- **Model** — selected with an optional `model:<name>` label so a simple bead
  can run cheap and a complex one expensive. Precedence, highest first:
  1. **bead label** — `model:opus`, `model:sonnet`, `model:haiku`, `model:opus-5`, `model:opus-5-5`, `model:opus-5-6`,
     `model:sonnet-5`, `model:fable-5`, `model:fable-5-1`, `model:fable-5-2`, `model:haiku-4-5`, `model:opus-4-8`,
     `model:sonnet-4-6`, or a full model id. Family aliases are pinned to a
     version; `opus` follows `DEFAULT_OPUS_MODEL`, which moves only when the
     operator switches the default Opus. Wins over
     everything.
  2. **workspace model** — the model declared on the bead's workspace.
  3. **built-in default** — `DEFAULT_OPUS_MODEL` for claude, resolved in
     `agents/session_launcher.py`; codex and grok run their CLI's own default
     when the workspace declares none.

  With no `model:` label a bead inherits its workspace's model, or the default
  when the workspace declares none. An **unknown `model:` value fails the
  dispatch** (naming the label) rather than silently running the expensive
  default — add the alias to `MODEL_ALIASES` in `agents/dispatcher.py` if you
  need a new one. The label is forwarded as `--model` through
  `start_agent` → `launch.sh` → `launch_session_cli`; see the Dispatch
  Lifecycle note `c706c9f3-5a8`.

### Grok (xAI Grok Build) workspaces

`harness: grok` runs xAI's Grok Build CLI (`grok`, npm `@xai-official/grok`)
in the session container. It reads the same `~/.claude/CLAUDE.md` primer,
`.claude/skills` and `.agents/skills` the other harnesses use, and the
dashboard tails its ACP transcript (`~/.grok/sessions/<cwd>/<uuid>/updates.jsonl`)
through the shared session viewer. Where its requests go is the workspace's
`env`:

| Mode | Workspace `env` | What the launcher does |
|------|-----------------|------------------------|
| first-party xAI | `XAI_API_KEY: credential:<key>` (or nothing, if the operator's audited vault holds `grok.api-key`) | passes the key; `model` is an xAI id such as `grok-4.6` |
| OpenAI-compatible gateway | `GROK_GATEWAY_BASE_URL`, `GROK_GATEWAY_API_KEY: credential:<key>`, optional `GROK_GATEWAY_MODELS` (comma list) | writes a per-session `config.toml` catalog, signs Grok in through `autonomy-grok-auth`, passes `-m <catalog key>`; `model` is the gateway id such as `x-ai/grok-4.6` |

Every launch runs `grok --trust --always-approve` (folder trust is what makes
Grok load project instructions and skills). Design and verified CLI facts:
graph note `7d172e94-4f3`.

### Key References

Read these graph notes to orient — use `graph read <id>` to load any of them.

| Note | ID | What it covers |
|------|----|----------------|
| Signpost Index | `38c10838-094` | Master index of all architectural notes — start here to find anything |
| Host Operations Protocol | `098a5407-39d` | Verification protocol, service management, merge handling, CrossTalk |
| Bead Polishing Protocol | `f6c6c43e-24a` | How to formulate and refine beads before dispatch |
| Note Revision Protocol | `843a8137-3c7` | How to update graph notes (versioning, comment integration) |
| Dispatch Lifecycle | `c706c9f3-5a8` | State machine, failure classification, recovery, merge flow |
| Testing Architecture | `527150ad-743` | L1/L2 test tiers, validation patterns |
| Design Studio Guide | `225a4af7-ee5` | Fixture states, responsive patterns, design-to-production workflow |
| Compose node code update | `6b998890-3ce` | Updating code on the trial: the exact commands, and why `docker exec` without `-u autonomy` corrupts ownership |

### Updating code on a Compose node (the trial)

The node's code is the `autonomy-code` volume at `/app`, and the dashboard
hot-reloads from it, so updating the checkout **is** the update — no restart.
Full runbook and recovery steps in `graph://6b998890-3ce`. Two rules that have
now been rediscovered twice:

- **Always `docker exec -u autonomy`.** Without `-u` the exec runs as root, and
  a `git reset --hard` rewrites `.git/objects`, the refs, and every restored
  file as `root:root` in a tree owned by `autonomy`. Nothing fails loudly; the
  next git run as the app user does.
- **`data/uploads/.gitkeep` is tracked on purpose** (`auto-j3oj3`). A checkout
  without it gives runc no mount point inside the read-only `/workspace/repo`
  snapshot and kills every session launch. A reset that restores it is correct
  — never delete it as stray.

```bash
git bundle create /tmp/master.bundle master   # the node has no git remote
docker cp /tmp/master.bundle autonomy-trial-dashboard-1:/tmp/master.bundle
docker exec -u autonomy autonomy-trial-dashboard-1 sh -c \
  'cd /app && git fetch /tmp/master.bundle master && git reset --hard FETCH_HEAD'
```

### Before working on a bead — get the full primer
```bash
graph primer <bead-id>                        # description + pitfalls + provenance turns
# Read the primer BEFORE writing code — pitfalls often contain exact solutions
```

### Before creating any bead — research first
```bash
graph search "topic" --limit 10               # mine the graph for context
graph read <src_id> --max-chars 3000          # read full sources
# THEN create the bead with informed context
```

### Search heuristic — when widening hurts
Start with the single highest-signal term. Multi-term queries and `--or` widen the candidate set and tend to score the obvious hit *down* in the relevance ranking, not up. If a multi-term AND query has no hits, the interactive CLI automatically shows clearly labelled any-term fallback results; quoted phrases and `--json` stay strict. If the result you want is buried, scope before widening: `--type session` / `--type note` / `--only-org <slug>` / `--tag <tag>` all compose. Search output is compact by default (one excerpt per source); use `--verbose` only when you need every matching excerpt.

### Checking human attention trail
```bash
graph attention --last 20                     # recent human input
graph attention --search "keyword"            # find when user discussed something
```

### Session self-management
```bash
graph set-label "topic description"                        # working title
graph set-topics "Status line 1" "Status line 2"           # card status lines
graph set-role researcher                                  # session role
graph set-nag --interval 10 --message "Check in"           # idle nag
graph set-nag --dispatch                                   # notify on every dispatch completion
graph set-nag --off                                        # disable idle nag
graph set-nag --dispatch --off                             # disable dispatch nag
graph crosstalk send <session> "message"                   # send message
graph crosstalk send <session> -c - < /tmp/msg.txt         # pipe long message
graph crosstalk broadcast "message"                        # send to all live sessions
graph sessions --status                                    # live-only status table
graph sessions --status --topics                           # same, with topic lines under each row
graph sessions --since 12h --status                        # include dead sessions active in the last 12h (post-mortem)
```

## Environment

- Python 3.12 via `.venv/`
- Go tools in `~/go/bin/` (`bd`, `dolt`)
- WSL2 on Windows, browser visible via WSLg (`DISPLAY=:0`)
- Key packages: `scrapling[all]`, `markdownify`, `beautifulsoup4`
- File handoffs between container and host sessions go through `/workspace/output/` (container) → `data/agent-runs/<session-name>/` (host). See the "File handoff to host-side tools" block in `agents/shared/terminal/CLAUDE.md` for details.

## Testing convention

Always tee test output: `pytest ... 2>&1 | tee /tmp/test-results.txt`. Never re-run to re-read.

## Conventions

- This repository is public, and everything in it is for everybody who installs the software. A script for one person, one site, one account or one machine doesn't belong here, also with nothing private in it: ask your coordinator where it goes
- Tools live under `tools/<name>/` with a `TOOL.md`
- Design docs and research go in `musings/`
- Agent prompt templates go in `agents/`
- Extracted data goes under `data/<source>/`
- Work tracking via `bd` (Beads) — all tasks are beads
- Every bead carries an `org:<slug>` label (`org:autonomy`, `org:anchore`, …). Orgs with a provisioned tracker dir (`data/.beads/orgs/<slug>/`) get their own database on the shared Dolt server; others share database `auto`. See graph note `74e2b864`
- Research before building — mine the graph for context before creating beads
- Scoped agent access via `GRAPH_SCOPE` env var and `graph-<project>` wrappers
- Set your session label when starting a new topic: `graph set-label "topic description"`

## Naming: Design Studio (formerly "experiments")

The Design Studio was previously called "experiments" in the codebase.
- URL: /design/{design_id} (was /experiments/)
- API: /api/design/ (was /api/experiments/)
- CLI: graph ui-design (was graph ui-exp)
- Data: design_id (was series_id), revisions (was sibling_ids), revision_seq (was series_seq)

If you encounter "experiments", "series_id", "sibling_ids", or /experiments/ in code or docs, these are stale.
