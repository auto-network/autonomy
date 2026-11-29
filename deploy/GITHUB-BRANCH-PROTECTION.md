# GitHub branch protection: who can push what

The public repository `auto-network/autonomy` takes pushes from two
credentials, and a repository ruleset decides which one may move `master`.

| Credential | Vault entry | Released by | May push |
|---|---|---|---|
| Deploy key (SSH) | `github.autonomy-deploy-key` (secured) | the operator's signature in Central | `master` (ruleset bypass) |
| Fine-grained push token | `autonomy:github.dev-publish` (audited, dashboard-only) | an audited release | `dev` and any other unprotected branch |
| Fine-grained read token | `autonomy:github.token` (audited, dashboard-only) | an audited release | nothing: Contents read, for fetches and gh reads |

Neither credential can loosen the rule. A deploy key only does git
operations. The token has no Administration permission, and GitHub
requires Administration: write to create, edit or delete a ruleset.
Only the operator's own GitHub login can change the ruleset.

## The token's permissions

A fine-grained token cannot be edited after creation, so each change is a
new token, deposited through the vault.

Two tokens, two vault definitions (`autonomy.vault.definition`):

- `github.token`: the read token. Contents, Pull requests, Actions and
  Commit statuses read. It fetches and answers gh reads, and it cannot push.
- `github.dev-publish`: the push token, specified below.

Do not replace `github.token` with a push token: everything that fetches
would then carry push rights. On 2026-11-29 a request to do exactly that
was raised by mistake (Central approval
central-FaavH4Zc0s7uqrIPNg0jpeIHv3mJI3Ti); it is to be declined.

Not yet wired: publish (`tools/dashboard/push_signed.py`) takes its token
from `autonomy.github.credential`, which maps `auto-network` to the read
token. No code reads `github.dev-publish` yet, which is why the first dev
publish was refused with 403.

Create it from this link, which pre-fills the form (graph://9451355b-790):

```
https://github.com/settings/personal-access-tokens/new?name=autonomy-dev-publish&target_name=auto-network&expires_in=365&contents=write&workflows=write
```

- Resource owner: `auto-network`. Expiry: 365 days.
- Repository access: Only select repositories → `auto-network/autonomy`.
  The link cannot set this, so set it on the form.
- Contents: read and write.
- Workflows: read and write. `dev` carries `.github/workflows/`, and
  GitHub refuses to create a branch with workflow files without this.
- Metadata: read (added automatically).
- Every other permission, Administration in particular: no access.

Test a deposited token's write access without changing anything: ask
GitHub to create a ref at a commit that does not exist. `422 Object does
not exist` means it can write; `403` means it cannot.

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $T" \
  https://api.github.com/repos/auto-network/autonomy/git/refs \
  -d '{"ref":"refs/heads/token-probe","sha":"0000000000000000000000000000000000000001"}'
```

The token and the deploy key are separate credentials. The deploy key is
an SSH key: it pushed `master` (f1dacf43c..b5122a733) on 2026-11-28, and
it cannot call the REST API. The checks below used the read token
(`autonomy:github.token`), not the deploy key.

What kind of token it is: the operator states it is a fine-grained token.
The checks below agree with that, though I did not inspect its prefix:

- GitHub answered with "Resource not accessible by personal access token"
  and an `x-accepted-github-permissions` header. GitHub sends that header
  for fine-grained tokens.
- A classic `repo`-scope token from this repository's admin owner would
  have been allowed to create the ruleset.

Its expiry is 2027-11-01.

Checked 2026-11-29 by the host terminal, with the read token
(`autonomy:github.token`):

- `POST /repos/auto-network/autonomy/rulesets` with the token returned
  `403 Resource not accessible by personal access token`, so the token
  has no Administration permission.
- `git push --dry-run … master:refs/heads/dev` returned
  `403 Permission … denied`, as expected for a read token.

A repository response's `permissions` field shows the owning user's role
(admin), not what the token was granted. Do not read it as the token's
reach.

## The ruleset on `master`

Created by the operator in the GitHub UI, because the session-held token
cannot create it (and must not be able to):

Repository → Settings → Rules → Rulesets → New ruleset → New branch ruleset

- Ruleset name: `master: deploy key only`
- Enforcement status: Active
- Bypass list: Add bypass → Deploy keys → Always allow
- Target branches: Add target → Include by pattern → `master`
- Rules:
  - Restrict updates
  - Restrict deletions
  - Block force pushes

The same ruleset as API JSON, for re-creation through
`POST /repos/auto-network/autonomy/rulesets` with a credential that has
Administration: write (the operator's own):

```json
{
  "name": "master: deploy key only",
  "target": "branch",
  "enforcement": "active",
  "conditions": {"ref_name": {"include": ["refs/heads/master"], "exclude": []}},
  "bypass_actors": [{"actor_type": "DeployKey", "bypass_mode": "always"}],
  "rules": [{"type": "update"}, {"type": "deletion"}, {"type": "non_fast_forward"}]
}
```

## Verifying it

With the push token released (`graph vault read github.dev-publish`), and
the secret deleted afterwards:

```bash
T=$(cat /run/secrets/github.dev-publish)
H=(-H "Authorization: Bearer $T" -H "Accept: application/vnd.github+json")
curl -s "${H[@]}" https://api.github.com/repos/auto-network/autonomy/rules/branches/master
# expect: update, deletion, non_fast_forward
B=$(printf 'x-access-token:%s' "$T" | base64 -w0)
git -c credential.helper= -c "http.extraHeader=Authorization: Basic $B" \
  push --dry-run https://github.com/auto-network/autonomy.git master:refs/heads/dev
# expect: accepted (Contents: write; a dry run does not evaluate rulesets)
rm -f /run/secrets/github.dev-publish
```

The test that the rule holds is a real push of `master` with the token.
GitHub should refuse it. A dry run does not evaluate rulesets.
