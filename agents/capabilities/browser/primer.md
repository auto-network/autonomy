## Shared browser

This workspace can start a real, visible Chrome that the operator can watch
and take over: `POST $GRAPH_API/api/browser/leases` with your session token,
then send commands to `/api/browser/leases/{lease}/commands`. The operator sees
it at `/browser` and on the globe in your session viewer. Use `agent-browser`
for private headless browsing instead.

- **Profiles:** one persistent store per institution
  (`{"kind":"persistent","store":"<name>"}`); ephemeral only for clean-state
  tests.
- **Sign-in without seeing credentials:** on the site's sign-in page,
  `POST /api/browser/leases/{lease}/secure-login {}`. The broker looks up the
  login by the page's origin and types the vaulted username and password. One
  attempt; `human_required` means the operator completes a verification code in
  the viewer.
- **Provisioning is the operator's:** you draft the login (targets, secret
  references) and the operator's host stores it; the username and password go
  in through Central's masked prompts, never chat.
- **Files:** `download` or `frames` + `fetch`, then
  `GET /api/browser/leases/{lease}/files/{file}`.

Full contract, schema, outcomes and troubleshooting: the `browser` skill.
Runbook: graph://12bf59f5-813.
