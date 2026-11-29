# GitHub credentials and branch protection for `auto-network/autonomy`

`auto-network` is a personal GitHub account (not an organization) that
owns the public repository `auto-network/autonomy` and the container
images under `ghcr.io/auto-network`.

## The credentials (checked 2026-11-29)

**Audited** entries are released by the dashboard's delegate key with no
prompt. Any session can get one, and the release is recorded. **Secured**
entries are released only after the operator approves in Central with
their passkey.

| Vault entry | Tier | What it is | Can do | Used for |
|---|---|---|---|---|
| `github.autonomy-deploy-key` (operator's personal vault) | secured | SSH deploy key on `auto-network/autonomy`, write enabled, set up by the operator 2026-07-31 | push and pull this one repository over SSH. No REST API, so it cannot change settings or rulesets | the coordinator's `master` push (landing runbook graph://5ccd1c66-075) |
| `autonomy:github.token` | audited, dashboard-only | fine-grained token owned by `auto-network`, created 2026-11-01 from its vault definition's link. Expires 2027-11-01 | Contents, Pull requests, Actions and Commit statuses: read. Cannot push. Cannot create rulesets (403, checked) | the dashboard's fetches for sessions and the gh broker's reads. Never delivered into a session |
| `autonomy:ghcr-token` | audited | classic token (`ghp_`) on `auto-network`, scope `write:packages` only, deposited 2026-11-29 | push images to `ghcr.io/auto-network`. No repository access (write probe 404, checked) | `deploy/release.sh` image push |
| `github.autonomy-admin` (operator's personal vault) | secured | fine-grained token (`github_pat_`) owned by `auto-network`, only `auto-network/autonomy`, deposited 2026-11-29 through Central. Created from a 365-day link (expiry not read back) | Administration read and write (rulesets, repository settings). Cannot push (write probe 403, checked) | creating and changing the repository's rulesets |
| `autonomy:github.token.autonomy-sandbox` | audited | fine-grained token owned by the throwaway `autonomy-sandbox` organization (runbook graph://9ac6473d-09f) | Contents, Pull requests, Administration write on sandbox repositories only | tests |
| `autonomy:cosign-release-key` | secured | cosign key | signs release images (DEPLOY.md) | release signing |
| `autonomy:auto-network.signing-key` | audited | OpenPGP key registered on `auto-network` | signs commits as `auto-network` | sandbox runbook |

No credential that pushes `dev` exists yet. The `github.dev-publish`
entry in `autonomy.vault.definition` was added without the operator's
approval (session auto-1127-221726, 2026-11-29 00:11Z), its deposit was
declined, and no token stands behind it.

Publish (`tools/dashboard/push_signed.py:175`) takes its token from
`autonomy.github.credential`, which maps `auto-network` to the read token.
That is why the first dev publish was refused with 403.

### The ghcr token, replaced 2026-11-29

Until 2026-11-29, `autonomy:ghcr-token` (and a copy as `ghcr-token` in the
operator's personal vault) held the GitHub CLI login of `auto-network`
(`gho_`, scopes `gist, read:org, repo, write:packages`). It came from a
`gh` device sign-in on 2026-09-26, when the dashboard had no way to enter
a secret (session auto-0925-231713, turns 194-205). The narrower option,
a packages-only classic token, needed copying through chat.

Because the entry is audited, any session could get it, and its `repo`
scope from the repository's owner could push `master` (write probe 422,
checked) and change rulesets. That bypassed the deploy key.

Fix, 2026-11-29:

1. A classic `write:packages` token was deposited through Central
   (`graph vault request ghcr-token --org autonomy --tier audited --replace`).
   It was created from
   https://github.com/settings/tokens/new?scopes=write:packages&description=autonomy-image-publishing
2. The operator revoked GitHub CLI under `auto-network`'s Authorized OAuth
   Apps. The old token now returns 401.
3. The personal-vault copy was removed.

The registry accepts only classic tokens, so this must stay classic, and
`write:packages` must remain its only scope.

## Testing a token without changing anything

Scopes of a classic or OAuth token: `curl -sI -H "Authorization: Bearer $T"
https://api.github.com/user | grep -i x-oauth-scopes`. Fine-grained tokens
report no scopes.

Write access to the repository: ask GitHub to create a ref at a commit
that does not exist. `422` means the token can write; `403` or `404`
means it cannot. No ref is created either way.

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Authorization: Bearer $T" \
  https://api.github.com/repos/auto-network/autonomy/git/refs \
  -d '{"ref":"refs/heads/token-probe","sha":"0000000000000000000000000000000000000001"}'
```

A repository response's `permissions` field shows the owning user's role
(admin), not what the token was granted.

## The ruleset on `master`

Created 2026-11-29 22:02 (UTC-5) by host-1016-223939, through the API, with
`github.autonomy-admin` released by the operator's passkey. Ruleset id
**28319069**, `https://github.com/auto-network/autonomy/rules/28319069`.

- Name: `master: deploy key only`, enforcement: active.
- Target: `refs/heads/master`.
- Rules: `update` (restrict updates), `deletion`, `non_fast_forward`.
- Bypass: deploy keys, always. The only deploy key with write access is
  `github.autonomy-deploy-key`.

The request, as sent (`POST /repos/auto-network/autonomy/rulesets`):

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

GitHub answered `201`. `GET /repos/auto-network/autonomy/rules/branches/master`
then listed `update`, `deletion` and `non_fast_forward`, all from 28319069.
The request and response are kept in host-1016-223939's output,
`github/ruleset-master-request.json` and `github/ruleset-28319069-created.json`.

To change it: `graph vault read github.autonomy-admin` (the operator
approves with their passkey), then `PUT` or `DELETE
/repos/auto-network/autonomy/rulesets/28319069`, then
`rm -f /run/secrets/github.autonomy-admin`.

Not yet shown: that GitHub refuses a `master` push from a credential that
can write. Today, apart from the deploy key, no credential in the vault can
write to the repository. The first `dev` push token gets that test.
