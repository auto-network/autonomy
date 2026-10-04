---
name: browser
description: Start and drive a shared, visible Chrome that the operator can watch and take over (the dashboard's browser broker). Use when a person must see or act on the same page as the agent.
---

# Browser broker (the `browser` capability)

Lends your session a real, headed Chrome in its own capped container, driven
by structured commands. The operator can watch it and take control from
`/browser` (and from the globe on your session viewer). Your workspace needs
the `browser` capability.

Every call carries your session token (`Authorization: Bearer $CROSSTALK_TOKEN`)
against `$GRAPH_API`. Runbook (enabling, operator view, limits, failure modes):
graph://12bf59f5-813.

```text
POST   /api/browser/leases                       {"adapter":"chrome-headed","profile":{"kind":"ephemeral"},"ttl_s":1800}
                                                 profile may be {"kind":"persistent","store":"<name>"} (cookies survive)
GET    /api/browser/leases/{lease}               state starting → ready; wait for ready before commands
POST   /api/browser/leases/{lease}/commands      {"op":"goto","args":{"url":"https://..."}}
POST   /api/browser/leases/{lease}/secure-login  {}  sign in at the page's origin with its stored login
GET    /api/browser/leases/{lease}/files/{file}  bytes of a file a download or fetch saved
POST   /api/browser/logins                       {"origin","function","args","workspaces"}  store a login
GET    /api/browser/logins?origin=https://...    is a login (and its password) stored, usable here?
DELETE /api/browser/leases/{lease}               release it when done
```

Operations: `goto snapshot screenshot click fill type press wait url title
text download tabs tab frames fetch`, each as `{"op": ..., "args": {...}}`: for example `goto {url}`,
`click {target}`, `fill {target, value}`, `type {target, text}`, `press {key}`,
`wait {text}`. `screenshot` returns `result.png_base64`. Target elements with a `{"ref"}` from `snapshot`, or
`{"role","name"}`, `{"label"}`, `{"text"}`, `{"css"}`. No operation runs
your own script.

Tabs: `tabs` lists every open tab (`index`, `target_id`, `url`, `title`,
`current`); `tab {index}` or `tab {target_id}` switches to one. You have the
same tabs the operator has. After the operator hands control back, your next
command runs on the tab they left in front, and if your tab closes or its page
detaches, commands move to the visible tab on their own. Don't ask the operator
to close tabs: list them and switch.

Answers to expect:
- `409` while the operator holds control or a command is running: wait and retry.
- `503 {reason}`: the broker is starting, at its lease limit, short of disk,
  or Docker is down; the reason says which.
- A lease ends at its time limit even if you never release it (ephemeral:
  30 min), and after 10 min with no command or operator input.
- A link whose key is in its `#fragment` must be opened with the fragment.

Input arrives like a person's: clicks move the pointer along a path and
hold the button, and `fill`/`type` send every key with a short gap. Expect a
click to take about half a second and typing about 0.1 s per character.

Files: `download {target}` clicks and catches a download; `frames` lists the
page's frames (`name`, `url`) so you can find an embedded document such as an
inline PDF, and `fetch {url}` GETs one exact URL on the page's own https origin
through the browser's signed-in session. Both return `{file, size, sha256}`;
get the bytes from `GET .../files/{file}`.

## Secure sign-in

You never see the password. A login is stored per ORIGIN as a function plus
its arguments, in a sealed store (no site list in the clear):

- `form-fill-submit` — `{fields: [{target, value}], check?: [target], submit:
  target, success_text?: [..]}`, one page.
- `form-fill-submit-steps` — `{steps: [{fields, check?, submit}], success_text?}`,
  page after page (email, Next, password, Sign in).

A target is `{kind: label|role|placeholder|name, name, role?}` (no CSS). A
value is `{"text": "..."}`, `{"secret": "password"}` or `{"secret": "username"}`;
the password must be used once. A vaulted username keeps the username out of
the record and out of every agent's hands, like the password. A login is
stored under the origin of the PAGE the browser is on; when the site embeds
its form from another host, `args.frame` names that frame's https origin. `workspaces` lists the `"<org>/<workspace>"` pairs that may use it.

1. Provisioning is the OPERATOR's: `POST /api/browser/logins` needs the
   operator's host terminal session; an agent session gets 403. Draft the
   login (origin, function, args, workspaces) and ask the operator to store it.
   The answer names `password_vault_name` and the `graph vault request` command
   for the password, which the operator types in Central.
2. Sign in: open the site's sign-in page, then `POST .../secure-login {}`. The
   broker reads the page's origin, finds the login, types it, and answers
   `{authenticated, human_required, reason}`. `human_required` means the site
   asked for a verification code: the operator enters it in the viewer.

The first store call in a session answers `202 {"reason":"approval-required",
"approval_id"}`: the operator approves this session's use of the sign-in store
in Central (once per session); retry after approval. The release is held by
the browser capability, never by your session, and ends with your session.
