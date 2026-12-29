# Deploying Autonomy — environment surface

This repository is public. What may and may not be committed about client
organizations, and how content is removed from history and from every
published copy, is in `deploy/PUBLIC-REPO-CLEANSE.md`.

## First-run initialization

A fresh checkout becomes a working **empty** deployment with one command
(idempotent — safe to re-run any time; see `tools/init/TOOL.md`):

```bash
python -m tools.init --org myorg --org-name "My Org"
./tools/dashboard/start-dashboard.sh
```

This creates the data dirs, an empty schema'd `data/graph.db`, per-org DBs
(`personal` + your named first org) with identity Settings, the dashboard
operational DBs, the bootstrap public-surface allowlist Setting, and a
self-signed TLS keypair at `data/tls.crt`/`tls.key` (picked up automatically
by `start-dashboard.sh`; for browser-trusted certs use
`tools/dashboard/renew-tls-cert.sh` on a tailnet, or terminate TLS in a
reverse proxy / tunnel with Let's Encrypt). No seeded content is assumed or
required — search and list surfaces start out empty.

The dashboard's own startup runs the same org bootstrap, honoring
`AUTONOMY_FIRST_ORG` / `AUTONOMY_FIRST_ORG_NAME`, so exporting those before
first launch is equivalent to passing `--org`/`--org-name`.

## One root for the whole volume

`AUTONOMY_DATA_ROOT` names the base directory every persistent store
resolves under (`<root>/graph.db`, `<root>/orgs/<org>.db`, …). It is a
base directory, never a single-file pin: per-org routing composes through
it, so it cannot recreate the org-collapsing failure a whole-database
`GRAPH_DB` pin causes. Precedence everywhere: a store's own variable →
`AUTONOMY_DATA_ROOT` → the caller's explicit root → the repository-local
default (refused under `AUTONOMY_REFUSE_REAL_DATA_FALLBACK`). Relative
values are refused. An ambient-rooted deployment never falls back to the
repository-relative legacy database. The node containers the workflow
simulation generates set it to `/app/data`.

## Sovereign distribution (Docker Compose)

The container path packages the first-run story above into one command:

```bash
curl -fsSLO <URL of deploy/quickstart.sh in the source you chose>
bash quickstart.sh --source <source you chose> --bare
# → http://localhost  (or :8088 / :8089; the installer prints it, and the code for another device)
```

Leave `--first-org` out for now: an organization named at the install cannot be
founded afterwards (auto-7parr), so its sessions' questions are refused. Set up
with `--bare` and create the organization in the browser.

`quickstart.sh` builds the images from a temporary clone of `--source` and
removes it when it exits; no checkout is left on the host. The node's Compose
project directory is the `autonomy-code` volume (see "One Compose project
directory: the code volume" below).

**Host prerequisites:** Docker with Compose, nothing else. The node runs its
own tmux server (the `tmux` service owns every session pane, so sessions
survive a dashboard restart), and the operator's host terminal is a session
container on the `autonomy-host-terminal` image with the node's volumes, the
Docker socket, and the operator home read-only at `/host-home`. No tmux,
Claude Code or other session tool is installed on the host.

**First host terminal imports your existing sign-in.** When you open a host
terminal and the node holds no Claude account yet, the dashboard runs
`graph credentials import --home /host-home` once, with no prompt: it reads
`~/.claude/.credentials.json`, `~/.codex/auth.json` and the Grok sign-in from
your home (read-only; the files are never modified) and seals what it finds
into your personal credential store, so the terminal and every later session
can run inference immediately (decision graph://89d3c8df-544, S3). Nothing is
imported while an account is already installed. With nothing to import, the
request fails with a message naming `/host-home/.claude/.credentials.json`.
To keep your home's sign-ins out of the node, leave `AUTONOMY_HOST_HOME`
pointing at a directory without them and install accounts from the
dashboard instead.

**Sovereign means:** the image builds from the source you chose
(`deploy/Dockerfile`); no account, token, or login to any registry is
required; there is no license check, and Autonomy reports nothing about your use.
Building fetches anonymously: the base image (`python:3.12-slim`), PyPI wheels
(`deploy/requirements.txt`) and the tailwind binary, each overridable to
mirrors you control via compose env (`AUTONOMY_BASE_IMAGE`,
`AUTONOMY_TAILWIND_URL`), and what the session images install. A **running**
node contacts a few servers by itself; the list, and how to stop each, is in
`README.md`, "What it contacts by itself". Every UI library the dashboard
serves is vendored in the image (`tools/dashboard/static/vendor/`, see
`VENDOR.md` there), the CSP names no third-party origin, and browsers never
contact a CDN. Pinned by
`tools/dashboard/tests/test_no_cdn_dependencies.py`. Distribution is a
git source you build from (`quickstart.sh` clones it temporarily), or an image
you push to a registry *you* choose —
never a mandated one. (Building from source is always from a git clone: the
image stamps `/app/VERSION` by reading the commit from `.git` at build, so a
detached source tarball with no `.git` is not a build input — clone instead.)

### What Autonomy contacts, and what we switched off

`README.md`, "What it contacts by itself", lists what a new installation contacts, and how
to stop each. This is the other half: programs that come with Autonomy and, left alone,
tell their makers something or ask them something. That is off in the images your
sessions and the dashboard run in:

| Program | What it does by itself | What switches it off |
|---|---|---|
| `bd`, the list of tasks | Tells its maker the name of each command, its version, the kind of computer and an id made from that computer | `BD_DISABLE_METRICS=1` |
| `dolt`, the database under it | Starts a program that reports its use to its maker | `DOLT_DISABLE_EVENT_FLUSH=1` |
| `gh`, GitHub's own program | Reports its use unless told not to, by its own help | `GH_TELEMETRY=false` |
| `npm` | Asks at almost every command whether there is a newer `npm` | `NPM_CONFIG_UPDATE_NOTIFIER=false` |
| Google Chrome in a session | With an empty page open, asks Google for updates, parts of itself, its search page and the time | A policy file, `/etc/opt/chrome_for_testing/policies/managed/autonomy.json` |
| `agent-browser`, which drives it | Looks up at Google whether this Chrome is old | `AGENT_BROWSER_NO_VERSION_CHECK=1` |

An older installation gets this with its new images. Sessions already running keep
the old ones.

**What stays on, on purpose:** Chrome's protection against dangerous pages (Safe Browsing).
It warns of pages known to steal passwords or to carry harmful programs, and gets its
lists from Google. What a page itself loads, it loads, as in any browser.

**What you may notice:** in a session's Chrome, words typed into the address bar are not
searched for, a new tab is empty, and it doesn't fetch lists of withdrawn certificates.

**How we know.** On 25 December 2026 every connection of every container of a new
installation on Linux (Intel) was recorded: once from before the dashboard's start for a
few minutes, once for 82 minutes with a session at work and its browser in use.

- The dashboard and its helpers: `github.com` at the start, to see whether there is an
  update; by the code, again every 6 hours. Nobody else.
- A session with Claude Code: `downloads.claude.ai` and `registry.npmjs.org`, once each at
  its start. A session with Grok tries its maker, `cli-chat-proxy.grok.com`, at its
  start.
- `bd`, `gh` and `dolt`: nobody.
- The session's Chrome: Google once, at the first page with a field to fill in
  (`content-autofill.googleapis.com`). All else came from the pages that were opened.

Not watched: what the assistants say to their makers, the browser you share with your
assistants, a computer with an address on the network, several computers of one person, a
Mac, Windows, and dictation, picture making and monitoring.

**Look for yourself,** in a session:

```bash
/usr/local/bin/bd metrics    # its first line says OFF
env | grep -E 'BD_DISABLE|DOLT_DISABLE|GH_TELEMETRY|NPM_CONFIG_UPDATE|AGENT_BROWSER_NO'
cat /etc/opt/chrome_for_testing/policies/managed/autonomy.json
```

### The Docker socket — required for a working node

The compose file bind-mounts `/var/run/docker.sock` into the dashboard, and it
is **required**, not an optional hardening choice. The node launches every agent
session as a **host-level sibling container** through that socket, never as a
child of a node-owned daemon. The reason is the session topology: a session
image can run its own nested Docker daemon (`agents/Dockerfile.dind`, for
large product compose stacks), and that nested daemon
falls back to the `vfs` storage driver because OverlayFS is not reliable inside
a container. If the node were *also* a nested daemon, the session would sit two
levels deep and its own daemon three — overlay-on-overlay, which does not work.
Host-socket-at-node keeps every session a flat host-daemon sibling, one nesting
level each, which is why it works. (Design of record: `graph://a284bdea`.)

The socket is effective host-root. A node that will deliberately never launch
sessions or hold secrets can remove the mount, but it is then a viewer, not a
working node — session launch (`docker run`), topology discovery
(`docker inspect`), and the in-memory secret-store provisioning
(`agents/secret_ramfs.py`) all reach the daemon through it.

### Local Service gateway

The optional `service-gateway` profile is the node-local TLS terminator for
sovereign Service publications. It builds from the digest-pinned ordinary Caddy
image (no `caddy-l4` module). The one-line derivative removes upstream's
privileged-port file capability because this gateway listens only on
unprivileged 9443; the binary and modules remain the official distribution. It
joins only the Compose default network and publishes no host port in the
production file. The profile is deliberately inactive until the dashboard's
gateway supervisor needs it. Its image is prepared during installation
without starting a container: `deploy/quickstart.sh` builds it from the
source, and `install-published.sh` pulls the release's verified digest.

After that, publication state owns the container. The Dashboard starts the
exact `autonomy` Compose service, atomically loads the complete desired config,
recovers it after either process restarts, and removes it after the last
active-or-paused Service disappears. Operators do not manually run this
profile during ordinary use.

Caddy receives no Docker socket. Its root filesystem is read-only, all Linux
capabilities are dropped, resources are bounded, and its admin API exists only
at `/run/autonomy-service-gateway/admin.sock` in a named volume shared with the
dashboard. Session containers do not receive that volume. Certificate and key
files are read-only under `/run/autonomy-service-gateway-certs`, sourced from
the dashboard's verified `/run/autonomy-keycache/service-gateway` ramfs child;
Compose refuses a missing source instead of fabricating a disk-backed one.

The production file never maps Caddy to the host. The authenticated
`GET /api/network/service-gateway` projection reports observed lifecycle state
and successfully loaded route IDs without exposing certificate material or
upstream details. The narrowly scoped
`tools/network/acceptance/compose.service-gateway.yml` override maps loopback
8443 only for the real-node compatibility proof. Its harness and dependency-free
session canary are `python3 -m tools.network.acceptance.service_gateway` and
`tools/network/acceptance/service_gateway_canary.py`. Automatic lifecycle,
restart recovery, and timing are proved without a host port by
`python3 -m tools.network.acceptance.service_gateway_lifecycle`, which reaches
the internal gateway from the Dashboard container.

### Choosing where the data lives on the host

By default the three persistent volumes (`autonomy-code`, `autonomy-data`,
`autonomy-orgs`; `dolt-data` too, under the `beads` profile) live in Docker's
own internal volume storage (`/var/lib/docker/volumes/...`) — the operator
never sees a path. To put them on a specific host directory instead — a
separate disk, a location you back up directly, `/opt/autonomy` — layer
`deploy/docker-compose.host-data.yml` on top of the base file and point
`AUTONOMY_HOST_DATA_ROOT` at the parent directory. `deploy/quickstart.sh
--data-root` does both: it records `AUTONOMY_HOST_DATA_ROOT` and
`COMPOSE_FILE=docker-compose.yml:deploy/docker-compose.host-data.yml` in the
volume's `.env`, and creates `autonomy-code` on `<root>/code`:

```bash
mkdir -p /opt/autonomy/{code,data,orgs,dolt}   # root-owned parent (e.g. /opt) needs a one-time sudo mkdir+chown first
bash quickstart.sh --source <source you chose> --data-root /opt/autonomy --bare
```

This still creates real, named Docker volumes (`docker volume inspect
autonomy-code` works, `docker compose down` without `-v` still leaves them
alone) — only their storage backing changes, via the `local` driver's bind
option (`type: none, o: bind, device: <path>`). That distinction is not
cosmetic: Docker auto-seeds an *empty named volume* from the image's baked-in
`/app` content the first time it's mounted; a plain bind mount
(`- /host/path:/app` written directly into the service's own `volumes:`)
never gets this treatment — it just shadows the image's `/app` outright,
hiding even the entrypoint, and the container fails to start. Verified live
2026-08-25 both ways (see `deploy/docker-compose.host-data.yml`'s own
header for the failure mode) — use the override file's `driver_opts` form
to relocate these volumes, never a raw bind.

The container entrypoint (`deploy/entrypoint.sh`) runs the idempotent
migrate-on-mount initializer and then uvicorn, serving HTTPS when the
init-generated keypair is present (`DASHBOARD_TLS=off` for plain HTTP behind
your own proxy). `AUTONOMY_FIRST_ORG` founds a new organization. Supplying
`AUTONOMY_INVITE` instead joins the existing organization named by that
user-carried invitation. `AUTONOMY_FLEET_INVITE` instead joins the operator's
existing personal Fleet: first run creates no shared organization, displays
the comparison code while the request waits, and stores the machine identity
only after browser-local completion of the approved delivery. All three
first-run modes are mutually exclusive. For an
`org:join` link, `graph link publish` prints the version-2 invitation code.
It keeps the registry's URL-path channel token distinct from the
fragment-carried ledger claim token; version-1 one-token codes are refused.

A production installation does not accept a mounted personal-passphrase
file. With no one-time stdin password, a fresh headless node validates and
stages the invitation without minting an identity or membership claim; the
personal identity ceremony remains an explicit interactive operation.

The workflow simulation has a separately named, doubly guarded mounted-file
input for synthetic test identities. It is documented only in
`deploy/harness/README.md` and is not mounted by the production dashboard.

A bearer join that needs approval persists only public resume coordinates in
`pending_joins.db`; restarting with the same invitation resumes and finalizes
at the server-recorded claim position after approval. The bearer, password,
root seed, and armor are never written to that store. An already-identified
running node does not accept the invitation through a server-side password
handoff. The production dashboard exposes no mounted-passphrase join endpoint;
interactive acceptance remains a browser-local identity ceremony.

### Verified published images

Building from source (`quickstart.sh`) remains the default path above. A release
operator may additionally publish the node and the Service gateway image to any
OCI registry they choose. **The session images are never published.** They
contain programs only their makers may distribute (Claude Code, Google Chrome),
so each machine builds them itself, with each maker's own installer, from the
code in the signed node image: the dashboard starts that on its first start,
in the background, and rebuilds them when an update changes them
(`agents/image_builder.py`). Until it is done, no session starts. For the same
reason the published node leaves out `av` (`deploy/requirements.webrtc.txt`).
 The registry is distribution only: trust comes from
the project-controlled cosign key and the immutable digest.

Production signing-key provisioning is intentionally outside the repository
and outside CI:

1. The project signing key is a cosign key pair. Its private key is sealed in
   the **secured** tier of the Autonomy organization's vault as
   `cosign-release-key` (provisioned 2026-09-26). A secured secret is released
   only when the operator approves the request, so that approval is the human
   act that authorizes every signing. The key carries no passphrase of its own.
2. The private key is never committed, copied to a runner, or stored as a CI
   secret; a released copy lives only in the requesting session's private
   ramfs for the duration of one signing run.
3. Only the public key is committed, as `deploy/cosign.pub`. Downstream
   verification fails closed against it; no placeholder key is accepted.
4. Registry credentials are stored as `AUTONOMY_REGISTRY_USERNAME` and
   `AUTONOMY_REGISTRY_PASSWORD`.

The release tooling uses cosign v3. Signing passes a signing config that names
no services, so nothing contacts Rekor or Fulcio.

The manual **Build and publish Autonomy images** workflow takes a registry host,
namespace, and release label. Its self-hosted `autonomy-release` runner uses
the existing source builds (`deploy/Dockerfile` and
`deploy/Dockerfile.service-gateway`). Every pushed tag is
resolved to `image@sha256:...`. The workflow has no signing key and cannot
authorize a release; it emits an **unsigned** `image-lock.env` artifact:

```dotenv
AUTONOMY_IMAGE_LOCK_VERSION=1
AUTONOMY_RELEASE_TAG=v1.2.3
AUTONOMY_PLATFORMS=linux/amd64
AUTONOMY_NODE_IMAGE=registry.example/autonomy/autonomy-node@sha256:...
AUTONOMY_SERVICE_GATEWAY_IMAGE=registry.example/autonomy/autonomy-service-gateway@sha256:...
```

A release for Intel/AMD **and** ARM is built in two halves from the same commit:
`deploy/publish-images.sh` with `AUTONOMY_RELEASE_TAG=v1.2.3-amd64`, and again with
`v1.2.3-arm64` and `AUTONOMY_PLATFORM=linux/arm64`. A machine of the other processor
needs no `AUTONOMY_PLATFORM`; on this one the build runs under emulation
(`docker buildx`, about 15 minutes with 16 processors).
`deploy/join-images.sh v1.2.3 <lock> <lock>` then joins them under one digest per
image, checks that both hold the same commit, and writes the lock to sign.
The halves stay in the registry for good: the joint digest points at them, and
deleting `v1.2.3-arm64` would break the release for that processor.

`AUTONOMY_PLATFORMS` names the processors the images are for. The installer
stops on any other before it pulls an image.

Set `AUTONOMY_IMAGE_SOURCE=https://github.com/<org>/<repo>` when publishing:
every image is then stamped `org.opencontainers.image.source`, which is what
GHCR reads to attach a package to its repository, and a first-time package
inherits the repository's visibility instead of being created private (an
installer's anonymous pull is refused until an operator changes it by hand).

After inspecting that lock, the operator performs the release-signing act on
their controlled machine:

```bash
AUTONOMY_COSIGN_VAULT_KEY=cosign-release-key \
  ./deploy/sign-image-lock.sh image-lock.env
```

The command displays every exact digest, then requests release of the secured
vault key; the operator's approval authorizes the signing, and the released
key is deleted when the run ends. A local password-armored key file remains
supported through `AUTONOMY_COSIGN_PRIVATE_KEY`, with a typed release-tag
confirmation before cosign prompts for its passphrase. Either way the script
refuses environment-backed keys and a preset `COSIGN_PASSWORD`, signs only
`image@sha256` references, uploads nothing to a transparency log, and verifies
every published signature immediately against `deploy/cosign.pub`. Thus Fulcio, Rekor, GitHub
OIDC, and a hot CI signing secret are not part of the trust path.

#### The order of a release: one key request per key

Each secured key is requested exactly once per release, and only by the step
that uses it. Everything that can fail without the key is done first.

Before planning one, check that the machine has `cosign` on `PATH`, in the
version that `deploy/install-published.sh` pins (`COSIGN_VERSION`),
checksum-verified. The workflow `publish-images.yml` stops without it: the test
that a tampered release is refused would skip itself. Whoever builds with the
script instead runs `deploy/tests/test_image_release.py` first and sees that
nothing in it was skipped.

1. Build and push the images (`deploy/publish-images.sh`). Registry login uses
   the audited `autonomy:ghcr-token`; nothing is asked of the operator.
2. Check the lock before any key is asked for: every digest resolves, and for
   a free-threaded release the node prints `sys._is_gil_enabled()` False.
3. Run `AUTONOMY_COSIGN_VAULT_KEY=cosign-release-key deploy/sign-image-lock.sh
   <lock>`. The script requests the key itself; never request it beforehand,
   or the operator is asked twice.
4. Commit the signed lock and its notes as `deploy/releases/<TAG>.env` and
   `deploy/releases/<TAG>.md`, together with everything else meant for
   `master`, and disclosure-scan the whole range against GitHub `master`.
5. Request `github.autonomy-deploy-key` once and push `master` once, then
   delete the key. A `master` push made earlier the same day for other commits
   is a separate request; fold it into this one when a release is due.

Before installing or swapping an image, verify the exact lock entry:

```bash
./deploy/verify-image.sh \
  registry.example/autonomy/autonomy-node@sha256:<64-lowercase-hex>
# Equivalent direct contract:
cosign verify --insecure-ignore-tlog --key deploy/cosign.pub \
  registry.example/autonomy/autonomy-node@sha256:<64-lowercase-hex>
```

The helper rejects tags such as `:latest` or `:v1.2.3`; verification is never
authorization to follow a mutable tag. After verification, use the same
digest in Compose. The explicit `--insecure-ignore-tlog` means “the tracked
project key is the trust root; do not require Rekor,” not “skip signature or
digest validation.”

To start a node from a signed release without a checkout or any build, use
`deploy/install-published.sh`. It is a single self-contained file that embeds
the project public key. It verifies every digest in the lock before pulling
anything, starts the node from its code volume (below) and waits for `/api/ping`:

```bash
bash install-published.sh --lock <image-lock.env URL or path> --install-docker --yes
```

#### One Compose project directory: the code volume

An installed node has exactly one Compose project directory, the
`autonomy-code` volume, whatever installed it. Both installers
(`install-published.sh` and `deploy/quickstart.sh`) work the same way:

1. A first install creates the volume and seeds it from the node image, so
   it holds the code and the `docker-compose.yml` that code ships with.
2. The node's own settings are written into the volume as uid 1000, the
   volume's owner: `.env` (ports, subnet, operator home, image references)
   and, when the node has one, `docker-compose.override.yml`. Both are
   gitignored, so updates to the code never touch them.
3. The node is started with the volume's `deploy/recreate.sh`, run in a
   one-shot container of the node image with the volume at `/app`. The
   dashboard's `com.docker.compose.project.working_dir` label is therefore
   the volume (`/app`).

Nothing is left on the host: no checkout and no compose file. Software
updates, `deploy/update-node.sh`, peer updates and coordinator deploys all
write to the volume, so the compose file Compose reads is always the one
for the code the node runs. The dashboard's own Compose runs (the Service
gateway, the certbot job) read the same directory.

#### Recreating the node's containers

An update that changes `deploy/` (the entrypoint, the compose file, a
Dockerfile) is fully applied only when the containers are recreated; the
dashboard's software update names this command when that happens. From the
host:

```bash
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v autonomy-code:/app \
  --entrypoint sh "$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1)" \
  /app/deploy/recreate.sh
```

From the host terminal, where the volume is `/workspace/repo`:

```bash
sh /workspace/repo/deploy/recreate.sh
```

It runs `docker compose up -d --no-build` in the volume, so Compose loads the
volume's `docker-compose.yml`, `docker-compose.override.yml` and `.env`
(`COMPOSE_FILE` in `.env`, when set, lists the files instead). Any image
carrying the Docker CLI works for the one-shot container; the dashboard's own
is always present. Extra arguments go to `docker compose up`. To edit a
setting, change it in the volume (`docker exec -u autonomy
autonomy-dashboard-1 vi /app/.env`, or from the host terminal) and recreate.

Every other Compose command runs against the volume too, never from a
directory on the host. One that leaves the dashboard running runs inside it:

```bash
docker exec -u autonomy -w /app autonomy-dashboard-1 docker compose ps
```

One that stops or recreates the dashboard runs in the one-shot container,
with `docker` as its entrypoint:

```bash
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v autonomy-code:/app -w /app \
  --entrypoint docker "$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1)" compose down
```

From the host terminal both are `docker compose <command>` in `/workspace/repo`.

The signed digest is also what the product workflow simulation builds from;
see `deploy/harness/README.md`.

#### Upgrading a node to a new release

**From the menu.** Such a node's image is named by digest and is never built
here, so its update goes from release to release (`tools/dashboard/software_release.py`):
the newest `deploy/releases/<tag>.env` on its branch, by when it came. It pulls
that file's images first, moves the code to the commit that brought the file,
writes both digests into `.env`, recreates the services, waits for the
dashboard and writes `release/installed.env`. A pull that fails changes
nothing. Services that can't be made bring the images and the code from before
back. The code's HEAD is then one commit after the one in the image's
`/app/VERSION`, because a release's file is written after its images. No
signature is checked on this way: the digests come with the code, which isn't
signed either. A file without `AUTONOMY_PLATFORMS`, or without this
computer's processor, is not taken.
A new version that starts but never answers is not taken back: `release/installed.env`
is then still the file of the release before, and README's "If the page doesn't
come back after an update" goes back with it. What Docker said about an
update that failed stands in `software-update/phase.json` (`error`) in the data
volume; the menu shows only `says`.

**With the installer,** which checks the signatures. Download it again and run it with the newer
release's lock:

```bash
curl -fsSLO <URL of deploy/install-published.sh in the source you chose>
bash install-published.sh --lock <newer image-lock.env> --yes
```

The node keeps its data, identity and settings. What the rerun does:

1. Verifies and pulls the release exactly as a first install does.
2. Checks and moves the code. The node runs its code from the `autonomy-code` volume, not
   from the image: Docker seeds that volume from the image only while it is
   empty, so a new image alone would run the old code. Before any container
   is recreated, a one-shot container of the new node image (as uid 1000,
   the volume's owner) fetches the commit named in the image's `/app/VERSION`
   into the volume's repository and moves it there with `git reset --keep`.
   The installer checks first, and refuses with one line, changing nothing
   (not the containers, not the session image tags, not the settings), when the
   volume has uncommitted changes, or when its HEAD is not an ancestor of the
   release commit: a downgrade, or local commits a developer node carries.
   `--allow-downgrade` overrides the ancestry check only; uncommitted changes
   are always refused. Only then does it stop every container of the Compose
   project `autonomy` and move the volume, because the dashboard hot-reloads
   from it and would otherwise run the new code on the old image.
3. Leaves `docker-compose.override.yml` alone. The volume's
   `docker-compose.yml` is now the one the release commit ships; no compose
   file is copied anywhere.
4. Merges the volume's `.env`: `AUTONOMY_IMAGE` and
   `AUTONOMY_SERVICE_GATEWAY_IMAGE` are set from the lock; every other value
   is kept. `DASHBOARD_PORT` and `AUTONOMY_HOST_HOME` change only when
   `--port` or `--host-home` is passed again, `DASHBOARD_HTTP_PORT` only with
   `--http-port`, and `AUTONOMY_SUBNET` is chosen only when the key is
   missing.
5. Starts the node with the volume's `deploy/recreate.sh` and waits for
   `/api/ping`.
6. Records the release in the data volume once the dashboard answers:
   `release/installed.env` is the installed lock plus `AUTONOMY_INSTALLED_AT`,
   and the record it replaces moves to `release/history/`. A first install
   writes the same record.

Afterwards the code volume's HEAD is the commit in the release image:

```bash
docker run --rm --entrypoint cat <node image@sha256:...> /app/VERSION
docker exec -u autonomy autonomy-dashboard-1 git -C /app rev-parse HEAD
docker exec -u autonomy autonomy-dashboard-1 cat /app/data/release/installed.env
```

A node that was updated from the menu is ahead of the commit in its release's
image, so the installer refuses the SAME release there as a downgrade; the next
one it takes. A node that builds its own image and follows `origin/master` is
usually ahead of the newest release as well. Stay on the update channel the
node already uses, or pass `--allow-downgrade` once on purpose.

##### Moving an existing node's settings into the code volume

A node installed before the code volume became its project directory has its
`.env` and `docker-compose.override.yml` in a host directory: the checkout it
was built from (SJC-2's `~/autonomy-shipped`, for example), or the
installer's `~/autonomy`. That directory's `docker-compose.yml` goes stale at
the first software update, and recreating from it brings back the old compose
file: on 2026-11-24 SJC-2's dashboard was recreated from a copy without the
`autonomy-tmux` mount, and every session-addressed call failed for 38
minutes. The containers and volumes belong to the Compose project `autonomy`
(`name: autonomy`) and the volumes have pinned names, so moving the settings
changes no container, volume or data.

1. Commit or discard any uncommitted change in the code volume
   (`docker exec -u autonomy autonomy-dashboard-1 git -C /app status`).
2. Merge the host `.env` into the volume's `.env`. Where both set a key, the
   host value is the one the running containers were created with; keep it.
   `AUTONOMY_SUBNET` especially must not change (a new subnet recreates the
   project network).

   ```bash
   OLD=~/autonomy-shipped   # the node's old project directory
   docker exec -u autonomy autonomy-dashboard-1 cat /app/.env >/tmp/volume.env 2>/dev/null || :
   { cat "$OLD/.env"; grep -v -f <(sed -n 's/^\([A-Za-z_0-9]*\)=.*/^\1=/p' "$OLD/.env") /tmp/volume.env; } \
     | docker exec -i -u autonomy autonomy-dashboard-1 sh -c 'cat >/app/.env'
   ```

3. Copy `docker-compose.override.yml` into the volume if the old directory
   has one:

   ```bash
   docker exec -i -u autonomy autonomy-dashboard-1 sh -c 'cat >/app/docker-compose.override.yml' \
     <"$OLD/docker-compose.override.yml"
   ```

   A node started with extra `-f` files, such as
   `deploy/docker-compose.host-data.yml`, names them in the volume's `.env`
   instead, with paths relative to the volume:
   `COMPOSE_FILE=docker-compose.yml:deploy/docker-compose.host-data.yml:docker-compose.override.yml`
   (with `COMPOSE_FILE` set Compose no longer loads the override by itself,
   so list it), together with the variables they read, such as
   `AUTONOMY_HOST_DATA_ROOT`. Check the result before recreating:
   `docker exec -u autonomy -w /app autonomy-dashboard-1 docker compose config --quiet`.
4. Recreate once with the command in "Recreating the node's containers".
   Confirm the dashboard's project directory is the volume:
   `docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' autonomy-dashboard-1`
   prints `/app` (or `/workspace/repo` when recreated from the host
   terminal).
5. Retire the old directory, and any other install or build copy that holds
   a `docker-compose.yml`, so nothing can recreate the node from it again.
   Deleting a directory can delete data the operator still wants: ask the
   operator before removing one. A published node's later upgrades are the
   same `install-published.sh` command, which needs no directory.

This presentation path refuses source builds and verifies the exact digest
before starting any container. It opens the HTTPS dashboards, real relay note,
graph, and Design Studio surfaces between narratable pauses, and produces a
timestamped transcript and URL manifest. The HTTPS certificates are local
self-signed node certificates pinned by the driver; they are not represented
as public-CA endorsements. The operator records the live run separately—the
command never manufactures a screen-capture artifact.

```bash
bash install-published.sh --lock <image-lock.env naming autonomy-node@sha256:<digest>>
```

This is an additional verified-published path. It does not replace the
no-login source build and does not add a runtime CDN.

#### A free-threaded (Python 3.14t) release

By default the node image is built `FROM python:3.12-slim` with `--pull`.
Setting `AUTONOMY_PYTHON=3.14t` builds it on free-threaded CPython 3.14
instead. Docker Hub publishes no free-threaded Python image, so the script
first builds the base `autonomy-python:3.14t-slim` from
`deploy/Dockerfile.python-freethreaded` (with `--pull`, so its Debian base is
fresh), then builds the node with `BASE_IMAGE=autonomy-python:3.14t-slim` and
**without** `--pull` — a pull of that local-only base would fail with
"pull access denied for autonomy-python". Naming that base in
`AUTONOMY_BASE_IMAGE` selects the same mode; any other base image with
`AUTONOMY_PYTHON=3.14t` is refused. The Service gateway is unchanged. The base is only a build input: it is neither pushed
nor listed in the lock. It pins everything it fetches: `debian:trixie-slim`
by digest, uv as a release tarball checked with `sha256sum -c` (a mismatch
fails the build), and the exact CPython 3.14.x, which uv in turn verifies
against its embedded checksum. Bump those `ARG`s together, deliberately, as
for any base-image republish.

```bash
AUTONOMY_PYTHON=3.14t \
AUTONOMY_REGISTRY=ghcr.io AUTONOMY_IMAGE_NAMESPACE=auto-network \
AUTONOMY_RELEASE_TAG=<tag> AUTONOMY_IMAGE_SOURCE=https://github.com/<org>/<repo> \
  ./deploy/publish-images.sh
```

The lock then carries `AUTONOMY_PYTHON=3.14t` after the release tag (a default
release has no such line). It is not an image entry: signing and verification
cover the same digests, and `install-published.sh` reports the flavour in its
`release` step. Before publishing the signed lock, confirm the node really runs
without the GIL:

```bash
docker run --rm --entrypoint python3 <AUTONOMY_NODE_IMAGE from the lock> \
  -c "import sys; print(sys._is_gil_enabled())"   # must print False
```

#### Base-image CVE republishing

Release engineering reviews the node and gateway base images at least weekly
and on every upstream critical/high CVE notice. A patch release is a complete
rebuild with `--pull`, never an in-place package update:

1. update deliberately pinned base/tool versions when required;
2. run the build/publish workflow with a new release label;
3. retain the prior `image-lock.env` for rollback;
4. inspect the new digest lock and invoke `deploy/sign-image-lock.sh` with the
   operator-held armored key;
5. publish the signed lock artifact and its release notes, including which base
   CVEs motivated the rebuild;
6. verify every new digest before recommending a swap.

Old tags may remain for rollback, but a digest is never overwritten and an
old signature is never treated as authorization for a rebuilt artifact.
Session containers are not updated in place; newly launched sessions use the
session images the machine built last.

#### Retention: signed releases are kept; one is withdrawn deliberately

Nothing deletes a signed release from the registry by itself. Public packages
cost nothing to store, an old image is the only exact evidence of what a
release contained, and a node can go back to any release whose images are still
there. A rebuild from git is not a substitute: the build pulls fresh base
images, so neither the bytes nor the digest match. Tags are not moved to new
content: releases are pinned and signed by digest, so a moved tag would match
neither its lock nor its signature.

The reason to delete a release is to withdraw it: it leaked content that must not be
public (as on 2026-10-02, see `deploy/PUBLIC-REPO-CLEANSE.md`), or it is
broken or vulnerable and must not be installed. Withdrawing a release means
deleting its package versions and deleting its lock file from
`deploy/releases/` in the same change, so that directory lists only releases
that can be installed; git history keeps the withdrawn lock as the record.

The packages belong to the `auto-network` GitHub account, and deleting needs
a token with `delete:packages`, which the publishing token does not carry.
Sign in for this one run with a separate `gh` configuration, so the
operator's own login is untouched:

```bash
export GH_CONFIG_DIR="$(mktemp -d)"
gh auth login -h github.com -s read:packages,delete:packages --web
# the operator enters the printed code at github.com/login/device,
# signed in as auto-network
```

Build the keep set before deleting anything. It is every image digest named
in a lock that stays under `deploy/releases/`, plus every manifest reachable
from those digests and from their `sha256-<digest>` signature tags. cosign v3
stores a signature as a tagged index whose child, the Sigstore bundle, is an
**untagged** version: a rule that keeps tagged versions and deletes untagged
ones deletes the signatures of the releases being kept. Delete each version
outside the keep set with
`gh api -X DELETE /users/auto-network/packages/container/<package>/versions/<id>`,
then run `deploy/verify-image.sh` on every digest in every remaining lock,
list each package's tags to confirm only the kept releases remain, and sign
out (`gh auth logout`) and remove the temporary configuration directory.

### Volume layout & backup

One named volume, `autonomy-data`, mounted at `/app/data`, holds **all**
persistent state:

| Path in volume | Roots via | What it is |
|---|---|---|
| `orgs`/ | `AUTONOMY_ORGS_DIR` | per-org graph DBs — identity Settings and credential rows (**the secret store**; organizations only) |
| `personal.db` | beside `orgs/` (roots with `AUTONOMY_ORGS_DIR`) | the operator's own store — follows them across their fleet; not an organization |
| `machine.db` | beside `orgs/` (roots with `AUTONOMY_ORGS_DIR`) | this machine's own store — never leaves this computer; not an organization |

### Relocating the local stores (one-time, manual)

Installations that predate the local-store split still have `personal.db`
(and possibly `machine.db`) inside `data/orgs/`. **Everything keeps working
from that location indefinitely** — resolution serves whichever location
holds the store — so do this whenever convenient, not urgently:

```bash
# stop the dashboard first; nothing may hold the store open
sqlite3 data/orgs/personal.db "PRAGMA journal_mode=DELETE;"
mv data/orgs/personal.db data/personal.db
sqlite3 data/orgs/machine.db  "PRAGMA journal_mode=DELETE;"   # if present
mv data/orgs/machine.db  data/machine.db                      # if present
ls data/orgs/*.db-wal 2>/dev/null   # MUST print nothing before you start
# start the dashboard; it returns each store to WAL on first open
```

**The PRAGMA line is not optional, and skipping it silently loses data.**
These stores run in SQLite WAL mode: committed rows can live in a
`personal.db-wal` sidecar while the `.db` file itself is little more than a
header. Moving the `.db` alone orphans that sidecar — the new location
reads as an EMPTY store, nothing raises, and every read quietly falls back
to the organization's value as if the operator had never written one.
`PRAGMA journal_mode=DELETE` folds the WAL into the main file and removes
the sidecars, making the store one self-contained file that a single `mv`
moves whole. The `ls` check is the one-line proof the fold happened: any
surviving `*.db-wal` beside the old location means committed data is about
to be left behind — stop and fold before moving.

Do it with the dashboard stopped so nothing holds the files open (the
PRAGMA refuses on a busy store, which is itself a check). There is
deliberately no automated migration: the store is the identity armor, and
a quiet manual move beats any amount of crash-safety machinery around a
live one.
| `graph.db` | `GRAPH_DB` | main knowledge-graph DB |
| `dashboard.db` | `DASHBOARD_DB` | dashboard operational store |
| `auth.db` | `AUTH_DB` | dashboard auth store |
| `dispatch.db` | `DISPATCH_DB` | dispatch operational store |
| `approval_requests.db` | `APPROVAL_REQUESTS_DB` | approval-request store |
| `web-push.db` | `WEB_PUSH_DB` | Web Push subscriptions and bounded transport outbox (never inbox truth) |
| `commit_workflow.db` | `COMMIT_WORKFLOW_DB` | commit-workflow store |
| `mission_control.db` | `MISSION_CONTROL_DB` | Mission Control store (missions + site revisions) |
| `mcp_relay.db` | `MCP_RELAY_DB` | MCP-relay peer store (per-openai-session org bindings + crosstalk grants) |
| `dashboard_identity_sessions.db` | `DASHBOARD_IDENTITY_SESSION_DB` | identity unlock-session store |
| `dashboard-session.secret` | roots with `DASHBOARD_IDENTITY_SESSION_DB` | mode-0600 Dashboard session-token and local access-result destination key; moves with the identity-session realm |
| `pending_joins.db` | `AUTONOMY_PENDING_JOINS_DB` | restart-safe invite-join progress (identifiers and counts only) |
| `network`/ | `AUTONOMY_NETWORK_KEY_DIR` | mode-0600 auto.network tunnel-serving delegate keys |
| `web-push-keys`/ | `WEB_PUSH_KEY_DIR` | mode-0700 VAPID keyring for Dashboard Web Push (mode-0600 key files) |
| `tls.crt` | `AUTONOMY_TLS_CERT` | TLS certificate (self-signed by default) |
| `tls.key` | `AUTONOMY_TLS_KEY` | TLS private key |
| `.beads`/ | `BEADS_DIR` | beads tracker config — per-org Dolt SQL credentials (mode-0600 `credentials.env`), `config.yaml`, `metadata.json`; backed up as config files only, never Dolt data |
| `agent-runs`/ | `DASHBOARD_AGENT_RUNS_DIR` | session artifacts |
| `session-traces`/ | `DASHBOARD_TRACE_DIR` | session traces |
| `dropbox`/ | `AUTONOMY_DROPBOX_DIR` | machine-global operator dropbox objects and receipt metadata |
| `browser-profiles`/ | `BROWSER_PROFILES_DIR` | persistent browser profiles by organization and workspace (`<org>/<workspace>/<name>`) — site sign-in state; not backed up |
| `kept-work`/ | `AUTONOMY_KEPT_WORK_DIR` | files nobody had added to git, kept for 30 days when a session's worktree is removed (`<session>/<repo>-<time>.tar.gz`, mode 0600); may hold secrets, so not backed up |
| `shared-folders`/ | `AUTONOMY_SHARED_FOLDERS_DIR` | organization-shared folders: this machine's one copy of each kept folder (`<org>/<folder-id>/current`, the read path), its retained manifests, cached deltas and per-session working directories |

**Secret files kept on disk on purpose** (`pre_sign_in` in the manifest;
operator ruling 2026-10-01, auto-es7ja): only those needed *before* the
operator signs in, since sign-in is what warms the vault after a reboot —
`tls.key` (serves the unlock page), `dashboard-session.secret` (signs the
sign-in cookie), the VAPID keyring `web-push-keys/` (pushes are signed from
dashboard start), and the beads
`credentials.env` files (the dispatcher and the backup reach Dolt while the
vault is cold). Every other node-generated secret is a vault row or a ramfs
file re-minted at start.

Every row is **test-coupled** to `tools/data_paths.py::STORE_MANIFEST`,
which is also what the resolvers read: `test_volume_contract.py` fails if a
manifest store is missing from this table, so a store can never be added to
the contract and silently omitted here. (The coupling catches omissions, not
a stale description or a hand-added row with no manifest entry — those need
a real generator, which this table does not yet have.) Each store resolves **environment variable first**,
then the volume root, then the repository-local default; setting a
variable therefore moves that store for *every* reader at once. With
`AUTONOMY_REFUSE_REAL_DATA_FALLBACK=1` an unrooted store raises instead of
silently falling back to the operator's live `data/` tree.

Verified by `tools/tests/test_volume_contract.py`, which roots a volume at
a temporary directory, runs first-run init, and asserts the operator's real
`data/` and `$HOME` are byte-unchanged — and that deliberately un-rooting a
store is caught.

Backing up the deployment = backing up that volume. The image is disposable;
the volume is not.

#### Portable snapshot and restore

**By itself, every day.** Open **Backup** in the menu and choose where the copies
go: another disk, if there is one. The first is made at once, then one a day, each of
them whole, in a folder called "Autonomy backups". The last seven are kept, or fewer
where there is less room: the page says how many. On the computer's own disk 10 GB and
a tenth of it always stay free. Nothing is stopped for it. On Windows,
`D:\Autonomy backups` is `/mnt/d/Autonomy backups` in Ubuntu, where you restore from.
Each is one file that holds everything named below, and it is read again from the disk
before an older one goes. When two in a row fail, the front page says so. The copy is
made by a small container that has no network and sees only the data, the code and
that folder.

`python -m tools.portability` makes the same copy by hand and brings one back. With
`--running` it copies a node at work: each database is whole in itself, files that
change meanwhile are named and left out, and a shared folder that doesn't hold still is
left out whole, since a file missing from it would reach the others as deleted. With
`--quiesced` you say that everything that writes is stopped, and then nothing may be
missing: the one to take before a computer is given up.

**Make the copy by hand.** End the sessions at work first: everything that writes is stopped
here, and they with it. On the computer Autonomy runs on (Linux, a Mac, or the Linux
inside Windows), in a folder of your own, all of it as it stands:

```bash
node_compose() {
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v autonomy-code:/app -w /app \
    --entrypoint docker "$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1)" compose "$@"
}
node_compose stop
docker ps -q --filter volume=autonomy-data | while read -r left; do docker stop "$left"; done
docker run --rm --network none -v autonomy-code:/app -v autonomy-data:/app/data -v autonomy-orgs:/app/orgs:ro \
  --mount type=bind,source="$PWD",target=/backup --entrypoint sh "$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1)" -c "
    python3 -m tools.portability snapshot /app/data /backup/node-snapshot.tar.gz --quiesced --org-files /app/orgs >/dev/null &&
    chown $(id -u):$(id -g) /backup/node-snapshot.tar.gz" && made=yes || made=no
node_compose start
if [ "$made" = yes ]; then echo "The copy is node-snapshot.tar.gz."; else echo "There is NO copy. Why stands above, before the services started again."; fi
```

It is readable by you alone, and what is not in it is said before the services start.
The files given to your organizations' workspaces (the volume `autonomy-orgs`) are
in it.

**Bring it back** on a computer without Autonomy, once the old one won't be used any
more: run the installer you would use anyway (README, "Install"), the same release or
a newer one, with `--restore`. Either of

```bash
bash install-published.sh --lock <address of the .env file> --restore node-snapshot.tar.gz
bash quickstart.sh --source https://github.com/auto-network/autonomy.git --restore node-snapshot.tar.gz
```

It never overwrites an Autonomy that is there, asks before it begins, and leaves
nothing behind when the copy is refused. Sign in with your password or your recovery
code; a passkey of the old computer does not work on the new one. If a service
you started inside a session kept its data in a workspace's folder, give that folder
back to its user after a restore.

Every SQLite store (including every `orgs/*.db`) is copied through SQLite's
backup API; WAL sidecars are never copied. Every resulting file is recorded
with its size, mode, and SHA-256 digest in the artifact manifest. Restore
accepts only regular, traversal-free members, verifies the manifest identity,
all file hashes, the exact `STORE_MANIFEST` shape, and SQLite integrity, then
materializes into an **absent fresh** volume path. That is what `--restore` runs; by
itself (`python -m tools.portability restore <copy> <empty path>`) it makes a folder,
not a running node.

A torn, altered, structurally incomplete, or newer-format artifact is refused;
restore never overlays an existing volume.

The copy holds what `STORE_MANIFEST` lists and the files attached to it
(`attachments/`, `uploads/`), and the designs and presentations
(`experiments.db`, `experiments/`). Whatever else lies in the volume, such as logs, is
not in it; `snapshot` names it at the end, by folder and size. A copy from an
older release is taken: what it didn't have yet is named, and starts empty. One
from a newer release is refused, with the name of what this node doesn't know.
Copies made before the end of December 2026 have neither designs nor files
attached to personal notes or pasted to sessions, and said nothing about it: make
a new one.

The optional Dolt/beads backend lives in the separate `dolt-data` volume and
is therefore not silently claimed as part of `/app/data`. When beads is in
use, export a consistent `beads.sql` while Dolt is also quiesced and pass
`--beads-present --beads-dump beads.sql` to snapshot. Declaring beads without
the dump fails closed. Restoring such an artifact requires
`--beads-output /fresh/path/beads.sql`, ready for import into a fresh Dolt
volume; omitting it is also refused.

Each mounted volume carries `.autonomy-volume.json`. Container startup runs
`migrate-on-mount` before the dashboard: legacy/unversioned volumes migrate
forward through the existing idempotent store initializers, while a volume
written by a newer node is rejected before any mutation. Restoring preserves
the personal/org root material, ledgers, memberships and configuration
byte-for-byte. Not in the copy, because whoever finds it could sign in with them:
the dashboard's sign-in key and sessions, its TLS pair, and the browser profiles
with their signed-in websites; nor what sessions had never saved (`kept_out` in
`tools/data_paths.py`). The node makes its own at the start, and `restore` says
what is to be done again. Your sessions' code is in it with every branch and commit,
pushed or not; files a session never committed are not. The rest
is not encrypted: keep the copy where nobody else reads it. A password you typed to an
assistant is in it as you typed it, and text you deleted can still be in the file until
its place is used again. On a new machine, use the existing personal password or
recovery path when a machine-bound passkey factor is unavailable; plaintext
roots still never leave the client. Relay re-announcement is a serving-layer
startup concern and is exercised by the workflow simulation.

The older `tools/graph/backup-*.sh` jobs remain useful rolling/offsite
single-store backups. They are not a claim of cross-store coherent
portability; use the quiesced artifact above for a node move.

### Optional beads (issue tracker) backend

The `beads` Compose profile (`COMPOSE_PROFILES=beads` in the volume's `.env`,
then `deploy/recreate.sh`) adds a `dolt` SQL-server service
(image operator-chosen via `DOLT_IMAGE`). Without it — the default — the
dashboard runs fine: beads surfaces degrade to empty with a single logged
warning. The beads DAO honors `DOLT_SQL_HOST` / `DOLT_SQL_PORT` /
`DOLT_SQL_USER` / `DOLT_SQL_PASSWORD` / `DOLT_SQL_DATABASE` for any
topology. Writing beads additionally needs the `bd` CLI, installed
separately.

Autonomy roots itself **relatively**: every core path derives from the repo
checkout (`Path(__file__)` walked up to the repo root) and the running user's
home (`Path.home()`). A clean `git clone` at *any* path boots without editing a
single file — there are no hardcoded operator host paths in `tools/` or
`agents/` (pinned by `tools/graph/tests/test_no_hardcoded_host_paths.py`).

The environment variables below are **overrides**, not requirements. Each has a
sane default derived from the checkout, so the out-of-box behaviour on a fresh
clone is correct. Set them only when your deployment layout differs from the
default (e.g. a container whose mount points don't match the host).

## Portability / path roots

| Variable | Default | Purpose |
|---|---|---|
| `AUTONOMY_ROOT` | script's repo root (`<script>/../..`) | Repo root used by the shell tooling (`tools/graph/backup-*.sh`, `tools/dashboard/renew-tls-cert.sh`). |
| `AUTONOMY_HOST_ROOT` | repo root (`Path(__file__)`-derived) | Canonical host repo prefix that container-observed session paths are rewritten to (session-trace dedup identity). |
| `AUTONOMY_HOST_HOME` | `Path.home()` | Canonical host home prefix for the same rewrite. Required on a Compose node: the operator's home is mounted read-only at `/host-home` in the dashboard and the host terminal, for credential bootstrap (`graph credentials import --home /host-home`) and transcript ingest; nothing there is written. `deploy/quickstart.sh` records it in `.env`. |
| `AUTONOMY_CONTAINER_ROOT` | `/workspace/repo` | Container mount point of the repo, the *source* prefix rewritten to `AUTONOMY_HOST_ROOT`. |
| `AUTONOMY_CONTAINER_HOME` | `/home/agent` | Container home mount, the *source* prefix rewritten to `AUTONOMY_HOST_HOME`. |
| `AUTONOMY_HOST_PROJECT_ORGS` | *(unset)* | JSON object `{"<abs-cwd>": "<org-slug>"}` overlaying the Claude-Code project-dir → org routing table (`tools/graph/ingest.py`). Keys are absolute cwds; they are slugified internally. |

On the primary host these defaults already resolve to the operator's real
layout (e.g. `AUTONOMY_HOST_ROOT` → the checkout under the operator's home), so
no configuration is needed there either.

## Data & databases

| Variable | Default | Purpose |
|---|---|---|
| `AUTONOMY_ORGS_DIR` | `<repo>/data/orgs` | Per-org graph DB directory (`<slug>.db`). |
| `AUTONOMY_FIRST_ORG` | unset | Slug of a first shared org to create at first-run init / dashboard startup, for deploys that name one. Unset, no organization is created: the operator creates or joins one in onboarding, or has none. |
| `AUTONOMY_FIRST_ORG_NAME` | title-cased slug | Display name seeded into the first org's `autonomy.org#1` identity Setting. |
| `GRAPH_DB` / `GRAPH_API` | `<repo>/data/graph.db` / *(unset → local DB)* | Graph DB path, or a remote graph API base URL. |
| `DASHBOARD_DB` | `<repo>/data/dashboard.db` | Dashboard overlay DB. |
| `DASHBOARD_IDENTITY_SESSION_DB` | `<repo>/data/dashboard_identity_sessions.db` | Local revocation and history store for human dashboard sessions. Its `dashboard-session.secret` is always resolved beside this database so cookies and local approval results cannot split into different realms. Keep both writable; verification fails closed if either is unavailable. |
| `DISPATCH_DB` | `<repo>/data/dispatch.db` | Dispatch state DB. |
| `APPROVAL_REQUESTS_DB` / `COMMIT_WORKFLOW_DB` | `<repo>/data/*.db` | Approval-request and commit-workflow DBs. |
| `MISSION_CONTROL_DB` | `<repo>/data/mission_control.db` | Mission Control (missions + site revisions) DB. |
| `DASHBOARD_AGENT_RUNS_DIR` | `<repo>/data/agent-runs` | Where agent-run session traces land (the container→host handoff dir). |
| `DASHBOARD_TRACE_DIR` | `<repo>/data/session-traces` | Session trace output. |

## Service / runtime

| Variable | Default | Purpose |
|---|---|---|
| `DASHBOARD_DOMAIN` | the existing certificate's `.ts.net` name | Tailscale hostname the TLS-cert renewal issues for (`renew-tls-cert.sh`); when unset the script renews the name found in the current certificate's subjectAltName and logs a refusal to `data/cert-renew.log` when neither exists. Also seeds the dashboard's recorded remote-access origin once, on nodes onboarded before that step existed. |
| `DASHBOARD_URL` | `https://localhost:8080` | Dashboard base URL for CLI/tools. |
| `DASHBOARD_AUTH` | *(unset; enforced)* | Recovery kill-switch for the human unlock gate. Only `off`, `0`, `false`, or `no` (case-insensitive) disable enforcement — use to recover from a broken unlock, then unset. Unset or any other value enforces (fail-safe). |
| `AUTONOMY_LOCAL_DOOR` | *(set by the installers)* | `checked` when the installer found Docker Engine 28 (API 1.48) or later, which keeps a port published on 127.0.0.1 on this computer. Only then is the first set-up on `http://localhost` open without the code. |
| `DOLT_BIN` | `dolt` on `PATH` | Path to the `dolt` binary used by `backup-all.sh`. |
| `GRAPH_SCOPE` / `GRAPH_ORG` | *(unset)* | Scope graph CLI access to an org (see `graph-<project>` wrappers). |
| `AUTONOMY_SESSION` | *(set by launcher)* | Current session's tmux/routing name. |

The revocable-session migration intentionally does not grandfather old
stateless dashboard cookies. After deploying it, each open browser unlocks the
dashboard once to create its server-side session record. This is expected, not
a lost identity or passkey. `DASHBOARD_AUTH=off` remains the recovery path if
the session database is unavailable during rollout; remove the override after
the store is writable.

### The first set-up

Until somebody has created an identity on a dashboard it has no password to ask
for, so it answers in full only on its own computer, at `http://localhost` and,
where its port is open to that computer only, at `https://localhost:8080` (with
Docker Engine 28 or later, and until it has started its first session), or to a
browser that has entered the setup code. The installer prints that code with a link, each start prints one in the container's
output, and this prints a new one:

```bash
docker exec -u autonomy autonomy-dashboard-1 python3 -m tools.dashboard.first_setup
```

Set the dashboard up **before** you put a reverse proxy or a tunnel of your own
in front of it. A request that carries a proxy's marks (`X-Forwarded-For`,
`Forwarded`, `Via` and the like) is asked for the code, but one that is passed
on without any (a bare `proxy_pass`, a TCP forward) looks like the computer
itself. Other people with an account on that computer reach `localhost` too.

A code works once, for 30 minutes, and lets that one browser in until the set-up
is done. A dashboard in use without an identity asks for it too, once; nothing
stored on it changes. The sign-in page shows when and how it was set up. Anyone
who can read the container's output can read the code
(`tools/dashboard/first_setup.py`).

## Product workflow acceptance

On a Linux Docker host, the acceptance test is a browser driving the real user
interface against isolated services:

```bash
node deploy/harness/workflow.mjs
node deploy/harness/fleet-workflow.mjs
```

The first covers organization invitation, join, approval and synchronization.
The second covers personal fleet enrollment, and ends by serving a published
note from the second machine after the publishing dashboard is stopped. See
[`deploy/harness/README.md`](deploy/harness/README.md) for the scenarios,
options and the rule that no harness step may perform a product transition.

Volume snapshot and restore onto a fresh machine is covered without Docker by
`tools/tests/test_portability.py`.

## Clean-clone smoke

To verify a checkout is portable, clone to a path that is neither the operator
home nor the container mount and exercise the entry points:

```bash
git clone <repo> /tmp/autonomy-clean
cd /tmp/autonomy-clean
python -m tools.graph.cli --help
python -c "import tools.dashboard.server as s; print('dashboard import OK')"
pytest tools/graph/tests/test_no_hardcoded_host_paths.py -q
```

All three must succeed with no absolute operator paths baked in.
