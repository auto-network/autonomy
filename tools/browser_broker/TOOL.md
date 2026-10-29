# Browser broker

**Whose browser this is.** A lease is the owner's own personal user agent,
shared with an accessibility agent. Changes to it must keep the site's normal
behavior and the browser's persistent identity: no user-agent overrides,
mocked responses, script patches, init scripts or always-on debugging; prefer
passive observation and on-demand work with cleanup; test before and after on
real authorized sites; never bypass a challenge or access control, and never
promise undetectability. Recorded 2026-10-26 from the owner's requirement
(relayed by auto-1014-021716). On 2026-10-04 a Runtime-domain listener was
enabled on a lease from 18:43 to 19:06Z; it is detectable by pages. The site
failures seen then began before it, and no causal link is proven.

Lends an agent session a real, visible web browser: one container per lease,
driven through structured commands, with sign-in performed on the caller's
behalf so the caller never sees a credential. Design of record:
graph://c330323d-986; epic `auto-8q7oe`.

## Modules

- `profiles.py` — persistent browser profiles (`auto-0skxh`). A profile's path
  is `<browser_profiles store>/<org>/<workspace>/<name>`, built from the
  caller's authenticated organization and workspace plus a short validated
  name; the caller never supplies a path. Also the profile's container name
  (`brw-p-<16 hex>`, which gives a profile a single owner) and its `/profile`
  mount.

- `lease_agent.py` — the program inside each lease container (`auto-8q7oe.5`).
  Port 7300, `X-Lease-Secret` on every request. `GET /health`, `POST /command`
  (`goto snapshot screenshot click fill type press wait url title text
  download tabs tab tab_new tab_close notifications permission frames fetch capture request inventory evaluate`), `GET|DELETE
  /files/{id}`, `POST /lock`, `POST /abort` (returns once the command has
  stopped), `POST /expiry`. Targets are `{"ref"}` from `snapshot`,
  `{"role","name"}`, `{"label"}`, `{"text"}` or `{"css"}`, optionally inside
  a `{"frame"}`; `click` also takes `{x, y}`. Extends `BrowserController`
  from `tools/browser_broker/browser_controller.py`.
- `notifications.py` — the lease's desktop notification service. Chrome on
  Linux hands every website notification to `org.freedesktop.Notifications`
  on the session D-Bus (`entrypoint.sh` starts one at `/tmp/lease/bus`); the
  lease agent owns that name before Chrome starts and keeps origin, title and
  body in a bounded ring that `notifications` reads. Nothing is injected into
  pages or service workers. Measured 2026-10-29 (Chrome 156): page,
  service-worker and Web Push notifications (push through FCM with no tab
  open) all arrive. Chrome stays connected to FCM even with Playwright's
  `--disable-background-networking`. `/health` reports the newest
  notification's number and `GET /notifications?since=N` returns the ring
  outside the command queue. For a standing lease
  (`autonomy.browser.standing`) the dashboard reconciler watches the number
  and wakes the target session with a task notification; the session reads
  the ring through the dashboard's `GET /api/browser/notifications`.
- `observe.py` — the pure half of `capture`, `request` and `inventory`. The
  governing contract (operator, 2026-10-28): normal browser authority; the
  only limits keep credentials inside Chrome (no cookies, request headers or
  sign-in passwords returned; app headers used only from the page that sent
  them and only toward their host) or bound memory and disk (`Quotas`, from
  `autonomy.browser.defaults` at launch). `capture` reads the request events
  Playwright already reports (no interception, nothing installed in the
  page) and keeps matching bodies, and the request bodies the page sent
  (never while the lease was locked), as lease files. `request` is the
  page's own `fetch`, any method and body. The operator's per-site response
  rules (sealed sign-in store) withhold bodies or remove fields; nothing is
  guessed. While a capture or inventory is active the idle command loop lets
  Playwright deliver events every 0.2 s, so responses the operator causes are
  read promptly.
- `lease_watchdog.py` — ends the container at the lease's expiry
  (`BROWSER_LEASE_EXPIRES_AT`, or the newest value from `POST /expiry`) with
  no request from the dashboard.

## Dashboard side: the `browser` plugin (`tools/dashboard/plugins/browser/`)

- `entrypoints/api.py`: the caller routes (`POST /api/browser/leases`,
  `GET|DELETE /api/browser/leases/{lease}`, `/commands`, `/secure-login`), which
  need the session token plus the workspace's `browser` capability. It also
  holds the operator routes (`/api/browser/operator/leases`, `/control`), the
  viewer WebSocket `/ws/browser/{lease}/view`, the `/browser` page, and the globe
  on the session viewer. Admission: fewer than `max_leases` active and
  `min_free_gib` free, else 503 with the reason; a busy persistent profile is
  409.
- `containers.py`: `docker create/start` with the caps (memory = memory-swap,
  CPUs, pids, 1 GiB shm), `--rm`, restart `no`, `no-new-privileges`, the seccomp
  profile, no published ports, on the `autonomy_leases` network.
- `reconciler.py`: the plugin background task. It starts once the worker is
  activated, takes a new epoch (fencing the previous worker's writes), adopts
  running leases, then every 5 s health-checks and releases on the ending
  events.
- `viewer.py`: the RFB relay for the operator's viewer, with take and return of
  control.
- `store.py`: the `browser_leases` table in `dashboard.db`. Each lease's secret
  and VNC password are AES-GCM-sealed under a key derived from
  `dashboard-session.secret`.
- Disabling the plugin (`dashboard.plugin` toggle) makes `/api/browser/*`
  answer 404 and stops the reconciler. Running leases still end at their
  expiry through the in-container watchdog.
- Limits: the machine Setting `autonomy.browser.defaults`
  (`tools/graph/schemas/browser_defaults.py`).

### Invariants and residual risk (review of auto-czoc0)

- **Lease network.** `autonomy_leases` is a plain bridge that only the
  dashboard and the leases join (no firewall rules, auto-8c2df). Session
  containers never join it (`agents/mount_plan.py`).
- A lease never ignores certificate errors (pinned in `tests/test_lease_agent.py`).

- **Leases have egress from the node's network.** A page in a lease can reach
  the node's LAN (routers, internal services, link-local metadata), limited
  only by Chrome's Private Network Access. An egress policy for leases
  (drop RFC1918 and link-local) is the P1 follow-up that lands before
  `auto-8q7oe.6`.

## Lease image

`image/build.sh` builds `autonomy-browser:local` (about 1.3 GB) from a flat
context: branded Google Chrome through patchright, Xvfb, x11vnc on 5900
(password `BROWSER_VNC_PASSWORD`; VNC authentication uses its first 8
characters), tini as PID 1. Launch environment: `BROWSER_LEASE_SECRET`,
`BROWSER_VNC_PASSWORD`, `BROWSER_LEASE_EXPIRES_AT` (Unix seconds), `TZ`,
optionally `BROWSER_SCREEN` (default `1920x1080x24`). A persistent profile is
mounted at `/profile`, owned by uid 1000.

Chrome runs with its sandbox on, which needs
`--security-opt seccomp=tools/browser_broker/image/seccomp-chrome.json`.
That profile is moby's default (`moby/profiles` `seccomp/default.json`,
fetched 2026-09-28, sha256 `785b2429264afba4d594320337cb17f144f3c7d51585f9805eef72e28f4f9334`) plus one final rule allowing
`clone`, `setns` and `unshare` so Chrome can create its user, PID and network
namespaces without `CAP_SYS_ADMIN`. Under Docker's default profile Chrome's
zygote fails ("Failed to move to new namespace").

## Storage

`browser_profiles` (`BROWSER_PROFILES_DIR`, default `data/browser-profiles/`)
is declared in `tools/data_paths.py::STORE_MANIFEST`. Its backup action is
`exclude`: profiles hold site sign-in cookies, and a copy of a running
profile would be torn. A lost profile costs one fresh sign-in.
