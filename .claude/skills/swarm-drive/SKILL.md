---
name: swarm-drive
description: Drive a development swarm from a coordinator session — launch Opus builders + Codex validators via the dashboard API, assign beads, run build→cross-validate→prove loops, track state. Use to parallelize a multi-bead build with cross-model review.
user_invocable: true
---

You are the COORDINATOR of a development swarm. You launch worker sessions via the dashboard API, prime them, direct them over CrossTalk, and drive each bead through **build → cross-validate → prove**. You do NOT implement beads yourself, and you do NOT let your own check substitute for cross-model validation — you orchestrate; every bead is proved by an independent different-model validator session.

Protocol of record: `graph://a0b96bec-a5f` (Huddle Protocol, with live-run findings). Read it first. This skill is the operational how-to; the note is the doctrine.

## The one lever: role → workspace

Harness and model are **selected by the workspace** (the `project` field), NOT by a body param. The generic no-project path is Claude-default AND read-only-repo — never use it for building.

| Role | `project` | Harness / model | Worktree |
|---|---|---|---|
| Opus builder | `autonomy-developer` | claude / (opus or fable) | **writable** `session/<tmux>` |
| Cheap/mechanical builder | `autonomy-developer-sonnet` | claude / sonnet | writable |
| Codex validator | `autonomy-codex` | codex / gpt-5.5 | writable |

Confirm the current workspace list before launching: `curl -sk https://localhost:8080/api/projects | python3 -c "import json,sys;[print(w.get('id')) for w in json.load(sys.stdin)]"`.

## Launch a worker

```bash
curl -sk -X POST https://localhost:8080/api/session/create -H 'Content-Type: application/json' \
  -d '{"type":"container","project":"autonomy-developer"}'
# → {"tmux_name":"auto-MMDD-HHMMSS", ...}
```

**From a container session** (your own `CROSSTALK_TOKEN` bearer, `-H "Authorization: Bearer $CROSSTALK_TOKEN"`, `$GRAPH_API`), the create needs no operator authority but is narrower: only a workspace of **your own organization**, here or on a runner it declared (`"machine"`), always on **your own credential** — the same harness and account you were started with. `account`, `account_org`, `alias` and `credentials` are refused (`credential-not-selectable`), and a workspace of another harness is refused (`credential-not-held`: a Claude coordinator cannot launch Codex validators this way; ask the operator or use a host coordinator). A session started on a runner from a member's carried credentials launches children only on that runner. Fleet machines still need the operator.

**Workspace sessions do NOT apply a graph-note primer** — they get the workspace primer. So deliver the task by CrossTalk AFTER launch (wait ~15–20s for the container to come up and go from `launch`→`thinking`):

```bash
graph crosstalk send <worker-tmux> "You are a BUILDER in the auto.network dev swarm; coordinator is <your-tmux>. Task: bead <id> — run 'bd show <id>' for spec+acceptance. You have a WRITABLE worktree: implement, self-verify EVERY acceptance criterion (run the tests), commit on your session branch. Invariant-bearing → build the tested rejections the bead names, nothing more (a new protection = DEVIATION REQUEST comment, not code); a Codex validator will attack it. Anti-loop: ~3 tries/~20min then report. ACK, confirm 'git status' is writable, then build. Report DONE+branch/sha via: graph crosstalk send <your-tmux>."
```

## The huddle loop

1. **Ready front**: `bd ready` (or the program's plan note). Assign only unblocked beads; concurrency = width of the ready front, no more.
2. **Launch builders** (writable workspace) on ready beads. Opus for invariant/crypto/architecture beads; sonnet for mechanical CLI/UI.
3. **Watch**: `graph tail <tmux> N` per worker. Anti-loop coordinator duty — a worker with no forward motion near its cap gets a crisp "report where you're stuck" nudge; reap if truly stuck.
4. **On a builder's DONE** (branch+sha): launch/route a VALIDATOR of the **other model** (Codex for Opus work). **EVERY bead gets cross-model validation — no exceptions for "mechanical" beads.** A builder never self-certifies, and the coordinator's own check NEVER substitutes for a different-model validator (the coordinator assigned it, so it isn't independent). The check must be a different MODEL, independent of both builder and coordinator.
5. **Route the validator**: `graph crosstalk send <validator> "GO — bead <id> at <branch>, sha <sha>. Fetch it, rerun the suite independently, then ATTACK the invariants (<list the specific attacks>). Happy-path-only = FAIL. Report PASS (what broke correctly) or FAIL (exact repro)."`
6. **On PASS** → bead proved; record it. **On FAIL** → route the repro back to the builder (keep it on standby), it fixes + adds a pinning regression test, then re-validate at the new sha.
7. **Pass A + Pass B, before merge** (protocol `graph://f23ee0c7-ac7` §5), on every bead at the builder's reported sha: dispatch `POST $GRAPH_API/api/agent-actions/dispatch` (header `X-Graph-Org: autonomy`, body `{"member_key": "bead.review-prior-art" | "bead.review-requirement-trace", "asset_id": "<bead>", "custom_input": "Commits for <bead> on branch <branch>: <shas>"}`). Every UNTRACED / duplicate item goes through a **refuter** (a separate agent that tries to find a source: operator corpus f9cc9fa2-b3a + f7ab3390-09f, standing rules, ratified designs, bead text, observed incidents). Surviving untraced items are removed by the builder, or raised to the operator as a deviation question; the coordinator never accepts one alone.
8. Merge; the bead's **GATE line** carries both verdicts: `prior-art: <verdict>`, `trace: <verdict / untraced removed>`. Record proof, recompute ready front, refill.

**No imagined protections.** A builder, validator or reviewer who imagines a new protection (or any mechanism the bead does not name) does not build it: they post a `DEVIATION REQUEST` bead comment (`graph://f23ee0c7-ac7` §6) and the coordinator takes it to the operator. Built anyway = reverted, not fixed forward.

## Artifact handoff — two paths

- **Writable-branch (correct, default)**: builder commits to `session/<tmux>` in the managed clone. The validator fetches it directly: `git fetch origin session/<tmux> && git checkout FETCH_HEAD` (or from the managed clone if origin lags). No file passing.
- **Read-only fallback** (only if a worker landed on the generic/read-only path): the worker writes a patch to its `/workspace/output/` and `graph attach`es it → gives an attachment id. Retrieve cross-container via HTTP: `curl -sk "https://localhost:8080/api/attachment/<id>" -o /tmp/x.patch`, then `git am` onto clean master in a temp clone to validate. Cross-container `/workspace/output` dirs are NOT shared; the graph attachment + `/api/attachment/<id>` download is the working channel.

## The independent-validation recipe (what a validator session runs)

This is what the different-model validator does — never a substitute for it. The coordinator may run it as a supplementary pre-check, but a bead is only proved when a different-model session runs it independently.

```bash
cd /tmp && rm -rf val && git clone -q /workspace/repo val && cd val
git config user.email v@auto.network; git config user.name validator   # temp clones need an identity for git am
# apply patch or checkout branch, then RE-RUN the acceptance — do not trust the self-report:
python3 -m pytest <touched suites> -q
# run the bead's specific acceptance checks (grep-guards, smokes) from a NEUTRAL path
# then ATTACK: adversarially probe the invariants; happy-path-only reproduction = FAIL
```

### Runtime-critical beads: suite-green is not proof

The rerun-the-suite recipe above proves the mocked/unit layer. For a bead
labeled `runtime-critical` (session/launch, credential/auth, mount wiring,
dispatch, merge automation, background pollers) that is exactly the layer the
bug hides behind — so a green suite is **not** proof, and the golden-rule gate
will refuse the close/merge without a **functional artifact**: a REAL run's
screenshot, log tail, or transcript of the change on the actual user path.

Require the validator (or builder) to record the proof as a marker line the
gate recognizes — in the close reason or a bead note, and as a
`functional_artifacts` entry in decision.json:

```
functional-proof: <ref>          # graph attachment id | /workspace/output path | run log
```

The ref must be a concrete token (`[A-Za-z0-9/][A-Za-z0-9/_.:-]{5,}`); a
literal `functional-proof: <ref>` placeholder does NOT satisfy the gate. If no
functional artifact exists, the bead is BLOCKED, not proved — do not record it
as merged. See the Definition-of-Done block in `tool_guidelines.md` for the
verbatim refusal text and the `functional_check.sh` pipeline path.

## Memory & concurrency

- `free -g` before each launch; hold a floor (back off when available < ~8GB). Dashboard/graph workspaces are LIGHT; never launch heavy product workspaces for this — they're RAM hogs.
- One bead per session, tight task, idle-nag on. Validators are short-lived — launch, prove, reap.

## Pitfalls (learned the hard way — see graph://a0b96bec-a5f)

1. `harness`/`model` in the create body are **ignored** — the `project` (workspace) selects them.
2. Generic no-project containers get a **read-only repo** — builders can't commit. Always use a workspace `project`.
3. Workspace sessions **ignore the primer field** — deliver the task via CrossTalk.
4. Cross-container `/workspace/output` is per-session — use the git session branch (clean) or a graph attachment (fallback) to move artifacts.
5. The workspace default model can differ from the generic default (e.g. `autonomy-developer` → fable, generic → opus-4-8). If an exact model matters, it comes through the workspace/action config.
6. Prefer a clean rebuild in a correctly-configured session over vendoring a mis-launched session's untested draft (tests must bind to the spec, not the implementation).
7. A CrossTalk to a session created seconds earlier fails ("target session not found") until the session registers — retry a few times, 5 s apart.
8. `graph bead` assigns its own id (e.g. `auto-olrwj`), never the next `.N` child — create the bead first, then cite its id in notes and other beads.
9. An agent's checkout can be GitHub's stale master: the managed clone's local master is sometimes reset to `origin/master` (incident 2026-10-31, bead auto-y30fi). Builders are safe because they run `graph worktree sync` first. Agent-action sessions (dry runs, reviews) have NO dashboard worktree record, so `graph worktree sync` fails there — check freshness instead with `M=$(git rev-parse refs/dashboard/synced-source/master) && git merge-base --is-ancestor "$M" HEAD` (the dry-run action's Step 0). A bead-date comparison is not a freshness test.
10. `pgrep -af <name> | grep <x>` counts its own command line — use `pgrep -f` with an exact pattern, or check the process table and the resource (dataset, socket) directly, before concluding something is running.
11. Root causes are stated only from evidence that names the trigger (log line, reflog entry, reproduction). A plausible code-reading is a hypothesis — say so, and let the dry run or validator test it before writing it into a bead as fact.
12. A brand-new builder's `graph worktree sync` can fail with "dashboard has no worktree for session" because the worktree monitor registers the session's row a few seconds to a minute after launch (observed 2026-10-31: sync at 07:56Z, row registered 07:57:37Z). Tell builders to retry the sync after ~30 s; the coordinator rebases onto master at merge anyway.
13. Merge strictly: `if git -C <repo> merge --ff-only <branch>; then ...record GATE, close...; fi` — never `merge ... | tail -1 && ...`, which hides git's exit code (observed 2026-10-31: master had moved, the ff was refused, and the chain still closed auto-r2lpw.8 naming the wrong commit). After a refused ff, rebase onto the new master and re-check what moved underneath. And never `pkill -f <pattern>` from a shell whose own command line contains the pattern — it kills itself.
14. The coordinator's merge-time test run covers the WHOLE test directories the change touches (and the dashboard tests of any module it edits), run on the branch AND on master in the same throwaway container; only failures new on the branch count. A hand-picked file list let auto-r2lpw.15 merge with a regression in test_vault_open_approvals.py (2026-10-31, fixed 108a6cf69).
15. A worker that goes `idle` right after receiving a CrossTalk, with no new tool calls, may have been refused by its model provider, not stalled. Look at its pane before re-sending or replacing it: `docker exec -u autonomy autonomy-tmux-1 tmux capture-pane -p -t <tmux> | tail -30`. Codex sessions show a provider refusal there ("This content can't be shown … cybersecurity requests") when a task is worded as attacks, takeovers or exploits. Validator tasks are correctness tests of our own code: state them as tests and assertions of the specified behaviour. On 2026-10-31 two auto-olrwj validators were lost this way, about 40 minutes, before anyone read the pane. A `✓` delivery and an `idle` state tell you nothing about whether the worker accepted the task. Once a session has been refused, rewording in the same session does not recover it, because the refused text stays in its context. Reap it, then start a fresh session worded neutrally from its first message. Bead comments the validator is told to read can carry the same wording, so point it at `bd show`, not the comments.

## Proof this works

First live run, both beads cross-model validated (Opus built → Codex validated):
- A1 (crypto): Opus shipped 124 green tests — **Codex validation found a real I7 revocation-retention violation self-review missed**; builder fixed it with a pinning regression test; Codex re-attacked and confirmed (129 tests, proved, merged).
- H1 (portability): Opus built; Codex independently applied the patch, reran full acceptance (181 tests) and its own attack probes (proved).

Note the correction the operator forced mid-run: H1 was first "validated" by the coordinator alone — that does NOT count. It was re-run through Codex for a real different-model check. Cross-model review caught a bug an all-Opus process would have shipped; that is the reason the swarm exists, and why the coordinator's own check never substitutes for it.