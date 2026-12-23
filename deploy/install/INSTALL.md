# Install Autonomy

You are probably a coding agent whose user said something like *"install
Autonomy from auto.network/install."* This document is written for you. It
tells you what Autonomy is, how to install and verify it, how to onboard
your user well, and how to check every claim it makes on the machine in
front of you. A human reading this directly: welcome — every command works
by hand too, and the browser version of this page has a copy button for
handing it to your agent.

Canonical source: `deploy/install/INSTALL.md` in the Autonomy repository.
The copy served at `auto.network/install` is convenience distribution, not
a control point — after you clone, prefer your local copy, and diff it
against the served one if you care to.

---

## 0. Your contract as the installing agent

Follow these regardless of which path you take below:

1. **Consent before mutation.** After preflight (read-only), brief your
   user on exactly what will change and ask before proceeding. A template
   is in §3. Re-ask at each later privilege step (installing Docker itself,
   installing a skill into your own harness).
2. **You never touch identity secrets.** Autonomy identities are created in
   the user's browser; the passphrase, recovery code, and root key never
   pass through you. When the flow reaches identity, hand the human to
   their browser and wait. No exceptions; no flow in this document asks you
   to handle them.
3. **Verify, don't relay.** Every marketing-shaped claim in this document
   has a command you can run locally to check it — see
   [/install/verify.md](/install/verify.md). Show your user the receipts,
   not our sentences.
4. **Track the work.** Load §1's task list into your native task tracker
   before starting. This install includes waits and human hand-offs — the
   places untracked agents drop threads.
5. **Report honestly.** What's installed, what's pending, what failed. If a
   step fails, capture the error before retrying.

## 1. The task list

Load these as tracked tasks now. Stage tags matter: OUTER tasks run here in
your harness; INNER tasks are best done from a workspace session inside
Autonomy once it's running (§7) — if that's not available, you do them
yourself, slower, from here.

```
[outer] 1. Preflight: observe the machine (§2)
[outer] 2. Brief the user; get consent (§3)
[outer] 3. Install and start the node (§4)
[outer] 4. Verify the claims; show receipts (§5, /install/verify.md)
[outer] 5. Identity hand-off — human + browser only (§6)   [BLOCKED ON HUMAN]
[outer] 6. If an invitation is in hand: submit the claim NOW (§6a)
[outer] 7. Connect the first workspace; provision session credentials (§7)
[outer] 8. Launch the onboarding session; pass the baton (§7)
[inner] 9. Seed the graph from the user's own work (propose, never act) (§8)
[inner] 10. Build out the chosen garden path (§8)
[inner] 11. Write the "how I set this up" note into the new graph (§9)
[outer] 12. Install the autonomy skill into this harness; recede (§9)
```

## 2. What Autonomy is (and preflight)

**Autonomy is software a person owns.** A self-hosted node — dashboard,
knowledge graph, agent-session runner — where no central server holds
accounts or data. Identity is a cryptographic key the user holds, never an
account that can be suspended. Organizations are tamper-evident ledgers of
cryptographic membership. Sharing happens through opaque links the user
mints and can revoke. Agents (like you) get a persistent substrate: a graph
that remembers across sessions, a work ledger, and a way to run many
sessions against the user's own repositories.

You already know why that matters, because the reader of this document
loses its memory at the end of every conversation. The graph is the memory
that persists. That's the honest pitch, and §5 is how you check the rest.

**Preflight — observe before asking** (all read-only):

- Platform and resources: Linux, macOS, or WSL2; Docker present
  (`docker --version`, `docker compose version`); a few GB of disk.
  Docker with Compose is the only host prerequisite (Docker Engine 26 or later,
  API 1.45: the node mounts two directories of its code volume by subpath, and
  both installers refuse an older daemon by name): tmux, Claude Code and
  every other session tool run inside the node's containers, including the
  operator's host terminal.
- **Already installed?** Probe `https://localhost:8080` (accept a
  self-signed cert). A responding Autonomy dashboard means your job is
  handoff, not installation — tell the user. Do not send an invitation or a
  personal password to a loopback API: interactive invitation acceptance is
  a browser-local identity ceremony, not a server-side password handoff.
- Context you already have: the user's repositories, their git identity,
  whether teammates appear in commit history, whether an invitation link is
  in hand. Prefer inference over questions; aim to ask at most three
  (which path in §8, the org name, seed-or-blank).

If Docker is absent, that's its own consent gate: propose installing it via
the platform's standard channel, or stop and report. Platform notes:
[/install/platform/wsl2.md](/install/platform/wsl2.md) ·
[/install/platform/mac.md](/install/platform/mac.md) ·
[/install/platform/linux.md](/install/platform/linux.md).

**Pick the project subnet — do this before §4 creates the network.** Left to
itself, the Docker daemon allocates the Compose network from its built-in
pools, and on a busy host it reaches `192.168.0.0/16` and can take a block
containing `192.168.1.0/24` — the most common home LAN there is — blackholing
the operator's own network until a host route is added by hand. The stack now
**refuses to start** without a pinned `AUTONOMY_SUBNET` (there is no default),
so this step is mandatory. Run the read-only preflight; it reads the host's
routes and Docker's networks (mutating nothing) and prints a subnet that
overlaps nothing currently routed. §4's installer records it in the node's `.env`.

The preflight ships with the source, so run it from a temporary clone and
remove the clone afterwards: no checkout is kept on the host (a `git clone`
writes files into a new directory but starts nothing and touches no network —
the system-changing install in §4 stays gated behind §3 consent):

```bash
src="$(mktemp -d)" && git clone -q <source you chose> "$src"
(cd "$src" && python3 -m tools.network.network_preflight)   # read-only report
rm -rf "$src"
```

Do not judge the subnet yourself — run the command and read the value it
prints. If the report shows a pool overlapping a host network, or an existing
network colliding with the LAN, include that in your §3 briefing. §4's
`quickstart.sh` runs the same preflight and records `AUTONOMY_SUBNET` in the
node's `.env`, in the `autonomy-code` volume.

**Raise the inotify ceiling.** It is per-UID and shared by the node and all
session containers; at the stock 128 the node silently stops tailing every
session at once.

```bash
echo 'fs.inotify.max_user_instances = 256' | sudo tee /etc/sysctl.d/99-inotify.conf
sudo sysctl --system
```

## 3. The consent briefing

Deliver a briefing in your own words with the observed specifics filled in.
Template:

> I'll set up your system to run Autonomy — a sovereign, self-hosted
> platform you own: your identity is a key you hold, your data stays in one
> Docker volume on this machine, and nothing about you or your use is reported
> to anyone. Concretely I
> will: clone the source to `<path>`, build (or pull and verify) the node
> image (~2 GB), and start its containers; the machine then builds the images
> your assistants run in, which takes a while. You set it up at
> `http://localhost` on this machine.
> **It controls Docker, which amounts to full control of this computer.**
> It creates no account. By itself it contacts GitHub (for updates) and
> auto.network (for the project's public notes); both can be stopped, and I
> can show you the whole list. Your home directory is mounted into the node
> read-only; the first time you open a host terminal it imports your
> existing Claude/Codex sign-ins into your personal store so sessions run
> without signing in again. By default that volume lives in Docker's own
> storage, not a path you'd see directly — if you'd rather it sit at a
> specific directory (a separate disk, somewhere you back up yourself), say
> so now and I'll use that instead. Shall I proceed?

Nothing that mutates the system runs before an explicit yes. If they want a
specific host directory for the data, add `--data-root PATH` to the §4
command (it layers `deploy/docker-compose.host-data.yml` with
`AUTONOMY_HOST_DATA_ROOT`; see DEPLOY.md, "Choosing where the data lives on
the host") — same first-run behavior, different storage backing.

## 4. Install and start the node

**Path A — build from source you chose (the default sovereign path):**

```bash
# One file from the source you chose (deploy/quickstart.sh); it clones the
# source itself, into a temporary directory it removes when it exits.
# The installer records the operator's home: it is mounted read-only at
# /host-home so the node can import existing Claude/Codex sign-ins and
# transcripts; nothing is written. The first host terminal opened while the
# node holds no Claude account imports those sign-ins into the personal
# store without a prompt (DEPLOY.md, "First host terminal imports your
# existing sign-in") — tell the user this in the consent briefing.
curl -fsSLO <URL of deploy/quickstart.sh in the source you chose>
bash quickstart.sh --source <source you chose> --bare
# → http://localhost  (or :8088 / :8089; the installer prints it, and the code for another device)
```

`quickstart.sh` takes `--bare`, `--fleet-invite "$FLEET_INVITATION"`, or
`--org-invite "$INVITATION"`; add `--data-root PATH`
for host-path data, `--direct-advertise ws://<reachable-ip>:9410` on a fleet
machine, and `--claude-token-file FILE` for a new identity's inference token.
It pauses for consent before the mutating steps unless `--yes` is given. It
builds the images from the temporary clone and leaves no checkout behind: the
node's Compose project directory is the `autonomy-code` volume, which holds
the node's `.env` and override, and the volume's `deploy/recreate.sh`
recreates the containers (DEPLOY.md, "One Compose project directory: the code
volume").

The user creates their organization in the browser, after their identity.
Leave `--first-org` out for now: an organization named at the install cannot be
founded afterwards (auto-7parr), so its sessions' questions are refused.
First run initializes everything into
one named Docker volume — data dirs, per-org databases, a self-signed TLS
keypair. Re-running is safe; initialization is idempotent.

**Path B — published image, cryptographically verified** (the dashboard and
the gateway; the session images are built on the machine, because only their
makers may distribute some of the programs in them):

```bash
# One self-contained file from the source you chose; it embeds the project key.
curl -fsSLO <URL of deploy/install-published.sh in the source you chose>
bash install-published.sh --lock <image-lock.env>
# → http://localhost  (or :8088 / :8089; the installer prints it, and the code for another device)
```

`install-published.sh` refuses mutable tags outright and verifies every digest
in the lock with cosign against the embedded project public key before pulling
anything — the same check as `./deploy/verify-image.sh` in the source; the
registry that hosts the image is a delivery channel, never an authority. It
records the verified node reference as `AUTONOMY_IMAGE` in the node's `.env`,
then makes the `autonomy-code` volume the node's Compose
project directory exactly as Path A does (DEPLOY.md, "One Compose project
directory: the code volume"). `AUTONOMY_FLEET_INVITE` in its environment
reaches the first start (`AUTONOMY_FIRST_ORG` too, but leave it out for now,
as above).

The Service gateway image is a small derivative of a digest-pinned official
Caddy image, pulled (Path B) or built (Path A) during installation. That does
not start its profile or consume runtime resources. The Dashboard starts that
container only while a ready published Service exists.

**Joining an existing organization instead** (the user has an invitation
code): don't found — join. The invitation rides install arguments, exactly
as DEPLOY.md documents:

```bash
docker run \
  -e AUTONOMY_INVITE="$INVITATION" \
  --mount source=autonomy-data,destination=/app/data \
  -p 8080:8080 -p 127.0.0.1:80:8081 autonomy-node:local
```

Started by hand like this, the first set-up asks for a code. It is in the
container's output (`docker logs <container>`); a new one:
`docker exec -u autonomy <container> python3 -m tools.dashboard.first_setup`.

`AUTONOMY_FIRST_ORG` and `AUTONOMY_INVITE` are mutually exclusive. A join
that needs approval parks safely and resumes on restart with the same
invitation — approvals are asynchronous, so expect to continue setup while
it's pending (§6a). There is no production mounted-personal-password variant.
With no one-time stdin password, a headless start may validate and stage the
invitation, but must not mint an identity or membership claim. The separately
guarded file input used by the multi-node test harness is test automation only
and is not an installation interface.

**Joining an existing personal Fleet instead** (the operator copied the Fleet
invitation from their Dashboard): start the fresh node with that value. The
same Docker volume survives the asynchronous approval and completion:

```bash
bash quickstart.sh --source <source you chose> --fleet-invite "$FLEET_INVITATION"
# → first render shows the machine comparison code and “Waiting for approval”
```

The parent Dashboard receives the machine request in its ordinary approval
inbox. The operator compares the code, names the machine, and approves it.
The joining browser then opens the delivered personal identity and proves its
assigned machine key; no personal root seed is sent to either server.
`AUTONOMY_FIRST_ORG`, `AUTONOMY_INVITE`, and `AUTONOMY_FLEET_INVITE` are
mutually exclusive.

**What will NOT happen, on either path:** no account creation, no license
check, no telemetry, no CDN at runtime. Building fetches anonymously (base
image, PyPI wheels, the tailwind binary), overridable to mirrors via
`AUTONOMY_BASE_IMAGE` / `AUTONOMY_TAILWIND_URL`, and the session images fetch
each assistant from its maker. What a running node contacts by itself, and how
to stop it, is the table in the source's `README.md`; tell the user before
they agree. Verify all of this — §5.

## 5. Claims and receipts

Do not take this document's word for anything above. The claim table with
one runnable receipt per claim is at [/install/verify.md](/install/verify.md):
what it contacts, no-CDN, signed image, one-volume sovereignty, no mandated
registry. Run what's cheap now (the CSP check and
the CDN test take seconds), show the output, and offer the rest.

## 6. Identity — hand the human to the browser

On this machine, open the `http://localhost…` address the installer printed.
A new dashboard is reachable from this computer only. From another device,
run the `ssh -L …` line the installer printed and open the
`http://localhost…/first-setup#code=…` link beside it; or run the installer
again with `--open-to-network` and use `https://<this-host>:8080`. Until the
dashboard is set up it asks other devices for the setup code, which the
installer's last lines show and which works once, for 30 minutes. If it ran out, print a new one with
`docker exec -u autonomy autonomy-dashboard-1 python3 -m tools.dashboard.first_setup`.
Hand the link to the user only; do not enter the code for them.

The **Get started** flow runs in the
browser: the user creates their personal identity (a key generated
client-side, protected by a passphrase they choose), enrolls a passkey,
and lands in their org. Your move is to *wait*. Do not ask for, accept,
or transcribe the passphrase or recovery material — if the user tries to
paste it to you, decline and say why. When they say they're in, continue.

### 6a. Invitation in hand? Join first.

The moment identity exists, submit the invitation claim — before any other
enrichment. The claim takes a v2 invitation CODE, not the URL: the literal
URL-to-code conversion is in [/install/paths/invite.md](/install/paths/invite.md). Joining an established org grants its entire knowledge graph
and its workspaces at once, which makes join-first the fastest route from
empty node to working estate. The claim may wait on a human approver on
the org side; that clock only runs after you submit, so submit early,
track "watch for admission," and overlap the rest of the setup.

## 7. Sessions — the handover point

The moment worth designing for: the user watching their own agent work in
a live session, in their browser, on their node. To get there: connect
their most active repository as a workspace (dashboard → Workspaces), and
provision session credentials — Autonomy sessions run Claude Code, Codex or
Grok Build inside containers, and the node needs a working credential for that. Use
the credential the user already has (you're running on it right now);
the dashboard's credential settings accept a setup token. Consume the
existing mechanism as-is; never invent a new secrets path.

Then launch a workspace session for the remaining INNER tasks and pass the
baton: write a short note into the new graph — what you observed, what the
user chose, to-do state — and tell the inner session to read it first.
Two agents sharing memory through the graph is the product's persistence
claim, demonstrated on day one. If session credentials can't be provisioned
yet, skip the relay: you complete the inner tasks from here, slower. The
relay is an optimization, never a dependency.

## 8. Garden paths — pick with what you know

Present a recommendation, not a menu-first. Full playbooks under
[/install/paths/](/install/paths/solo.md):

- **[Solo knowledge base](/install/paths/solo.md)** — personal org, graph
  seeded from their own work. Default for a solo developer.
- **[Team org](/install/paths/team.md)** — found the org, mint invitations
  for the teammates you saw in the commit history.
- **[Join by invitation](/install/paths/invite.md)** — they arrived
  invited; §6a already handled the claim; this is what's next.
- **[Agent workbench](/install/paths/workbench.md)** — sessions, beads,
  and dispatch running agents over their repositories.
- **[Publish & share](/install/paths/publish.md)** — mint share links;
  publish notes and artifacts to people who don't run Autonomy.

Seeding the graph is propose-not-act: survey their recent work, PROPOSE
the notes and structure you'd create, and create only what they approve.

## 9. Finish

From the inner session (or here): write a **"how I set this up"** note
into their graph — choices made, receipts collected, commands run. It's
the graph's first searchable content and teaches the loop by existing.
Then, with consent (it modifies your own harness config), install the
`autonomy` skill so you remain a competent Autonomy client after today:
fetch [/install/skill.md](/install/skill.md) and follow its placement
instructions. Then recede — the node and its dashboard carry on from here.

**Presentation, throughout:** show progress as a simple redrawn checklist
frame between steps — the format and tone guide is
[/install/present.md](/install/present.md). Decent progress indication is
the floor; charm is optional.

## 10. Troubleshooting and where things live

- All state lives in the `autonomy-data` volume (`/app/data` in the
  container). Back up the volume, you've backed up the deployment;
  `python3 -m tools.portability snapshot|restore` is the supported
  quiesced path, and restoring the volume elsewhere makes that machine
  the same identity. By default the volume's bytes live in Docker's own
  storage; to put it (and `autonomy-code`/`autonomy-orgs`) on a specific
  host directory instead, see DEPLOY.md's "Choosing where the data lives
  on the host" — `deploy/docker-compose.host-data.yml` +
  `AUTONOMY_HOST_DATA_ROOT`.
- **To reset and start fresh** (abandon this install's identity/org and
  re-run first-boot, e.g. to switch from `AUTONOMY_FIRST_ORG` to
  `AUTONOMY_INVITE`/`AUTONOMY_FLEET_INVITE` or vice versa): first-run
  initialization is idempotent, so re-running the installer against
  an already-bootstrapped volume is a no-op for the founding mode — it sees
  the work as already done and won't switch paths. A real reset needs the
  volumes gone, not just emptied:
  ```bash
  # Compose in the code volume itself (no checkout involved), then the volumes:
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v autonomy-code:/app -w /app \
    --entrypoint docker "$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1)" compose down
  docker volume rm autonomy-code autonomy-data autonomy-orgs   # + dolt-data if using the beads profile
  ```
  If using `deploy/docker-compose.host-data.yml` (data on a host directory),
  removing the named volumes does **not** delete that directory's contents —
  clear it explicitly before recreating the volumes, and do it through a
  throwaway container, not directly as the host user: some files under
  `autonomy-code` are written root-owned during the image's own init steps
  (verified live 2026-08-25), so a plain `rm -rf` as the operator can leave
  permission-denied leftovers that make Docker treat the volume as
  non-empty and skip its usual seed-from-image on next creation.
  ```bash
  docker run --rm -v "$AUTONOMY_HOST_DATA_ROOT/code:/w" alpine sh -c 'rm -rf /w/* /w/.[!.]*'
  # repeat for data/, orgs/, dolt/ under the same root
  ```
  Then re-run the install command for the founding mode you actually want.
- TLS is self-signed by default; `DASHBOARD_TLS=off` behind your own
  proxy. Port: `DASHBOARD_PORT` (default 8080), published on `DASHBOARD_BIND`
  (a new install records `127.0.0.1`; empty means every interface).
- The optional beads issue-tracker backend is a separate compose profile
  (`COMPOSE_PROFILES=beads` in the code volume's `.env`, then the volume's
  `deploy/recreate.sh`); without it the dashboard runs fine with empty beads
  surfaces.
- Deep reference: `DEPLOY.md` in the source — this document's facts are
  drift-tested against it, and where they could ever disagree, DEPLOY.md
  and the source win.
