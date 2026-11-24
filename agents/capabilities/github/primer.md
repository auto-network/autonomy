## GitHub capability

`gh` is on PATH and runs through the dashboard: this session holds no
GitHub token (no `GH_TOKEN` or `GITHUB_TOKEN`). The `gh` shim sends each
command to the dashboard's gh broker, which runs it with the member's
token; `git fetch` goes through `fetch-origin`, and pushes use
`push-signed`. `gh auth status` names the account the dashboard uses.

Common one-liners:

- `gh pr view --json number,url,title,state` — PR for current branch
- `gh pr checks` — CI results for the PR (`--watch` blocks until every
  check has finished; exit 0 all passed, 1 a failure, 8 still pending)
- `gh pr list --limit 10` — recent PRs

Read CI only with `gh pr checks`: the member's token cannot read GitHub
check runs, so `gh api .../check-runs`, `.../check-suites` and the
`statusCheckRollup` field return 403. The dashboard answers `gh pr checks`
from the CI sources the organization configured for the repository
(`autonomy.github.ci-source`: commit statuses, GitHub Actions, CircleCI with
the organization's `circleci.token` vault entry).

**PR linking and CI tracking are automatic:** `gh pr create` declares the
dashboard review binding for your worktree, and from then on the dashboard
watches the PR's CI — after the create and after every `push-signed` — and
sends this session one CrossTalk per PR when its checks finish (GREEN, or
RED naming the failed checks). You do not need to poll `gh pr checks`.
If create prints "⚠ PR created but NOT linked", run
`declare-review-binding.sh` before continuing — the dashboard can't
track your PR until the binding exists. After a push the dashboard did not
make, run `declare-pr-amended.sh` to start tracking.

The Dashboard composes typed `source_control@1` operations
(`review.read`, `review.refresh`, `gates.watch_set`) from
`agents/capabilities/github/service.py`. Per-PR watch is repo-level for now;
PR-thread subscription is a follow-up.

For full skill content see `agents/capabilities/github/SKILL.md`.
