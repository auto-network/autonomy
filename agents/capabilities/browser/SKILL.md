---
name: browser
description: Start and drive a shared, visible Chrome that the operator can watch and take over (the dashboard's browser broker), sign in to the operator's sites without seeing credentials, and pull original files out of it. Use when a person must see or act on the same page as the agent, or a site needs a real signed-in browser.
---

# Browser broker (the `browser` capability)

Lends your session a real, headed Chrome in its own capped container, driven
by structured commands. The operator watches it and takes control from
`/browser` and from the globe on your session viewer. Your workspace needs the
`browser` capability; nothing else (the old `repl_login` capability and the
JSON vault-row envelope are retired).

## Whose browser this is

**This browser is the owner's own personal user agent, shared with an
accessibility agent (you).** It is not a scraper or a test harness. Every
change you make to how it behaves is a change to the owner's own browser,
under the owner's own identity, on the owner's own accounts.

- Preserve the site's normal behavior and the browser's persistent identity.
  Don't add instrumentation that changes its fingerprint: no user-agent
  overrides, mocked or rewritten responses, script patches, init scripts or
  always-on debugging listeners. Prefer passive observation of what the site
  already loads, run anything else only on demand, and clean up after it.
- Test a change before and after on real sites the owner is authorized to use.
- Don't promise that the browser is undetectable or that a site will accept
  it, and never bypass a challenge or an access control: a verification
  step goes to the operator.

Every call: `Authorization: Bearer $CROSSTALK_TOKEN` against `$GRAPH_API`. Your
organization and workspace come from the token, never from a request field.
Runbook (enabling, operator view, limits): graph://12bf59f5-813.

```text
POST   /api/browser/leases                        {"adapter":"chrome-headed","profile":{"kind":"ephemeral"},"ttl_s":1800}
                                                  or "profile":{"kind":"persistent","store":"<name>"}
GET    /api/browser/leases/{lease}                {state, health, ...}; wait for state "ready"
POST   /api/browser/leases/{lease}/commands       {"op": ..., "args": {...}}
POST   /api/browser/leases/{lease}/secure-login   {}
GET    /api/browser/leases/{lease}/files/{file}   bytes of a file a download or fetch saved
GET    /api/browser/logins?origin=<page origin>   readiness of the stored login (any session)
POST   /api/browser/logins                        store a login; the capability asks the operator for its secrets
POST   /api/browser/leases/{lease}/passkey        {"action":"start"} | {"action":"finish","steps":[...]}  enroll a passkey
DELETE /api/browser/leases/{lease}                release it
```

## Profiles and lifecycle

- **Persistent** (`{"kind":"persistent","store":"<name>"}`): cookies and
  trusted-device state survive across leases. Use one store per institution
  (`eversource`, `chase`, `finance`); a site may span several origins inside
  it. A NEW lease on a store is NOT an empty profile.
- **Ephemeral** (`{"kind":"ephemeral"}`): an empty profile, deleted with the
  lease. Use it only for deliberate clean-state tests or inspection.
- One lease per persistent store at a time (a second answers 409
  `profile-busy`). Release inspection and old leases before starting their
  replacements, so viewers don't pile up.
- A lease ends at its time limit, when your session ends, or after the idle
  limit with no command or operator input (machine setting
  `autonomy.browser.defaults`).
- An image rebuild reaches NEW leases only. Never restart a working signed-in
  browser just to pick up a later fix.
- **Standing lease.** The operator can opt a persistent store in with the
  machine setting `autonomy.browser.standing`, keyed
  `<org>/<workspace>/<store>`, payload `{"enabled": true, "target_session":
  "<session>"}`. Only the operator or a host terminal can write it. While the
  row is enabled, any lease on that store keeps running when it goes idle and
  when your session ends, and the broker renews its time limit. It still ends
  if it's released, its container dies, or the capability is turned off, and
  the target session is told when it does. When its Chrome shows website
  notifications, the target session gets a `<task-notification>` (kind
  `browser-notifications`) within a few seconds. It holds only the count and
  where to read them, never their text:
  `GET /api/browser/notifications?store=<store>&since=N` with your session
  bearer returns `{store, notifications: [{id, origin, title, body, at}],
  next, missed}`. That route answers the lease's owner and the row's
  `target_session` (a session on the lease's machine), and needs no lease id.
  A target that isn't live is woken once it is; the notifications wait in the
  lease. Keep the lease id when you create a standing lease: no other command
  can recover it. Turning the row off makes it an ordinary lease
  again, so one whose session is gone then ends on its own.

## Commands

`goto snapshot screenshot click fill type press wait url title text download
tabs tab tab_new tab_close notifications permission frames fetch capture request inventory evaluate`, each `{"op": ...,
"args": {...}}`. You have normal browser authority over the operator's browser. The
only limits are the ones that keep credentials inside Chrome (no cookies,
request headers or sign-in passwords reach you) and finite memory and disk.

- Targets: `{"ref": "e12"}` from the latest `snapshot` (refs inside an iframe
  look like `f3e12`), `{"role","name"}`, `{"label"}`, `{"text"}`, `{"css"}`.
  Any but `ref` may add `"frame": {"url": ...}` or `{"name": ...}` (from
  `frames`) to look inside that embedded frame. A ref is valid only for the
  page state it came from: snapshot again after any navigation or re-render.
- `click` also takes `{"x", "y"}` instead of a target: page coordinates in
  CSS pixels, as in a screenshot.
- `evaluate {"expression": "...", "frame"?: {url|name}}` runs JavaScript in
  the page's own context (or that frame's) and returns `{value}`: the JSON
  of the expression's value, awaited; a body with `return` runs as an async
  function. A value over 256 KiB comes back as a lease file. Every call is in
  the audit trail. Like every command it's refused while the lease is locked
  for sign-in or the operator; `timeout_ms` is at most 30 s. Secure sign-in
  reloads the sign-in page before it types anything, so nothing a script
  left running sees the credential. That reload doesn't happen when the
  operator takes control and types by hand: a script left running in the
  page can see what they type there. Secure sign-in (the vault fill) is the
  protected path.
- `wait` takes exactly one of `text`, `url`, `target`, `ms`. There is no
  "page fully loaded" state, and `goto` returns at DOMContentLoaded. A click
  or goto completing doesn't prove the app has finished rendering.
- Input is paced like a person's: a click moves the pointer along a path and
  holds the button (about 0.5 s); `fill` clicks the field, clears it with keys
  and types every character; `type` and sign-in send each key 45–160 ms apart.
- Tabs: `tabs` lists them (`index`, `target_id`, `url`, `title`, `current`);
  `tab {index|target_id}` switches. `tab_new {url?}` opens a tab, selects it,
  and loads `url` when given. `tab_close {index|target_id?}` closes a tab (the
  selected one by default); closing the last tab leaves a blank one open, and
  the next command runs on the tab in front. A long crawl in one tab grows that
  page's memory until the lease's `memory_mb` limit kills it; open a fresh tab
  and close the old one every so often to start over at a clean page. After the
  operator returns control, your next command follows the tab they left in
  front.
- `notifications {since?}` lists the website notifications Chrome showed in
  this lease: `{notifications: [{id, origin, title, body, at}], next, missed}`.
  These include ones a page shows, ones its service worker shows, and ones
  from a push that arrived with no tab open. Pass the last `next` as `since` to
  read only newer ones. The lease keeps the newest 1000, with the title capped
  at 256 characters and the body at 1024; `missed` counts ones dropped before
  you read them. A site only notifies once it has notification permission in
  the profile, or after you grant it with `permission`.
- `permission {action: grant|reset|get, origin?, permissions?}` sets a site's
  permissions as Chrome's site settings would: `grant` with `permissions`
  (`["notifications"]`, `["geolocation"]`, any name Chrome knows) for `origin`
  (`scheme://host[:port]`; the selected tab's origin when omitted). `reset`
  removes this lease's grants for that origin (or only the named ones), so
  the profile's own setting applies again. `get` lists this lease's grants and,
  when the selected tab is on that origin, each permission's state there.
  Grants last for the lease, not the profile: grant again after starting a new
  lease. Measured: a granted site's service worker shows notifications and
  receives Web Push.
  Notifications go to this list instead of popping up on the lease's screen.
- `snapshot` drops the values of text, search, combo and spin boxes. It does
  NOT redact text a site writes into a label (a remembered login ID, say):
  don't snapshot a populated login form.
- Commands time out after `timeout_ms` (default 30 s, at most 300 s).
- Answers: `409` while the operator holds control or a command runs, wait and
  retry; `503 {reason}` broker starting, at its lease limit, short of disk, or
  Docker down.

## Files

- A download: `download {target}` → `{file, suggested_name, size, sha256}`.
- A document at a known URL (a PDF in an iframe: find it with `frames`):
  `fetch {url}` is a GET through the browser, the same as `request {url}`.
- Bytes: `GET /api/browser/leases/{lease}/files/{file}` (16-hex `file`;
  404 unknown, 409 once the lease is releasing). Check size and sha256
  against the receipt. `DELETE` the same path once you have the bytes: it
  frees the lease's disk quota for more.

## Reading and calling a site's API (`capture`, `request`, `inventory`)

A site's app loads its data from an API, often on another host, and adds
its own sign-in header to those calls. You can watch what the page loads,
and call the API yourself through the browser, with the app's header
attached inside Chrome where you never see it.

1. **Find the routes:** `inventory {"action":"start"}`, use the page, then
   `inventory {"action":"list","since"?:0}` and `{"action":"stop"}`. Each
   entry is one route the page called: `{method, origin, path, query_keys,
   last_query, content_type, resource_type, status, count, first_at,
   last_at}`, with numeric, UUID and long-hex path segments grouped as
   `{id}`. Never bodies, headers or cookies.
2. **Record what the page loads:** `capture {"action":"start", "prefix":
   "/v1/", "origin"?: "https://api.example", "methods"?: [...], "kinds"?:
   ["json"]}` → `{capture, origin, prefix, methods, kinds}`. `origin` is the
   https host (the selected tab's own when omitted); `prefix` `/` covers the
   whole host; `methods` defaults to all; `kinds` is any of `json`, `image`,
   `video`, `audio`, `html`, `text`, `other`, `any` (images and video by
   the browser's own resource type, so a server's odd content type doesn't
   hide them). Every matching response the page loads is recorded, whether
   your commands or the operator's clicks caused it, as its original bytes.
   `capture {"action":"list","capture":"c1","since"?:0}` → `{entries:
   [{entry, method, url, status, content_type, at, size, sha256, file,
   complete, request_body}], next, total, dropped, active}`.
   `request_body` is the body the page sent, as `{file, size, sha256,
   complete}` (null when it sent none). A video a site streams in byte
   ranges arrives in pieces, each listed `reason: "partial-content"`.
   `capture {"action":"stop","capture":"c1"}` stops it.
3. **Call the API:** `request {"origin"?: "https://api.example", "path":
   "/v1/items", "query"?: {...}, "method"?: "GET", "body"?: <JSON>}`, or
   `request {"url": "https://...", ...}`. Any method; `body` is JSON, or
   `body_text` with `content_type` (a form, GraphQL text). It runs as the
   selected page's own `fetch`, so the browser adds its cookies. If the
   selected page is the one that sent the app's headers to that host, those
   ride along too (`app_headers: true`), and a redirect is then not
   followed, so they can't reach another host; otherwise it's cookies only
   and redirects are followed. → `{url, method, status, content_type,
   app_headers, headers_age_s?, requested_url?, size, sha256, file,
   complete}`. A request that changes data is you acting on the operator's
   account, as a click on Send would be: send one only when the task calls
   for it.

**The operator's response rules.** Bodies, request bodies included, come
back exactly as the site sent them, unless the operator has stated a rule
for that route. Rules are per site, kept in the browser's sealed sign-in
store beside each site's login (no list of sites exists in the clear), and
only the operator sets them. A rule withholds a route's body or removes
named fields (JSON Pointers); it matches the route the server would see
(decoded, case-insensitive, `;` parameters and a trailing `/` ignored).
Nothing is guessed.

- The first `capture`, `request` or `fetch` in a session may answer `202
  {reason: "approval-required", approval_id}`: the same one-time approval as
  secure sign-in. Retry after the operator approves.
- An entry a rule applied to says so: `{complete: false, reason:
  "withheld-by-rule", rule}`, or `rule` and `removed: [...]` beside the file.
- No request body is recorded from a request started while the lease was
  locked (secure sign-in, or the operator in control): `request_body:
  {complete: false, reason: "locked"}`. That's when a password is typed.
  Responses and the inventory are recorded then as at any time. Outside a
  lock, a request body may carry an app token (a token-refresh POST, say);
  only the operator's rules cover it.
- If you see something in a body that looks like a credential, tell the
  operator; they decide whether it needs a rule.

**Quotas** (memory and disk, set per machine in `autonomy.browser.defaults`):
a body over `capture_body_mb` is `too-large`; once a lease's files reach
`capture_total_mb` new ones are `storage-full` until you `DELETE` fetched
files; a capture stops after `capture_entries` entries (`dropped` counts the
rest); a body you send is at most `request_body_mb`.

Other answers: `body-unavailable` (the browser dropped it); a `401`/`403`
is the site's answer, returned as is (the app's headers may have expired:
`headers_age_s`; let the page load again). A challenge page goes to the
operator. Don't loop retries.

**Setting rules (operator, from a host terminal):** `PUT
/api/browser/response-rules {"origin": "https://chatgpt.com", "rules":
[{"path": "/api/auth/session", "action": "withhold"}]}`; `GET
/api/browser/response-rules?origin=...` reads them; an empty list removes
them. A rule is `{path, match?: "exact"|"prefix", action:
"withhold"|"remove", fields?: [JSON Pointers]}`.

## Secure sign-in

The broker signs in for you; you never see the username or password.

### How a login is stored

A login is keyed by the ORIGIN OF THE PAGE the browser is on, and is a
function plus its arguments, kept in a sealed store (blind-index keys, sealed
values: no list of sites exists in the clear):

```json
{"origin": "https://www.chase.com",
 "function": "form-fill-submit",
 "args": {"fields": [{"target": {"kind": "label", "name": "Username"}, "value": {"secret": "username"}},
                     {"target": {"kind": "name",  "name": "password"}, "value": {"secret": "password"}}],
          "submit": {"kind": "role", "role": "button", "name": "Sign in"}},
 "workspaces": ["personal/personal-finance"]}
```

- `form-fill-submit`: `{fields, check?, submit, success_text?, frame?}`, one
  page. `form-fill-submit-steps`: `{steps: [{fields, check?, submit}],
  success_text?, frame?}`, page after page (username, Next, password, Sign in).
- Targets: `{kind: "label"|"placeholder"|"name", name}` or `{kind: "role",
  role, name}`. No CSS. Each must match exactly one element. A field needs no
  name attribute and a login needs no HTML form: choose whatever is stable on
  the EMPTY form. Labels can change (Eversource's changed with focus; Schwab's
  embeds a remembered ID); name attributes and placeholders tend to hold.
- Values: `{"secret": "password"}` (required, once), `{"secret": "username"}`,
  or `{"text": "..."}` for non-secret fixed text. **Operator policy: vault
  both the username and the password.** Neither goes in the record, a chat
  message, a CLI argument or your output.
- `frame`: when the site embeds its form from a login host, as Schwab embeds
  `https://sws-gateway-nr.schwab.com` in `https://client.schwab.com`, the
  record stays under the PAGE origin and `args.frame` names the frame's https
  origin. The broker refuses unless the page is on the record's origin and
  exactly one frame is on the frame origin. The frame is chosen once: a later
  step that appears in a different frame is not followed.
- `success_text`: optional, and dangerous if it can appear signed out. Add it
  only for text you have seen on the signed-in page and confirmed absent from
  the sign-in page. Never use an offer or interstitial page's text.
- `workspaces`: the `"<org>/<workspace>"` pairs that may use it.

### Provisioning

1. Inspect the actual EMPTY sign-in form: main page or iframe (which origin),
   targets, submit, single page or steps. Don't assume an email is the site's
   login ID. For a later step you can't reach without signing in (a password
   page after "Continue"), ask the operator to enter the username in the
   viewer and click Continue, then inspect.
2. `POST /api/browser/logins {origin, function, args, workspaces}` from your
   own session. It answers `201 {origin, stored, secrets: {password:
   {vault_name, state, approval_id?}, username: {...}}}`.
3. The browser capability itself files one masked value request in Central
   per secret the record types (`state: "requested"`), with prompt text it
   writes from the record: the real site and the workspaces allowed. The
   operator's deposits are the approval. You never write or relay that text,
   and you never see the values.
4. The vault rows are named after the record's exact contents. Changing a
   stored record (a target, the function, another workspace) points it at new,
   empty rows: it can't sign in until the operator deposits again through a
   prompt that shows the changed record. Don't re-POST a working record
   needlessly.
5. Readiness: `GET /api/browser/logins?origin=<page origin>` →
   `{origin, login, allowed_here, function, password, password_vault_name,
   secrets: {username: bool, password: bool}}`. Ready means `login`,
   `allowed_here` and every entry in `secrets` true. A missing deposit is
   pending, not a failure.

Any login-store call may first answer `202 {reason: "approval-required",
approval_id}`: the operator approves, in Central and once per session, the
release of the store's key to the browser capability. Your session never
receives it, and it is dropped when the session ends. Retry after approval.
That approval is separate from the credential deposits.

### Passkeys

A site that offers passkeys can hold one, kept only by the broker. The private
key is sealed in the operator's audited vault and loaded into a fresh virtual
authenticator (Chrome's simulated security key) for each sign-in. No agent
ever receives it. Only a site whose login record allows your workspace can
hold a passkey.

1. Enroll: be signed in, on the page where the site offers to create a
   passkey, then `POST /api/browser/leases/{lease}/passkey {"action":"start"}`.
   Accept the site's offer (a click; the authenticator confirms on its own),
   then `POST .../passkey {"action":"finish", "steps": [...], "frame"?: origin}`.
   `steps` are the `passkey-steps` that START a passkey sign-in from the
   sign-in page, for example the username plus Continue, then the site's
   "Sign in with a passkey" button. They type no password; a step may be a
   click with `"fields": []`. The answer is `201 {enrolled, origin, rp_id}`.
2. Sign in: `secure-login {}` uses the passkey when the site has one, or
   `{"method": "password"}` / `{"method": "passkey"}` to choose. Passkey
   success is Chrome reporting that the passkey was actually used, then no
   refusal or verification text for 3 s (`reason: passkey-asserted`). Other
   reasons: `no-passkey`, `passkey-not-provisioned`, `passkey-not-requested`
   (the site never asked for it), `passkey-asserted-timeout`.

### Signing in

Open the site's sign-in page (dismiss a cookie dialog with a normal click),
then `POST /api/browser/leases/{lease}/secure-login` with body exactly `{}`.
The broker reads the page's origin itself, finds the login, checks, types,
submits and answers `{authenticated, human_required, reason}`.

- One attempt. Read the outcome before doing anything else. Don't retry
  automatically.
- `human_required: true` (`verification-required`): the site asked for a code
  or identity check, and the lease is locked for the operator, who completes it
  in the viewer. Don't resubmit.
- `authenticated: true` (`password-field-gone` or `success-text`): the site
  stopped asking for the password, on whatever page or origin it moved to
  (Chase goes www → secure.chase.com). Confirm real account access afterwards;
  a sign-out link alone isn't proof.
- Other reasons: `not-provisioned`, `workspace-not-allowed`,
  `username-not-provisioned`, `password-not-provisioned`,
  `credential-unavailable`, `store-unavailable`, `page-not-https`,
  `stored-login-invalid`, `origin` (page or frame not where the record says),
  `locator` (a target didn't match exactly one element), `form-action`,
  `field-type`, `focus`, `refused`, `next-step-timeout`, `timeout`, `error`.

What the broker guarantees: before any secret exists it checks the page (and
frame) origin and that every target matches exactly one element. Per field it
re-checks the origin, that the form, and the submit button's formaction, post
to that origin, that the password goes only into a password input and the
username only into a text, email or tel input, and that focus stays on that
field (a focus loss taints the attempt and reloads the page). Fields that
received a secret are cleared when the attempt ends, unless the lease passed
to the operator. It does NOT intercept or filter the site's network traffic
(sign-ins legitimately call other origins, such as Eversource's Okta token
exchange), and it cannot redact what a site itself displays.

Chrome's own password manager is not disabled by policy. Never accept its
"save password" offer, and don't use Chrome autofill as a sign-in mechanism.

## Troubleshooting

- `locator`: re-inspect the empty form; a label may have changed. Prefer the
  name attribute or placeholder.
- `origin` on an embedded form: the record needs `args.frame`, and the page
  must be the record's origin.
- A site's requests fail with no HTTP status (ERR_FAILED): note the times and
  ask the operator to attach the network-only diagnostic listener; don't loop
  retries.
- A click that does nothing on a slow legacy page: the page's scripts may not
  be wired up yet. Check the URL after the click, and if the page didn't move,
  snapshot again and click once more.
