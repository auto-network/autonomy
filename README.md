# Autonomy

A place on your own computer where you and your AI assistants work together.
You start them, watch them and answer them in your browser, from any of your
devices. What they learn stays with you, in notes that you and they can search.

There is no account with us, and your work stays on your machines.

> **Early.** Autonomy runs every day for the people who make it. Few others
> have installed it yet. Expect rough edges, and keep a backup
> ([`DEPLOY.md`](DEPLOY.md), "Portable snapshot and restore"). An organization
> you haven't shared yet can only be opened to others from the computer you
> created it on. Without a backup of that computer it stays yours alone.

## What you need

- Linux on an Intel or AMD processor. Windows with WSL2 has been tried. Macs
  with an Apple processor are not supported yet.
- [Docker](https://docs.docker.com/engine/install/) with Compose, and about
  20 GB of free disk space, more as you work.
- Your own access to an AI assistant: Claude Code, Codex or Grok. You pay its
  maker, by its maker's terms.

**Autonomy controls Docker, and whoever controls Docker controls the whole
computer.** It needs that to start your assistants, each in a container of its
own. Install it only on a machine where that is acceptable to you.

## Install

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

Either asks before it changes anything and prints the address to open.

**The first assistant takes about ten minutes.** Your machine first builds the
images assistants run in; with a slow connection it takes longer. Meanwhile you
set Autonomy up in the browser. If you ask for a session before the images are
ready, the page says so, and the session starts by itself once they are.

An assistant can do the installation for you: give it [`deploy/install/INSTALL.md`](deploy/install/INSTALL.md).

**Update:** from the menu; or, if you installed from a release, download
`install-published.sh` again and run it with the newer release. It keeps your
data and settings. The signature covers a release's images; an update from the
menu takes the newest code from this repository, unsigned.

**Remove:** see [Removing it](#removing-it).

## What it contacts by itself

There is no usage reporting and no licence check. These connections happen
without your asking, as recorded on a new installation in December 2026:

| To | When and why | Stop it |
|---|---|---|
| github.com | Every 6 hours, to see whether there is an update | The choice "Automatically check for and notify me of updates" at the first set-up |
| relay.auto.network | From the first start, to fetch the public notes of the Autonomy project; for now about every 12 seconds, also if you chose "This computer only". It sees your network address, nothing of your work | In a host terminal: `graph follow remove autonomy` |
| Docker, Ubuntu, Node.js, npm, Python, GitHub, Google (for Chrome) and the assistants' makers | When the images your assistants run in are built, and when they are renewed | No assistant runs without them |

Off until you switch it on:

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

Your assistants contact their makers, and whatever your work asks of them.

## Removing it

This deletes Autonomy **and everything in it**: notes, sessions, keys. Make a
backup first ([`DEPLOY.md`](DEPLOY.md), "Portable snapshot and restore").

```bash
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v autonomy-code:/app -w /app \
  --entrypoint docker "$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1)" compose down
docker volume rm autonomy-code autonomy-data autonomy-orgs
```

Then restart the computer (with Docker Desktop: restart Docker). Until then the
keys Autonomy worked with stay in its memory.

Images and other volumes whose names begin with `autonomy` stay until you
delete them: `docker images`, `docker volume ls`. If you chose a folder of your
own for the data, see `deploy/install/INSTALL.md`, "To reset and start fresh".

## More

- [`DEPLOY.md`](DEPLOY.md): running it, updates, backups, releases
- [`THIRD-PARTY.md`](THIRD-PARTY.md): the parts made by others
- **Terms of use:** not settled in this repository yet. Until a file `LICENSE`
  is here, none are granted.
