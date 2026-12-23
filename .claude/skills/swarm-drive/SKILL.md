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

**From a container session** (your own `CROSSTALK_TOKEN` bearer, `-H "Authorization: Bearer $CROSSTALK_TOKEN"`, `$GRAPH_API`), the create needs no operator authority but is narrower: only a workspace of **your own organization**, here or on a runner it declared (`"machine"`), a child of your own harness reopens **your own account**; a child of another harness (e.g. a Claude coordinator launching Codex validators in `autonomy-codex`) gets that harness's normal account selection from the machine's vault. `account`, `account_org`, `alias` and `credentials` in the body are refused (`credential-not-selectable`). A session started on a runner from a member's carried credentials launches children only on that runner. Fleet machines still need the operator.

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
16. UI goes through the design-studio skill and the Design Studio Guide (graph://225a4af7-ee5), never a builder's quick mock. The design is the production UI verbatim, built from the real template and its existing pattern after a prior-art pass on that pattern's history. It has no in-design state tabs, labels or explanations, and it reaches every state through fixture states in the Studio's picker. The coordinator renders it (agent-browser with its own bearer) and checks every state before the operator sees it. Nothing with UI lands before the operator accepts the design. Tell the merge coordinator so in the landing request, and hold it if it lands anyway. On 2026-11-20 three mocks reached the operator unread: a generic form instead of the Membership page, a card line with stray glyphs, and a table with no rows. The card line had already landed on master.
17. Never forward to the operator anything you have not looked at yourself: a design, a report, a screenshot, a claim of what a builder did.
18. Put an operator question about one case as the general rule it decides. "Is a host a vault reader?" was asked and recorded as a yes/no about one role. The decision note then said "exclude host:serve", both review passes traced the hard-coded exclusion to that note and passed it, and the operator rejected it: vault access is a configurable property of every role (the content contract's "content-granting role"). Reviews trace against the decision note, so a wrongly framed note passes every gate. The framing is the coordinator's responsibility.
19. A test needs a stated requirement or an observed failure behind it (the operator's rule that complexity needs a justification covers tests). A mutation that survives is a finding to judge, not an order to write a test. Review passes flag tests that guard only a hypothetical case, and those are deleted. A failure may be called "pre-existing" only with a two-run identity diff on unmodified master and a tracked item naming its mechanism (2026-11-20: auto-veemd, auto-0klyc had none until then).
20. Idle workers with open work are the coordinator's to find. A builder's background run finished at 04:07 on 2026-11-20 and the swarm sat idle for about 2.5 hours, because the completion notice never reached the builder and the coordinator was waiting on reports. Each heartbeat, check `graph sessions --status` against the open queue, and `graph tail` any builder that is idle with work outstanding. Builders check their own background runs.
21. When sessions die, read the evidence before theorizing: the dashboard log's `session_monitor: tmux missing/dead` WARNING lines, and `<run dir>/.exit` (exit code and time, written since 7df173f5c). Without them, the cause is unknown. Say so, add the logging, and keep going (the operator, 2026-11-20). Don't spend an hour on theories.
22. Keep dependent branches on one base. When lane B builds on lane A, B rebases onto A's tip (or master once A lands); don't cherry-pick pieces between them, and don't build from scratch merges. A host image built from a tree older than master would have stripped the anti-spoofing rule from SJC-3's live firewall, because the host service reapplies its own firewall copy at every start.
23. A rebase that resolves conflicts by changing behavior needs its own review and validation of those resolution commits. On 2026-11-20 one resolution turned a call positional, so the guest shutdown silently never ran. Another added handling that no test covered.
24. Tell the operator exactly what blocks: name the one decision that stops progress, and don't list optional or later items as blockers. A list of "waiting on you" items that aren't blocking reads as stalling.
25. CrossTalk to a session on another machine needs `@<machine>` (for example `host-1016-223939@Home`). Without it the send fails with "target session not found", which does not mean the session is dead.
26. A session in another org can't read your run dir (the output API answers 404). Copy the file into the target's own run dir (`data/agent-runs/<session>-*/`) and tell it the path.
27. Ruling alone on a new protection is the operator's call (see "No imagined protections"). Even for a demonstrated hole fixed with an existing mechanism, say so to the operator when ruling, and accept that they may want to have seen it first.
28. A Design Studio link opens the revision named in its URL, and a design's id is its FIRST revision's id (design_studio/page.js: iterIndex = revisions.indexOf(revisionId)). A link to the design id therefore shows the oldest, usually rejected, draft. Hand the operator the LATEST revision's URL (/design/<revision id>), and before sending it, open that exact URL yourself with your own bearer and look: a revision that renders under the builder's driver can be blank through the viewer (doc.write script timing). On 2026-11-20 the operator was sent design-id links twice and saw the rejected mock both times; the real redesign was blank.
29. A UI change is witnessed through the operator's real entry path, never by rendering the component directly. The org_invite dialog passed its gate rendered directly and failed live: central-attention.js's SHARED_REVIEWS lacked its renderer id, so the operator got an August fallback panel nobody had ever seen. For approvals: Central's attention tile and auto-pop on the dashboard mock, through to the outcome. Runbook for a new approval kind: graph://f0aa5794-fe1.
30. An approval is granted only when its ceremony has completed. Recording the Grant before the unlock, mint or publish (copied from org_create) left Home holding "granted" with no invitation when the operator closed the unlock (2026-11-20 16:01). Order: unlock, do the work, then Grant; a granted approval whose work isn't done shows as needing attention, never resolved.
31. When the operator asks what a screen is, answer from what it did in their hand, not from its code comments. Calling a broken panel "a fallback" after it closed on them cost an hour of trust. Say "broken", say who added it and when (git log -S), and say what replaces it.
32. A script that raises operator approvals in a loop must stop on the first one that doesn't complete. raise-invites.sh timed out on the first approval and raised the second, which the operator saw as an unexplained new pop-up.
33. A service image is proven only by the real path it exists for, run end to end against the real peers; a build-time self-check proves only what it exercises. The host-service image passed its smoke and failed three times on the first real join: no `websockets` (the relay client), then no `tools/graph` (the ledger store's writer), each hidden behind a bare `except` that reported 'channel unavailable'. Before a first real run: list the paths the service will take (connect, claim, bootstrap, record, serve), make the self-check execute each one against stand-ins, and make every `except` name the step and the exception class. Then expect the first real run to find the next gap, and budget for it.
34. A consumer's failing test is a finding against the change, never "an incompatible fixture". The validator ran A4.11's end-to-end join against the org-id change, saw it refuse, called the fixture incompatible, and passed the commit; the coordinator landed it without the run's result; it broke master and was reverted (2026-11-20 17:07). Gates run the direct consumers of a changed module, a consumer failure blocks unless it fails identically on the unmodified parent, and a landing merges only on a zero-failure run.

35. When the operator says they saw something, look at it before answering. Asked whether a second prompt for SJC-3 had come, the coordinator answered "No" from the labels of the approvals it had raised; Home's ledger then showed two second SJC-3 invitations minted at the moment of the tap by yesterday's re-popped approvals (2026-11-20 17:39). Read the dropbox screenshot and the real records (the approval, the ledger, the feed) first; an answer about what the operator saw is a claim about the system, not about your own actions.
36. Check which code executes an approval before raising it. The coordinator's own dashboard (SJC-2) had never been deployed since the session started; approvals raised there minted host codes with a defect fixed on Home hours earlier (17:30). Before an operator tap, `git -C /app log -1` on the desk that will execute it, and compare with the landing you depend on; a landing on master is not a deploy.
37. Silence is not serving. A host whose refusals stopped and holds a registry connection was reported "serving"; Home's launch picker then said unreachable: member-message-not-negotiated (17:51). The proof of a tunnel is a call through it from the consumer's side; until that call succeeds the state is "no longer refused", nothing more. If success has no log line, that is a bead, not an inference.
38. Design Studio designs live on the machine where they were made and in their author's org. A builder on SJC asked for the operator's Identity design and got 404 (17:45); the files came from Home's host terminal through its run dir, and the revision goes back the same way to be appended to the original design_id — never republished under a new title.
39. A container session cannot write another session's run dir; the host terminal relays files (a builder asked to write into lane 1's dir and could not, 17:35). Plan handoffs through /workspace/output of the producer plus a copy by the host terminal, and say so in the assignment.
40. An operator approval with a short expiry is raised only when the operator is known to be watching, and announced in the same minute: the SJC key request expired unanswered (17:47) because it went out while the operator was reading something else; the re-raise on their word was answered.

41. Evidence from the wrong process is not evidence. "No organization delegate on this node" came from a docker-exec python process where the audited vault is cold; the dashboard worker had the delegate all along (17:55). Before concluding from a one-off script, ask whether the thing it reads is only warm inside the service; prefer the service's own log, route, or a fixture that reproduces the worker's conditions.
42. Never attribute an event to the operator without the record. The 17:29 checkpoint advances were credited to "your sign-on"; Home's [unlock-maintenance] log showed no unlock that day — the worker's delegate had published on an invite append. A claim about what the operator did is checked against the artifact that action leaves (the ceremony report, the approval decision, the POST), never inferred from timing.
43. A fix's own "not covered" line is a prediction to test against the live system before gating. The ledger-pull commit excluded "a host disconnected when a checkpoint lands"; SJC-3 had been disconnected for an hour and every rebuild restarts from a hello (18:02). Read each exclusion against the current state of the machines the change is for; an exclusion that describes them is a finding.

44. A new or changed route runs the route-table invariant tests before its gate. The ledger-pull route passed its named suites and "route walkers" and was blocked at Home's full suite by test_session_relay, which pins which caller kinds any remote route admits (18:33). Validators run every test that quantifies over the route table (session relay kinds, auth middleware, ingress) whenever a Route is added or changed; the builder then amends such a test to state the new rule explicitly, never deletes it (pitfall 34).

45. Run the real user path once, unwitnessed, before the witnessed demonstration. The first real microVM launches from Home hit three defects nobody's suite could show — a grant check with no clock tolerance against a WSL2 clock, a 30 s start deadline that covered a whole bundle upload, a channel record out of sequence — all in the first minute of the demo (18:39). A dry run of the exact calls on the real hosts, with logs read on both sides, costs minutes; finding the same in front of the operator costs the demonstration. Measure what the path moves (bundle bytes, rates, clocks) and log it before claiming the path exists.

46. A deadline measured at a local handoff is not a deadline on the peer. The upload-deadline fix timed "35 s after the body's end" from the moment the dashboard handed its last piece to its own connector process, whose queue is unbounded; the host was still receiving for another 50 s, Home gave up, retried the same operation and corrupted the upload (19:10). Gated with a transport fake that delivered synchronously. When a change bounds time across a process or network boundary, the test's transport must buffer and lag like the real one, and the validator asks where the clock is read relative to the bytes the peer has actually received.

47. The dry run and the demonstration use a workspace that is NOT the platform itself. The first microVM session (autonomy-developer) could call the platform because its repository IS the platform; the second (widgets-ng) could not — its /workspace/repo was empty, which no earlier run could show (20:01). A path proven only with the platform's own workspace is proven for one workspace. Pick the demonstration's second case from another organization with another repository layout, and read what the guest actually has (ls, env) before calling it a session.

48. A landing is not done until every clone that launches from it has moved. Home's landings went onto the live checkout for a day while the managed clone's master (the base every autonomy-developer session, VM or worktree, is bundled from) stayed at the previous night's commit; the first VM session of the platform workspace ran a graph CLI older than the fix it needed (20:38). The peer-update script moves clone + synced-source marker on peers; nothing did on Home. A landing procedure names every ref a launch reads and moves them all, and the base selection should refuse a clone behind the checkout it serves.

49. A UI is specified before it is mocked: every state the screen can be in, and for every control on every state, what it triggers, what changes, what the operator sees next, what failure looks like, and how a two-step control is cancelled. The profile mock reached the operator with a Forget → "Confirm forget" that had no Cancel and no stated semantics; "one line per element" requirements are not a specification (2026-11-21 19:57). The operator reads the specification, not the mock, to judge whether the UI is thought through; a mock state exists for each row of it.

50. A relayed fact is answered in the context the operator asked about, in plain words. Asked what a status line in the signed-in profile sheet can show, the coordinator forwarded a builder's full table including locked and not-signed-in states that can never appear there, and wrapped a one-sentence fact ("the button is a sign-on; the error clears at the following one") in jargon (2026-11-21 20:00). Before forwarding, strip what cannot occur in the asked context and rewrite in the operator's words; an answer that shows no understanding of its own context ends the session that produced it.

51. Never put a command in backticks inside a double-quoted shell string. Three times in one day the coordinator's `graph crosstalk send "... `graph org remove X` ..."` ran the command on its own node instead of quoting it; the third time it was a destructive verb that only failed because the target org was armed or absent (2026-11-21 20:18). Messages that mention commands are written to a file with a quoted heredoc and sent with `-c -`; a message string is never double-quoted when it contains a backtick or a $.

52. Know which machine the terminal is on before attributing a measurement or deciding who can act. The coordinator reported a 75 ms "Home to relay" round trip that was measured from its own container on SJC-2, and spent a day waiting for an SSH key tap to deploy SJC-2 while sitting on SJC-2's live code volume with the Docker socket (2026-11-21 21:17). At session start, and before any claim that names a machine, read the host's hostname (`docker run --rm -v /:/host:ro alpine cat /host/etc/hostname`) and the session table's `@machine` suffixes; a session without a suffix is local. A host terminal deploys its own node by fast-forwarding the live checkout from the coordinator's verified master bundle, as `-u autonomy` inside the dashboard container.

53. `bd dep add A B` means A depends on B, so a child defect goes on the parent's side: `bd dep add <parent> <child>`. Two child beads were filed depending on their parent; the first close was refused as "blocked by open issues" and the correction produced a cycle before the second edge was fixed (2026-11-21 21:21). Check `bd dep tree <parent>` once after filing.

54. "The full suite passed" names its roots, and the gate's roots are every tests directory under tools/ and agents/. Home's merge coordinator gated a day of landings (sign-in, forget, fleet roster, member renewal) on eight roots while about 380 test files elsewhere (fleet_sync, registry, relaykit, ledger, storagekit, idkit, the dashboard plugins, swarmkit) never ran; the registry change was the only one whose own suite was run, and only because the coordinator noticed its path was missing (2026-11-21 22:02). A landing report states the roots and per-root totals; the coordinator's root list is enumerated from the tree (`find tools agents -type d -name tests`), never hand-kept; the validator's rg-discovered consumers stay on top of it, not instead of it. When a gap is found, the missing roots run at the current tip AND at the base before the gap's landings, so a break is attributed to a landing.

55. A scoped validator gate is not the landing gate, and the suites that catch cross-cutting breaks are named, not discovered. In one evening four changes passed their scoped Codex gate and were held by the coordinator's all-roots landing gate: a create-org screen the behavioral sweep clicks (founding rebuild), a renamed function keyreg's registry.yaml anchors, a time constant outside clock.py (test_clock's invariant), and a shared helper (cross_org.list_org_slugs) whose 42 importing tests nobody ran (2026-11-21 22:28 to 2026-11-22 00:00). The validator's selection always includes: every rg-discovered importer of a changed function or module; tools/dashboard/tests/test_behavioral_sweep.py and tools/network/keyreg/tests for any change under static/js or to an anchored file; tools/network/tests for any change under tools/network; and the full suite of the package changed. The landing gate stays every tests dir regardless.

56. Every new or changed route states who may call it, and is compared with its nearest sibling that writes the same store or kind of secret. A route storing the founder's sealed org recovery key passed a Codex gate that had "audited the Settings notes", and the coordinator's review found it took an org-bound session bearer and upserted the operator's personal store keyed by public genesis fields: any member could destroy the only recovery factor (2026-11-22 00:26). The sibling that stores the sealed org root began with require_global_api_authority. The validator's report names the authority check of each route touched and its sibling's; less authority than the sibling for the same kind of write is a FAIL; a write of a sealed key refuses to replace an existing row unless byte-identical.

57. Build the fast loop first. Every fix needs a deploy, and in Session microVMs M2 one agent change cost over an hour of image rebuilds until the loop was cut to 31 s on the second day (2026-11-29). The first deliverable of any runtime work is a one-command deploy plus a real acceptance run, measured, under five minutes; until it exists, each defect costs a full rebuild.

58. Keep the task's goal and acceptance criteria written down (a task file in /workspace/output) and check every action against them. In M2 the coordinator drifted from "optimize the image rebuild" into queue management and side requests, and accepted the waste it was there to remove (2026-11-29 21:40). A new request gets a short answer and a return to the task, or a question to the operator about which comes first; never a silent switch.

59. Never act on another workstream's builds, sessions, folders or leases without its owner's go-ahead (reading is fine), and never publish a change that restarts a service while you have been told work is running on it. In M2 the coordinator stopped another lane's image build against its owner's written word (21:42), stopped a refresh mid-bake and broke the next builder build (21:59), and restarted a host service that orphaned a retriggered build it had been told about (01:14). Before any publish that restarts a host service, `hostsvc list` for golden-build VMs and hold if any run.

60. Say how long a step will take before running it, from a measured basis, and when it runs over, say why. The operator should never have to ask what the swarm is waiting on.

61. Every identifier in a message comes from its source at the moment of writing: commit ids from `git rev-parse`, session names from `graph sessions --status`, times from the log line. A typed placeholder commit id reached the coordinator twice in one evening (2026-11-29 22:14, 21:50).

62. Before calling a fake-backed suite green, name the real-system fact each fake stands in for and check it once on the real host. In M2 tests passed against a fake host that answered git (the host service has none), against ZFS that never invalidated a resized volume (it emptied a commit's files), and against fixtures missing a field every real launch records; each was found only by the first real run.

## Proof this works

First live run, both beads cross-model validated (Opus built → Codex validated):
- A1 (crypto): Opus shipped 124 green tests — **Codex validation found a real I7 revocation-retention violation self-review missed**; builder fixed it with a pinning regression test; Codex re-attacked and confirmed (129 tests, proved, merged).
- H1 (portability): Opus built; Codex independently applied the patch, reran full acceptance (181 tests) and its own attack probes (proved).

Note the correction the operator forced mid-run: H1 was first "validated" by the coordinator alone — that does NOT count. It was re-run through Codex for a real different-model check. Cross-model review caught a bug an all-Opus process would have shipped; that is the reason the swarm exists, and why the coordinator's own check never substitutes for it.