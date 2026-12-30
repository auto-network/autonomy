# Autonomy

A place on your own computer where you and your AI assistants work together.
You start them, watch them and answer them in your browser, from any of your
devices. What they learn stays with you, in notes that you and they can search.

There is no account with us, and your work stays on your machines.

> **Early.** Autonomy runs every day for the people who make it. Expect rough
> edges, and keep a backup: open **Backup** in the menu and choose where it
> goes, best another disk. From then on Autonomy makes one a day; until you
> choose, it makes none. How to bring one back: [`DEPLOY.md`](DEPLOY.md),
> "Portable snapshot and restore". If you lose your computer and have no backup,
> nobody can restore the key of an organization you created. A second computer of
> yours gets that key too, but doesn't replace a backup: what you delete on one is
> deleted on the other.

## What you need

- Linux on an Intel, AMD or ARM processor.
- Macs with an Apple processor: installing a release there has not been tried yet.
- On Windows, Linux inside it (WSL2): [step by step](deploy/install/platform/wsl2.md).
  Seen working on Windows Server 2025 with Ubuntu 26.04, not yet tried on
  Windows 10 or 11. The installer asks before it
  adds itself to the programs Windows starts when you sign in: without that,
  Windows stops it when you close the last Ubuntu window.
- [Docker](https://docs.docker.com/engine/install/) 26 or newer, with Compose,
  and about 20 GB of free disk space, more as you work.
- Your own access to an AI assistant: Claude Code, Codex or Grok. You pay its
  maker, by its maker's terms.

**Autonomy controls Docker, and whoever controls Docker controls the whole
computer.** It needs that to start your assistants, each in a container of its
own. Install it only on a machine where that is acceptable to you.

## Install

Already using Autonomy on another computer? Don’t start here. On that computer, open "Synchronization" and choose "Add another computer".

From the source, built on your machine:

```bash
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/quickstart.sh
bash quickstart.sh --source https://github.com/auto-network/autonomy.git --bare
```

Or from a signed release, listed in [`deploy/releases/`](deploy/releases):

```bash
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/install-published.sh
bash install-published.sh --lock <address of the release's .env file>
```

Either asks before it changes anything and prints the address to open. At first
only this computer can open it. For your phone or another computer you choose a
way at the first set-up: an address at auto.network, or your own Tailscale
network, where you set up HTTPS in Tailscale first. At times auto.network isn't
taking new users. The set-up then says so, and you go on without it. After this
computer restarts, sign in on it once. Until then your address doesn't answer.
`--open-to-network` also makes it reachable from the other devices in your local
network, but not on Windows.

**The first assistant takes about ten minutes.** Your machine first builds the
images assistants run in; with a slow connection it takes longer. Meanwhile you
set Autonomy up in the browser. If you ask for a session before the images are
ready, the page says so, and the session starts by itself once they are.

An assistant can do the installation for you: give it [`deploy/install/INSTALL.md`](deploy/install/INSTALL.md).

**Update:** from the menu. If you installed from a release, it offers the next
release and fetches its finished images. Your data and settings stay. The menu
takes code and images as this repository names them, without checking a
signature. To have the images' signature checked, download
`install-published.sh` again and run it with the newer release instead.

**If the page doesn't come back after an update,** give a slow computer ten
minutes first. If you installed from a release, you can then go back to the one
you had. Its file is still on your computer:

```bash
docker run --rm -v autonomy-data:/data alpine cat /data/release/installed.env > before.env
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/install-published.sh
bash install-published.sh --lock before.env --allow-downgrade
```

Your data stays, and assistants at work go on.
With automatic updates on there is nothing else to do: that version isn't fetched
again by itself.

**Remove:** see [Removing it](#removing-it).

## What it contacts by itself

There is no licence check. These connections happen without your asking, as
recorded on a new installation in December 2026:

| To | When and why | Stop it |
|---|---|---|
| github.com | Every 6 hours, to see whether there is an update | The choice "Automatically check for and notify me of updates" at the first set-up |
| Docker, Ubuntu, Node.js, npm, Python, GitHub, Google (for Chrome) and the assistants' makers | When the images your assistants run in are built, and when they are renewed | No assistant runs without them |

Off until you switch it on:

- **The maker of the AI you signed in to**, from the moment you press **Launch
  Auto** at the end of the set-up: Auto starts and says hello, on your plan.
- **auth.openai.com**, about twice a day, if you signed in to ChatGPT: to keep
  that sign-in valid.
- **api.anthropic.com**, every 15 minutes for each Claude account, a message of
  one token on your plan that shows how much of it is left.
- **openrouter.ai**, if you store a key for it: the questions your assistants
  put to you, their progress reports and their summaries go there, and on to
  the model's maker, to be checked for plain words before you see them. Every
  15 minutes it is also asked what the key has spent.
- **auto.network**, if you register there to reach your machines from
  elsewhere, to work with others or to publish. It passes on encrypted data it
  cannot read, keeps some of it for a while (what you share by a link, for
  one), and sees who is connected and when.
- **Let's Encrypt and your browser maker's push service**, if you use an
  address of your own or notifications.

Autonomy reports nothing about your use. Your assistants (Claude, Codex, Grok)
come from their makers: they talk to them, may count your use there by the
makers' own rules, and contact whatever your work asks of them.

## Removing it

This deletes Autonomy **and everything in it**: notes, sessions, keys, also
assistants that are at work. Make a backup first ([`DEPLOY.md`](DEPLOY.md),
"Portable snapshot and restore").

```bash
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/remove.sh
bash remove.sh
```

It shows everything it would delete and asks before it does. Then restart the
computer (with Docker Desktop: restart Docker): until then the keys Autonomy
worked with stay in its memory.

## More

- [`DEPLOY.md`](DEPLOY.md): running it, updates, backups, releases
- [`CONTRIBUTING.md`](CONTRIBUTING.md): report a problem, suggest something, take part
- [`SECURITY.md`](SECURITY.md): report a weakness
- [`THIRD-PARTY.md`](THIRD-PARTY.md): the parts made by others
- [`LICENSE`](LICENSE): the MIT licence. Everybody may use Autonomy, change it
  and pass it on, also in products that cost money. Keep the licence text with
  it. The parts made by others keep their own licences, and names and logos
  aren't in it.
