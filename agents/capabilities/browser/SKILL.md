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

## Commands

`goto snapshot screenshot click fill type press wait url title text download
tabs tab frames fetch capture request inventory`, each `{"op": ..., "args": {...}}`. No
operation runs your own script; nothing returns cookies, storage or headers.

- Targets: `{"ref": "e12"}` from the latest `snapshot` (refs inside an iframe
  look like `f3e12`), `{"role","name"}`, `{"label"}`, `{"text"}`, `{"css"}`.
  A ref is valid only for the page state it came from: snapshot again after
  any navigation or re-render.
- `wait` takes exactly one of `text`, `url`, `target`, `ms`. There is no
  "page fully loaded" state, and `goto` returns at DOMContentLoaded. A click
  or goto completing doesn't prove the app has finished rendering.
- Input is paced like a person's: a click moves the pointer along a path and
  holds the button (about 0.5 s); `fill` clicks the field, clears it with keys
  and types every character; `type` and sign-in send each key 45–160 ms apart.
- Tabs: `tabs` lists them (`index`, `target_id`, `url`, `title`, `current`);
  `tab {index|target_id}` switches. After the operator returns control, your
  next command follows the tab they left in front.
- `snapshot` drops the values of text, search, combo and spin boxes. It does
  NOT redact text a site writes into a label (a remembered login ID, say):
  don't snapshot a populated login form.
- Answers: `409` while the operator holds control or a command runs, wait and
  retry; `503 {reason}` broker starting, at its lease limit, short of disk, or
  Docker down.

## Files

- A download: `download {target}` → `{file, suggested_name, size, sha256}`.
- An inline document (a PDF in an iframe): `frames` → `[{name, url}]`, then
  `fetch {url}` with that exact URL. It must be https on the page's own origin;
  no redirects followed, only 2xx saved, at most 100 MiB →
  `{file, content_type, size, sha256}`.
- Bytes: `GET /api/browser/leases/{lease}/files/{file}` (16-hex `file`;
  404 unknown, 409 once the lease is releasing). Fetch them before releasing
  the lease, and check size and sha256 against the receipt.

## Reading a site's own data (`capture`, `request`)

For a site whose pages load their data as JSON (a list of conversations,
statements, orders), read that JSON the way the site's app does instead of
scraping the screen. The site's credentials stay inside Chrome.

1. `capture {"action":"start","prefix":"/v1/","methods"?:["GET"],
   "origin"?:"https://api.example","kinds"?:["json"]}` answers `{capture,
   origin, prefix, methods, kinds}`. `kinds` is what to record, by response
   type: `json`, `image`, `video` (original bytes, as the page loaded them;
   open a photo in the site's viewer to load the full-size file). Video a
   site streams in byte ranges arrives in pieces; each piece is listed as
   `complete: false, reason: "partial-content"`, never kept as the file.
   `audio/*`, `application/octet-stream` and HLS/DASH playlists and
   segments aren't recorded. `origin` is the https host whose responses to record; omit it
   for the selected tab's own site. A site's app often loads its data from
   another host: find it with `inventory` first. From now on every response
   of those kinds the page loads from that origin under `prefix` is recorded,
   whether your commands or the operator's clicks caused it (a person
   clicking "Show more" is observed). `methods` may include `POST`, for an
   app that reads data with POST (GraphQL). The prefix ends on a path
   segment (`/api/conv` does not cover `/api/conversation_export`); `/`
   covers the whole host (an image server whose files sit at its root).
   Up to 4 active captures (stopping one frees its slot) and 500
   entries each. Only finished responses are recorded, so a long-poll or
   stream never is.
2. Let the page load something under the prefix the normal way (navigate,
   scroll, click). That also teaches the capture the request headers the
   app sends to that host (an `Authorization` the app adds, its own
   headers). You never see them.
3. `capture {"action":"list","capture":"c1","since"?:0}` returns `{entries:
   [{entry, method, url, status, content_type, at, size, sha256, file,
   complete}], next, total, dropped, active, headers_learned}`. Get bytes with
   `GET .../files/{file}`. `since` pages through entries (200 at a time).
4. `request {"capture":"c1","path":"/v1/conversations","method"?:"GET",
   "query"?:{"offset":20,"limit":20},"body"?:{...}}`: one request to any path
   under the capture's prefix on the capture's origin, issued by the
   selected page's own `fetch` with the headers the app last sent to that
   same origin. `method` is GET (default), POST, PUT, PATCH or DELETE;
   `body` is JSON you write (not for GET), sent as `application/json`. A
   request that changes data is you acting on the operator's account, as a
   click on Send would be: send one only when the task calls for it. The selected tab
   must be on the page that sent those headers (the app's page), because the
   fetch runs in that page. The browser adds
   its cookies and its own headers as it does for the app; cache validators,
   ranges and trace ids from the app's request are not repeated. It answers
   `{url, method, status, content_type, headers_age_s, size, sha256, file,
   complete}`. `query` is the whole query, in your key order; `null` leaves a
   key out. Redirects are not followed.
5. `capture {"action":"stop","capture":"c1"}` stops recording; its entries
   stay listable until the lease ends.

**Finding where a site's data comes from: `inventory`.** When you don't
know a site's data endpoints, start an inventory, use the page normally,
then list it:

- `inventory {"action":"start"}` (restarts any earlier one), `{"action":"list",
  "since"?:0}`, `{"action":"stop"}`. Nothing is recorded until you start one.
- Each entry is one route the page called while it ran: `{method, origin,
  path, query_keys, last_query, content_type, resource_type, status, count,
  first_at, last_at}`. Paths are as written, except that numeric, UUID and
  long-hex segments are grouped as `{id}`. `last_query` is the last query
  string seen, as sent.
- It never holds bodies, headers or cookies. Up to 2,000 routes per lease.
- It keeps recording while the operator holds control, as `capture` does.

**The operator's response rules.** Bodies come back exactly as the site
sent them, unless the operator has stated a rule for that route. Rules are
per site, kept in the browser's sealed sign-in store beside each site's
login (so no list of sites exists in the clear), and only the operator sets
them. A rule either withholds a route's body or removes named fields
(JSON Pointers). A rule's path matches regardless of case and of a trailing
`/`. Nothing is guessed. The dashboard hands the lease the
current rules with every `capture` and `request` command, so:

- The first `capture` or `request` in a session may answer `202 {reason:
  "approval-required", approval_id}`: the same one-time approval as secure
  sign-in. Retry after the operator approves.
- An entry a rule applied to says so: `{complete: false, reason:
  "withheld-by-rule", rule}` for a withheld body, or `rule` and `removed:
  ["/accessToken", ...]` beside the file for removed fields.
- If you see something in a body that looks like a credential, stop and tell
  the operator; they decide whether it needs a rule.

Rules and answers:

- Paths and prefixes may hold only letters, digits, `/` and
  ``-._~!$&'()*+,=:@``: no `;`, `%`-escapes, `//`, `.` or `..` segments. Put
  anything else in `query`.
- `request` stays on the capture's origin and prefix, and learned headers
  go only back to the origin they came from, from the page that sent them.
- Incomplete reasons: `withheld-by-rule`, `partial-content`, `too-large` (10 MiB per captured
  body, 100 MiB per request), `capture-storage-full` (256 MiB of captured
  and requested files per lease), `body-unavailable`.
- `no-headers-yet`: nothing has loaded under the prefix since the capture
  started. Let the page load first; don't guess headers.
- A `401`/`403` status is the site's answer, returned as is: the app's
  headers may have expired (`headers_age_s`). Let the page load again to
  refresh them. A challenge page goes to the operator. Don't loop retries.
- An in-page request is not proven identical to the app's own call until
  its JSON matches what the app's own call returned. Compare one page with
  a captured entry before relying on it.
- Capture keeps observing while the operator holds control; `request` and
  every other command answer 409 then, as usual.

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
