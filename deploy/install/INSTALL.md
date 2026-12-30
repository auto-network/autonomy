# Install Autonomy

You are probably a coding agent whose user said something like *"install
Autonomy from auto.network/install."* This document is written for you. It
tells you what Autonomy is, how to install and verify it, how to onboard
your user well, and how to check every claim it makes on the machine in
front of you. A human reading this directly: welcome — every command works
by hand too, and the browser version of this page has a copy button for
handing it to your agent.

Canonical source: `deploy/install/INSTALL.md` in the Autonomy repository,
<https://github.com/auto-network/autonomy>. The copy served at
`auto.network/install` is convenience distribution, not a control point: where
they differ, the repository wins. *The source*, below, is
`https://github.com/auto-network/autonomy.git`, or a copy of it your user names.

---

## 0. Your contract as the installing agent

Follow these regardless of which path you take below:

1. **Consent before mutation.** After preflight (read-only), brief your
   user on exactly what will change and ask before proceeding. A template
   is in §3. Re-ask at each later privilege step (installing Docker itself,
   installing a skill into your own harness).
2. **You never touch identity secrets.** Autonomy identities are created in
   the user's browser; the password, recovery code, and root key never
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
[outer] 6. If an invitation is in hand: they paste its link there (§6a)
[outer] 7. Launch the onboarding session; pass the baton (§7)
[inner] 8. Seed the graph from the user's own work (propose, never act) (§8)
[inner] 9. Build out the chosen garden path (§8)
[inner] 10. Write the "how I set this up" note into the new graph (§9)
[outer] 11. Install the autonomy skill into this harness; recede (§9)
```

## 2. What Autonomy is (and preflight)

**Autonomy is software a person owns.** It is open source, under the MIT licence
(`LICENSE` in the source). A self-hosted node — dashboard,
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

- On a Mac or on Windows read its platform page first
  ([mac.md](/install/platform/mac.md), [wsl2.md](/install/platform/wsl2.md)), and
  tell the user what it says hasn't been tried there.
- Platform and resources: Linux, macOS, or WSL2; Docker present
  (`docker --version`, `docker compose version`); about 20 GB of free disk.
  Docker with Compose is what Autonomy itself needs (Docker Engine 26 or later,
  API 1.45: the node mounts two directories of its code volume by subpath, and
  both installers refuse an older daemon by name): tmux, Claude Code and
  every other session tool run inside the node's containers, including the
  operator's host terminal. On the machine, Path A (§4) also needs `git` and
  Python 3, Path B only `curl`. The check of the subnet below and the receipts in
  §5 need `git` and Python 3 on either path. Skip those checks if one is missing.
- **Already installed?** `docker ps -a --filter name=autonomy-dashboard-1`. If it
  is there, your job is handoff or an update (§10), not installation: tell the
  user.
- Context you already have: the user's repositories, their git identity,
  whether teammates appear in commit history, whether an invitation link is
  in hand. Prefer inference over questions; aim to ask at most three
  (which path in §8, the org name, seed-or-blank).

If Docker is absent, that's its own consent gate: propose installing it via
the platform's standard channel, or stop and report. Platform notes:
[/install/platform/wsl2.md](/install/platform/wsl2.md) ·
[/install/platform/mac.md](/install/platform/mac.md) ·
[/install/platform/linux.md](/install/platform/linux.md).

**The project's subnet.** Left to
itself, the Docker daemon allocates the Compose network from its built-in
pools, and on a busy host it reaches `192.168.0.0/16` and can take a block
containing `192.168.1.0/24` — the most common home LAN there is — blackholing
the operator's own network until a host route is added by hand. So the stack
**refuses to start** without a pinned `AUTONOMY_SUBNET`. Both of §4's installers
choose one that overlaps nothing currently routed and record it in the node's
`.env`: you need do nothing. To see it before you ask for consent, on Linux, run
the same read-only check from a temporary clone; it changes nothing:

```bash
src="$(mktemp -d)" && git clone -q https://github.com/auto-network/autonomy.git "$src"
(cd "$src" && python3 -m tools.network.network_preflight)   # read-only report
rm -rf "$src"
```

If the report shows a pool overlapping a host network, or an existing network
colliding with the LAN, include that in your §3 briefing.

**Raise the inotify ceiling** (Linux and WSL2 only, not on a Mac). It is per-UID and shared by the node and all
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
> Docker volume on this machine, and Autonomy reports nothing about you or your
> use. The assistants you sign in to talk to their own makers. Concretely I
> will: fetch the signed release and check its signature (or build it from the
> source), and start its containers; the machine then builds the images your
> assistants run in, about ten minutes, longer on a slow connection. All of it
> takes about 20 GB of disk. You set it up at `http://localhost` on this machine.
> **It controls Docker, which amounts to full control of this computer.**
> It creates no account. By itself it contacts GitHub, to see whether there is an
> update, which you can switch off, and the makers of what your assistants run on,
> when it builds their images. I can show you the whole list. Your home directory is mounted into the node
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

**Which of the two?** Path B, a signed release, is the quicker: nothing of
Autonomy itself is built on the machine, and the images' signature is checked.
Path A builds everything from the source, for a user who wants to run what they
can read. The rest of this document is the same for both.

**Add `--yes` to the command** when you run it and nobody can type an answer into
it. The installer asks before it changes anything; without an answer it stops, and
nothing is installed. The user's yes to your briefing (§3) is that answer.

**To keep their AI sign-ins out,** give the installer an empty folder in place of
their home:

```bash
mkdir -p "$HOME/autonomy-no-sign-ins"
# then add to either command: --host-home "$HOME/autonomy-no-sign-ins"
```

**Path A — build from the source:**

```bash
# One file from the source (deploy/quickstart.sh); it clones the
# source itself, into a temporary directory it removes when it exits.
# The installer records the operator's home: it is mounted read-only at
# /host-home so the node can import existing Claude/Codex sign-ins and
# transcripts; nothing is written. The first host terminal opened while the
# node holds no Claude account imports those sign-ins into the personal
# store without a prompt (DEPLOY.md, "First host terminal imports your
# existing sign-in") — tell the user this in the consent briefing.
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/quickstart.sh
bash quickstart.sh --source https://github.com/auto-network/autonomy.git --bare
# → http://localhost  (or :8088 / :8089; the installer prints it, and the code for another device)
```

`quickstart.sh` takes `--bare` or `--fleet-invite "$FLEET_INVITATION"`. An
organization's invitation isn't given to it: in the set-up, the person chooses
"I have an invitation" and pastes the link there. Add `--data-root PATH`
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
# The release: the newest .env in https://github.com/auto-network/autonomy/tree/master/deploy/releases
# The installer is one self-contained file; it embeds the project key.
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/install-published.sh
bash install-published.sh --lock https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/releases/<that file>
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

**Joining an existing organization instead** (the user was invited): the
invitation isn't given to an installer. Install as above with `--bare`; in the
set-up the user chooses "I have an invitation" and pastes the link there.
Somebody in the organization may have to approve it, so expect to continue the
setup while it's pending (§6a).

**A second computer of the user's own instead:** on their first one they open
Synchronization, then "Add another computer", and copy the code. Start the new
one with it:

```bash
bash quickstart.sh --source https://github.com/auto-network/autonomy.git --fleet-invite "$FLEET_INVITATION"
# or, from a release: AUTONOMY_FLEET_INVITE="$FLEET_INVITATION" bash install-published.sh --lock ...
# → first render shows the machine comparison code and “Waiting for approval”
```

The parent Dashboard receives the machine request in its ordinary approval
inbox. The operator compares the code, names the machine, and approves it.
The joining browser then opens the delivered personal identity and proves its
assigned machine key; no personal root seed is sent to either server.
`AUTONOMY_FIRST_ORG` and `AUTONOMY_FLEET_INVITE` are mutually exclusive.

**What will NOT happen, on either path:** no account creation, no license
check, no report of your use by Autonomy, no CDN at runtime. Building fetches anonymously (base
image, PyPI wheels, the tailwind binary), overridable to mirrors via
`AUTONOMY_BASE_IMAGE` / `AUTONOMY_TAILWIND_URL`, and the session images fetch
each assistant from its maker. What a running node contacts by itself, and how
to stop it, is the table in the source's `README.md`; tell the user before
they agree. Verify all of this — §5.

**The installer ends before everything is ready.** The dashboard answers, but the
images sessions run in are still being built, about ten minutes, longer on a slow
connection. Tell the user, and that they can set Autonomy up meanwhile (§6). This
says `building`, `ready`, or `failed` and why:

```bash
docker exec -u autonomy -w /app autonomy-dashboard-1 python3 -c 'from pathlib import Path
from agents.image_builder import base_state
s = base_state(Path("/app")); print(s["state"], s["reason"] or "")'
```

After `failed` the dashboard tries again by itself.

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
again with `--open-to-network` and use `https://<this-host>:8080` (or the port you
gave with `--port`). Until the
dashboard is set up it asks other devices for the setup code, which the
installer's last lines show and which works once, for 30 minutes. If it ran out, print a new one with
`docker exec -u autonomy autonomy-dashboard-1 python3 -m tools.dashboard.first_setup`.
Hand the link to the user only; do not enter the code for them.

The set-up opens in the browser. In this order, the user

1. gives their name, and a picture if they like;
2. finds the dashboard a home: **Autonomy Network** (a public address),
   **Tailscale / Private VPN**, or **Local machine only**. For a public address they
   see **Computer name** and **Account name** on one page, both proposed, with
   **Subdomain** and **Domain** when there is more than one to choose from. They can
   use a domain of their own. Anybody may see the names. Autonomy Network asks
   once more before it connects. The address is usually there within minutes; in
   rare cases it takes days. Until then they can go on at this computer, and it
   comes by itself. Whoever waits goes on there, so the page moves; for whoever
   went on here, the front page says when it's ready. If the page says
   **Registration closed**, they press **Continue without it** and use Autonomy at
   this computer.
   The way in can be changed later, under Synchronization;
3. gets three ways back in, on one page: a recovery code to keep, a password, and
   a passkey ("Not now" leaves it for later);
4. reads how their vault keeps secrets;
5. creates an organization, joins one, or goes on alone ("Just me for now");
6. signs in to Claude, ChatGPT or Grok, chooses a look for Auto, their first agent,
   and how updates come, and presses **Launch Auto**. That starts Auto's session at
   once, on their plan with the maker of the AI they signed in to. The front page
   opens with Auto's introduction and then cards to fill in, such as "Plan a trip to
   Lisbon". While the sessions are still being prepared, about ten minutes, the page
   says "Preparing sessions…" and keeps what they send. Without a sign-in no session
   starts, and the page says that no assistant is connected yet.

**If the page was closed in between,** nothing is lost: on the same computer, in the
same browser, the set-up goes on where it stopped. In another browser it needs the
recovery code, once that is saved. Never advise "Start again" or a new
installation because a page was closed.

**Tailscale / Private VPN** needs HTTPS in Tailscale for this computer first
(`tailscale serve`). The set-up doesn't check it. Without it their browser shows a
certificate warning at that address, or nothing.

Their identity's key is made in the browser and never passes through you. Your
move is to *wait*. Do not ask for, accept, or transcribe the password or
the recovery code — if the user tries to paste it to you, decline and say why.
When they say they're in, continue.

### 6a. Invitation in hand? Join first.

Joining an established organization grants its knowledge graph and its
workspaces at once, the fastest route from an empty node to a working one. In
the set-up, where it offers to create an organization, the user chooses "I have
an invitation" and pastes the link they were sent. Don't open or convert it for
them. Before they paste it, tell them: "The other members can then write to your
sessions there, and your sessions act on it. Members can also change the
organization's workspaces. Where you trust the organization fully, its workspaces
decide what a session may do on your computer. Join only people you trust with that."
Somebody in the organization may have to let them in, so do this early,
track "watch for admission", and go on with the rest.

## 7. Sessions — the handover point

The moment worth designing for: the user watching their own agent work in
a live session, in their browser, on their node. Autonomy sessions run Claude
Code, Codex or Grok Build inside containers. The user signs in to theirs at the
end of the set-up, on the page, with the account they already have; never carry
a token or a sign-in there yourself. If a workspace doesn't start, `graph workspace
doctor` in a session says what it still needs.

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
- **[Agent workbench](/install/paths/workbench.md)** — sessions with
  agents that work on their repositories, and a list of tasks.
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
instructions. Before you go, tell them: "Your computer makes no backup until you
choose a place for it on the Backup page." Then recede — the node and its dashboard
carry on from here.

**Presentation, throughout:** show progress as a simple redrawn checklist
frame between steps — the format and tone guide is
[/install/present.md](/install/present.md). Decent progress indication is
the floor; charm is optional.

## 10. Updating, removing, troubleshooting

- **Update:** the user does it from the menu. Running sessions go on, and new
  ones start as before; only the page may be away for a moment. If it doesn't
  come back, the source's `README.md` has the way back. To have
  a newer release's signature checked, rerun Path B with its file instead.
- **Remove:** `deploy/remove.sh` from the source shows everything it would delete,
  asks, and deletes only what is Autonomy's: the user's notes and keys too. Have
  them make a backup first, and let them type the word themselves.
- **A port is in use:** the installer says so before it does anything, and names
  one that is free (`--port`).

- All state lives in the `autonomy-data` volume (`/app/data` in the
  container). Back up the volume, you've backed up the deployment;
  `python3 -m tools.portability snapshot|restore` is the supported
  quiesced path, and restoring the volume elsewhere makes that machine
  the same identity. By default the volume's bytes live in Docker's own
  storage; to put it (and `autonomy-code`/`autonomy-orgs`) on a specific
  host directory instead, see DEPLOY.md's "Choosing where the data lives
  on the host" — `deploy/docker-compose.host-data.yml` +
  `AUTONOMY_HOST_DATA_ROOT`.
- **To start afresh,** remove it as above and install again: rerunning an
  installer over an existing installation keeps its identity and its data. With
  the data in a directory of the host (`deploy/docker-compose.host-data.yml`),
  that directory stays; clear it through a container, because some files in it
  belong to root:
  ```bash
  docker run --rm -v "$AUTONOMY_HOST_DATA_ROOT/code:/w" alpine sh -c 'rm -rf /w/* /w/.[!.]*'
  # repeat for data/, orgs/, dolt/ under the same root
  ```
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
