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
- **Provisioning:** `POST /api/browser/logins` with the login (targets and
  secret references). The capability files the masked username and password
  prompts in Central itself; the operator's deposits approve that exact
  record. Never put a credential in chat.
- **Files:** `download` or `frames` + `fetch`, then
  `GET /api/browser/leases/{lease}/files/{file}`.
- **A site's API:** `inventory` finds the routes the page calls, `capture`
  records what it loads (any kind, request bodies included), and `request`
  calls the API through the page (any method and body) with the app's
  headers attached inside Chrome, which you never see.
- **Whose browser this is:** the owner's own personal user agent, shared with
  you as an accessibility agent. Keep the site's normal behavior and the
  browser's identity; add no instrumentation, overrides or patches; never
  bypass a challenge.

Full contract, schema, outcomes and troubleshooting: the `browser` skill.
Runbook: graph://12bf59f5-813.
