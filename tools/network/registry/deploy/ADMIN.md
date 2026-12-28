# Registry administration

Run from a checked-out repository on the **host terminal** with administrator
SSH access to the registry. These commands do not grant ordinary Autonomy
users allocation rights. The remote command uses administrator SSH. Root-run
commands execute through `systemd-run` as the existing `autonomy-registry`
DynamicUser with its StateDirectory; they do not create root-owned SQLite
sidecars. On-box access accepts root or the database service account. The reusable
allocation API is `tools.network.registry.domains.reserve_domain`; a future
commerce backend may call it only after authorizing the transaction.

## Deploy

Merge the reviewed changes to master and use that checkout. Keep the existing
real share-link smoke enabled; supply the link through the host's environment,
not a committed file:

```sh
python3 -m tools.network.registry.admin --target root@registry.auto.network deploy
```

This wraps `deploy.sh`, including import-closure preflight, service restart,
and the public smoke test. Set `SMOKE_LINK` before running it. Inspect
`https://registry.auto.network/versionz` for the deployed commit. Update the
dashboard to the same merged code before importing managed domains.
No database migration is required: the existing zone table stores the new
binding kind. On the development node, the schema and certificate modules use
the existing dashboard hot-reload path; verify the import API accepts the new
binding kind before publishing. No manual restart is required for these modules.

## Check a name

```sh
python3 -m tools.network.registry.admin --target root@registry.auto.network \
  domain show library.serve.auto.network
```

`"available": true` means neither an organization nor a member owns the name. This is a read-only snapshot,
not a hold. The reservation command checks again atomically. Reserved output
includes the owning `org_uuid` and state; even an inactive row is unavailable.
DNS resolution is **not** an availability check: the serving zone already
answers names before they have a published service.

## Reserve for an organization

Verify the organization's registry UUID against its authenticated dashboard
`GET /api/network/published-links` response (`org_uuid`). Do not substitute
the organization's display name, slug, persona key, or ledger genesis hash.
The allocation also refuses an unknown registry organization.

An assignment the operator has approved, for an organization called Library:

```sh
python3 -m tools.network.registry.admin --target root@registry.auto.network \
  domain reserve library.serve.auto.network \
  --org c7d1f3a2-4c5e-4f60-8a71-9b2c3d4e5f60
```

Repeat the `domain show` command to verify the owner. A same-owner active
assignment is idempotent; an inactive same-owner assignment is reactivated.
A different owner or conflicting binding is refused without overwriting
ownership. No billing is performed.
No transfer or release command is included.

On-box equivalent, as root in `/opt/autonomy-registry`:

```sh
venv/bin/python -m tools.network.registry.admin \
  --db /var/lib/autonomy-registry/registry.db \
  domain show library.serve.auto.network
```

The database must already exist. Do not copy a live SQLite file or edit SQL by
hand; the library owns the transaction. See `BACKUP.md` for online snapshots.
Exit statuses: 0 success, 2 refused input/ownership/authority, 1 operational
failure. SSH/deploy failures propagate their exit status.

## Import the assignment into organization Settings

Using an operator-approved dashboard session, call the existing API in the
organization's context. This does **not** allocate the name: the relay checks
the authenticated organization against the administrator's existing record.

```sh
curl -sk --fail-with-body -b /tmp/dashboard-session.cookies \
  -H 'X-Graph-Org: library' -H 'Content-Type: application/json' \
  "$GRAPH_API/api/network/serve-zones" \
  --data '{"zone":"library.serve.auto.network","binding_kind":"registry"}'
```

Verify `GET /api/network/published-links` in the same org returns the zone as
active. Organization Settings → Published Links → Custom Domains lists it;
the existing publishing-domain picker can use it. No registrar changes or
external DNS ownership records are needed for a platform domain.

Publish an HTTP service from a session **in that organization** as `hello`, selecting
`library.serve.auto.network`. The existing service flow obtains a certificate
for the domain and its wildcard, then registers the exact service hostname.

```sh
curl --fail --show-error https://hello.library.serve.auto.network/
```

Success requires HTTP 200, the intended Hello World content, and trusted TLS
(do not use `-k` for this proof). Retain the deployed commit, reservation
read-back, Settings read-back, public response and browser screenshot.
The demonstration is public; OIDC protection is a separate feature.

## Block an organization, and take it back

The operator's own act, in their own terminal; the command refuses inside an
agent session. What keeps everybody else out is the administrator SSH key.

```sh
admin="python3 -m tools.network.registry.admin --target root@registry.auto.network"
$admin block set <org_uuid> --by "<who decided>" --why "<reason>"
$admin block remove <org_uuid> --by "<who decided>" --why "<reason>"
$admin block list
$admin block log
```

New connections are refused at once and open ones end within ten seconds. The
organization reads "this organization is blocked on this network by the people
who run it"; the reason stays in `block log`. Nothing it owns is deleted, and
its machines reconnect by themselves after `remove`. No restart. Nobody can
register another organization with the same root key meanwhile; a new key is a
new organization, and one address registers at most 20 of those at once, then
one more every 15 minutes.

## A report about a page or a link

```sh
$admin whose
Paste the address, then Enter:
```

Never put a reported address into a command line, a file name or a search: it
is a stranger's text, and a shell carries out what is hidden in it. That is why
this command takes none. In a session: write the report to a file with a file
tool, take the one line out of it, and `$admin whose < that-file`.

It reads only, so a session may run it. It answers with the organization's id,
whether it is a page or a link, and whether it is blocked already. Then
`$admin block set <org_uuid> ...` closes that organization's pages and links.
A page may as well be somebody's own dashboard; the relay can't tell.

## While you are away, and in an emergency

```sh
$admin switch new-organizations off --by "<who decided>" --why "<reason>"
$admin switch reached-from-outside off --by "<who decided>" --why "<reason>"
$admin switch show
```

The same with `on` takes it back. No restart; it holds within ten seconds. Both
refuse in an agent session, like `block`.

`new-organizations off` is for a time away: nobody new registers and is told
so; everybody else goes on.

`reached-from-outside off` is an emergency brake for a bad hour, NOT for a time
away: nobody without a relay grant is reached under a public address, neither
their published pages nor their own dashboard on their phone. The visitor's
browser says that the page can't be reached; the owner's dashboard may go on
calling the page live. Shared links stay open, because an invitation is one.

## How many visits at once

```sh
$admin room show
$admin room set 2048 --by "<who decided>" --why "<reason>"
$admin room default --by "<who decided>" --why "<reason>"
```

`show` says the number, the most that was open in the last 24 hours, and the
most this machine's memory takes. A change needs no restart and holds within
ten seconds; it refuses in an agent session, like `block`. The hourly totals
have the peak beside the limit, and `/healthz/room` says no from 80 % on.

## Under which endings names are given out

```sh
$admin endings show
$admin endings on uni.lat --by "<who decided>" --why "<reason>"
$admin endings off home.uni.lat --by "<who decided>" --why "<reason>"
```

`serve.auto.network` is always on. Before another one is switched on, the
domain above it must lead here, and an address under it must have opened: give
one name out by hand for that (`domain reserve <name>.<ending> --org <uuid>`).
A whole domain stands for all of its words. Off takes nobody's name away.
Unlike `switch` and `room` it runs in an agent session too: `--by` names the
person whose yes it is.

## Logs

`../../estate/deploy-journal.sh <ssh-target>` keeps a box's system log for 14
days at most; every service, the web server included, writes there. With
`--erase` it also deletes what was written so far. Before erasing, count the
share links the log names, and renew those that still open:

```sh
journalctl --no-pager | venv/bin/python -m tools.network.registry.admin links in-log
```

A log line names a link as `link=<12 characters>`, the start of the SHA-256 of
its token. The holder of a link finds its lines with
`printf %s <token> | sha256sum | cut -c1-12`.

## Authority and failure behavior

Only the administrator CLI/library creates `binding_kind=registry` rows.
Ordinary `serve.zone.claim` requests can only import their own active row;
DNS-based claims cannot allocate platform names. Existing organization-domain
removal marks the domain inactive but retains its owner; it does not make the
name available to another organization. Host leases
and DNS-01 are checked against the assigned organization on the relay.

If publication fails, leave the assignment in place and inspect the existing
service status diagnostics. Stopping the Hello World service removes its
publication, not the domain reservation. This version deliberately has no
ownership transfer, deletion or automatic expiry operation.
