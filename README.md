# Autonomy

Autonomy is software that runs AI assistants on your own computer. You start them,
watch them and answer them in your browser, from any of your devices. Your
assistants write what they learn into notes on your computers, and you and your
assistants can search these notes.

You do not need an account with us, and your work is stored on your own computers.

> **Autonomy is an early release.** Its developers use it every day, and it still
> has faults. Set up a backup: open **Backup** in the menu and choose a place for
> it, preferably another disk. Autonomy then makes one backup a day. It makes no
> backup until you choose a place. [`DEPLOY.md`](DEPLOY.md), "Portable snapshot
> and restore", explains how to restore a backup. If you lose your computer and
> have no backup, nobody can restore the key of an organization that you created.
> A second computer of yours also receives that key, but it does not replace a
> backup, because what you delete on one computer is deleted on the other.

## What you need

- One of these systems:
  - Linux on an Intel, AMD or ARM processor.
  - macOS on a Mac with an Apple processor. Nobody has tried to install a release
    there yet.
  - Windows with the Windows Subsystem for Linux (WSL2). Follow the [steps for
    Windows](deploy/install/platform/wsl2.md). We saw Autonomy work on Windows
    Server 2025 with Ubuntu 26.04 in December 2026. Nobody has tried it on Windows
    10 or 11 yet. The installer asks whether it may add an entry to the programs
    that Windows starts when you sign in. Without this entry, Windows stops
    Autonomy when you close the last Ubuntu window.
- [Docker](https://docs.docker.com/engine/install/) 26 or newer, with Compose.
- About 20 GB of free disk space. Autonomy uses more as you work.
- Your own access to Claude Code, Codex or Grok. You pay the company that makes
  the assistant, under its terms.

**Autonomy controls Docker, and whoever controls Docker controls the whole
computer.** Autonomy needs this control to start your assistants, each in a
container of its own. Install Autonomy only on a computer where you accept that.

## Install

If you already use Autonomy on another computer, do not run the commands below.
Open **Synchronization** on that computer and choose **Add another computer**.

To build Autonomy from the source on your computer, run:

```bash
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/quickstart.sh
bash quickstart.sh --source https://github.com/auto-network/autonomy.git --bare
```

To install a signed release from [`deploy/releases/`](deploy/releases), run:

```bash
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/install-published.sh
bash install-published.sh --lock <address of the release's .env file>
```

Both installers ask before they change anything, and both print the address to
open. At first, only the computer on which you installed Autonomy can open that
address.

**To use Autonomy from your phone or another computer,** choose one of two ways
during the first set-up: an address at auto.network, or your own Tailscale
network. For Tailscale, set up HTTPS in Tailscale first. At times auto.network
does not accept new users. The set-up then tells you, and you continue without
auto.network. After each restart of the computer that runs Autonomy, sign in on
that computer once. Your address does not answer until you have signed in.

The option `--open-to-network` also makes Autonomy reachable from the other
devices in your local network, but not on Windows.

**Starting the first assistant takes about ten minutes,** and longer on a slow
connection, because your computer first builds the images in which assistants run.
You can set up Autonomy in the browser during this time. If you ask for a session
before the images are ready, the page tells you, and the session starts
automatically when they are ready.

An AI assistant can install Autonomy for you. Give it
[`deploy/install/INSTALL.md`](deploy/install/INSTALL.md).

**To update Autonomy,** use the menu. If you installed a release, the menu offers
the next release and downloads its finished images. Your data and settings are
kept. The menu uses the code and images that this repository names and does not
check a signature. To have the signature of the images checked, download
`install-published.sh` again and run it with the newer release instead.

**If the page does not come back after an update,** wait ten minutes first,
because a slow computer can take that long. If you installed a release, you can
then return to the release that you had before. Its file is still on your
computer:

```bash
docker run --rm -v autonomy-data:/data alpine cat /data/release/installed.env > before.env
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/install-published.sh
bash install-published.sh --lock before.env --allow-downgrade
```

Your data is kept, and running assistants continue to run. If automatic updates
are on, you do not have to do anything else, because Autonomy does not download
the failed version again automatically.

**To remove Autonomy,** see [Removing it](#removing-it).

## What it contacts by itself

Autonomy does not check for a license. It makes the connections in this table
without asking you. They were recorded on a new installation in December 2026.

| Connection to | When and why | How to stop it |
|---|---|---|
| github.com | Every 6 hours, to check for an update | Switch off "Automatically check for and notify me of updates" during the first set-up |
| Docker, Ubuntu, Node.js, npm, Python, GitHub, Google (for Chrome) and the companies that make the assistants | When Autonomy builds or renews the images in which your assistants run | Assistants cannot run without these images |

Autonomy makes the following connections only after you sign in to a service,
store a key or switch on a function:

- **The company whose AI you signed in to,** from the moment you press **Launch
  Auto** at the end of the set-up. Auto, your first assistant, then starts and
  greets you, which uses your plan.
- **auth.openai.com,** about twice a day, if you signed in to ChatGPT. This
  connection keeps your sign-in valid.
- **api.anthropic.com,** every 15 minutes for each Claude account, if you switch
  this function on. Autonomy sends a message of one token, which uses your plan,
  to find out how much of the plan is left.
- **openrouter.ai,** if you store a key for it. Autonomy sends the questions that
  your assistants ask you, their progress reports and their summaries to
  OpenRouter. OpenRouter passes them on to the company that makes the model, and
  the model checks them for plain words before you see them. Every 15 minutes,
  Autonomy also asks OpenRouter how much the key has spent.
- **auto.network,** if you register there to reach your computers from elsewhere,
  to work with other people or to publish. auto.network passes on encrypted data
  that it cannot read, and stores some of this data for some time, for example
  what you share by a link. It sees who is connected and when.
- **Let's Encrypt,** if you use an address of your own.
- **The push service of the company that makes your browser,** if you use
  notifications.

Autonomy reports nothing about your use. Your assistants (Claude, Codex, Grok) are
made by other companies. The assistants connect to these companies, which may
record your use under their own rules, and to every service that your work
requires.

## Removing it

The commands below delete Autonomy **and all of its data**: notes, sessions and
keys. They also delete assistants that are running. Make a backup first
([`DEPLOY.md`](DEPLOY.md), "Portable snapshot and restore").

```bash
curl -fsSLO https://raw.githubusercontent.com/auto-network/autonomy/master/deploy/remove.sh
bash remove.sh
```

The script shows everything that it would delete and asks before it deletes
anything. Restart the computer afterwards, or restart Docker if you use Docker
Desktop. The keys that Autonomy used stay in the computer's memory until this
restart.

## More

- [`DEPLOY.md`](DEPLOY.md): operation, updates, backups and releases
- [`CONTRIBUTING.md`](CONTRIBUTING.md): how to report a problem, suggest an idea
  or take part
- [`SECURITY.md`](SECURITY.md): how to report a security vulnerability
- [`THIRD-PARTY.md`](THIRD-PARTY.md): third-party components and their licenses
- [`LICENSE`](LICENSE): the MIT License. Everybody may use Autonomy, change it and
  distribute it, also in products that cost money. The license text must stay with
  it. Third-party components keep their own licenses. The license does not cover
  names and logos.
