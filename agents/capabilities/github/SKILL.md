---
name: github
description: GitHub source-control capability. Inspect branches, read PRs and reviews, watch merge-gates from inside the workspace.
---

# GitHub capability

This workspace has the GitHub CLI (`gh`) on PATH. The session holds no
GitHub token (no `GH_TOKEN` or `GITHUB_TOKEN`): GitHub reads and writes go
through the dashboard, which holds the member's token.

## What's available

- `gh` runs through the dashboard's gh broker (below)
- `git fetch` of the workspace's repositories goes through `fetch-origin`
- pushes go through `push-signed`

## Common operations

```bash
# Find the PR for the current branch
gh pr view --json number,url,title,state,headRefName,baseRefName

# CI results for the PR (exit 0 all passed, 1 a failure, 8 still pending)
gh pr checks
gh pr checks --watch                 # blocks until every check has finished
gh pr checks --json name,bucket,link,workflow

# List recent PRs
gh pr list --limit 10

# Read a specific PR
gh pr view <NUMBER> --json number,title,body,state,mergeStateStatus
```

## CI checks

The member's GitHub token is fine-grained, and GitHub gives fine-grained
tokens no access to check runs: `gh api repos/.../commits/<sha>/check-runs`,
`.../check-suites` and the `statusCheckRollup` field of `gh pr view` return
403. Read CI with `gh pr checks`, which the dashboard answers itself (auto-f8tm8,
`tools/dashboard/ci_checks.py`) from the sources the organization's
`autonomy.github.ci-source` row names for the repository, merged by the pull
request's head commit:

- `statuses`: GitHub commit statuses;
- `actions`: GitHub Actions runs and their jobs;
- `circleci`: CircleCI's API, with the read-only CircleCI token in the
  organization's vault entry `<org>:circleci.token`, which never reaches
  this session (a row names sources only, never a credential);
- `check_runs`: GitHub check runs, for a credential that can read them.

A repository with no row reads `statuses` and `actions`. `--watch` re-reads
every 10 seconds (`-i` changes it, to no less than 5) and is bounded to 10
minutes; run it again to keep watching. `--json` takes `bucket, completedAt,
description, event, link, name, startedAt, state, workflow`. `--template` is
not served, nor is `--required`: the member's token cannot read which checks
branch protection requires. A
failing job's log: `gh run view <run-id> --log-failed` for Actions, the
job's CircleCI link otherwise.

## After creating a PR — the binding is declared for you

The Worktrees dashboard previously auto-detected your PR by scanning
``gh pr list --head <branch>`` every 30s. That ran into rate limits,
ghost-commits on squash-merge, and stacked-PR ambiguity. The flow is
**declaration**: tell the dashboard which review covers which commit
range, and it fetches state by id instead.

`gh` in agent containers is a shim
(`agents/capabilities/github/bin/gh`); after a successful `gh pr create`
the binding is declared automatically **and CI tracking starts**: the
dashboard refreshes the PR on the Worktrees page and sends this session
one CrossTalk per PR when its checks finish (see "CI tracking" below).
Watch its trailing output — `✓ review binding declared` means you're
done; `⚠ PR created but NOT linked` means you must run the helper
yourself (typically the stacked case); it starts tracking too:

```bash
declare-review-binding.sh          # on PATH in agent containers
```

The shim runs `gh` through the dashboard (`bin/gh-broker`, auto-l3j2q,
auto-kwb7h): reads of the workspace's repositories (`gh pr view`, `gh pr
checks`, `gh api repos/...`, GraphQL queries naming `repository(owner:,
name:)`) and the pull-request loop (`gh pr create/edit/comment/ready/
review`) run there with the member's token; other writes wait for the
member's approval in Central; downloads land in the worktree. Other
repositories and `gh auth token/login/setup-git` are refused with a
message saying why. `gh auth status` names the account the dashboard uses.

The helper resolves the current branch's PR via `gh pr view`, derives
the binding key automatically, and prefers the PR's live `baseRefOid`
so stacked PRs pointed at another branch get the right base commit
without hand-written SHAs.

If you need to override the base explicitly, or force chaining off the
previous PR's cached head SHA, use:

```bash
agents/capabilities/github/bin/declare-review-binding.sh \
  --previous-review-id <PREVIOUS_PR_NUMBER> \
  <THIS_PR_NUMBER>
```

The helper writes a ``autonomy.worktree.review_binding#1`` Setting
keyed ``<SESSION>:<REPO>:<BRANCH>:<PR>``. The dashboard reads the
binding, fetches PR state by id over REST, and stops scanning the
branch — no more rate-limit risk.

## CI tracking — automatic on create and push

Once a PR is bound, the dashboard tracks its CI with no step from you:

* `gh pr create` (through the shim) binds the PR and starts tracking;
* every `push-signed` of a branch with a bound PR restarts tracking for
  the new head commit — amend, push, and the result comes back to you.

To start tracking by hand — after a push the dashboard did not make, or
when a 2-hour window has elapsed — run:

```bash
declare-pr-amended.sh               # on PATH; session, repo and token from the session
```

Either way the dashboard (``POST /api/worktrees/<SESSION>/<REPO>/refresh?nag_when_terminal=1``
for the helper):

* re-fetches PR + check-runs state and writes the cache (same as a
  manual Refresh click);
* arms the row's ``nag_when_terminal`` watch for 2 hours;
* schedules smart-cadence background polls (30s / 60s / 5min tiers)
  until each PR transitions to terminal or the 2-hour cap elapses.

When **any** PR's checks reach terminal (no ``running``/``pending``
checks remain), the dashboard sends one CrossTalk into the session:

```
You got merged review status: PR #303 — GREEN
All 4 checks passed.
```

…or, on red:

```
You got merged review status: PR #303 — RED
2 of 4 checks failed: build, lint
```

Stacked PRs each fire their own message. A subsequent push with a new
head_sha re-arms that PR's notification within the 2-hour window. If
nothing terminalizes by the cap, the watch silently disarms — never
an unbounded poll.

## Deterministic surface (for reference)

The Dashboard does not call `gh` argv directly. It calls typed operations
under the `source_control@1` contract that this capability implements:

- `source_control.review.read` — PR review state for the row's branch
- `source_control.review.refresh` — re-fetch review state on demand
- `source_control.gates.watch_set` — set merge-gate watch mode
  (`subscribed` / `ignored` / `default`)

These map internally to fixed `gh` invocations against the live container
backing the Worktrees row. You shouldn't need to invoke them manually
from inside the session — they exist for Dashboard composition.

## Limitations

- Per-PR notification subscription is not yet supported by `gh` natively;
  watch is implemented at the *repository* subscription level. PR-thread
  subscription is on the follow-up list.
- The capability assumes one repo remote per worktree row. Forks / multi-remote
  configurations need explicit `--repo owner/repo` overrides.

## When to use raw `gh` vs. the deterministic surface

- **Raw `gh`:** anything interactive or experimental from inside the session.
- **Deterministic surface:** anything Dashboard / Worktrees needs to render.
  Don't shell out from Dashboard code; import from
  `agents.capabilities.github.service`.
