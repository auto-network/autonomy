"""Backups this computer makes by itself: when one is due, the small container
that makes it, and what is kept of how it went (auto-gm2cg).

The container (tools/node_backup.py) sees the data volume, the chosen folder
and this program's code, and nothing else: no network, no Docker, and of root's
rights only those over files. It has one fixed name, so Docker itself refuses
a second one, also while the dashboard is being handed over. It isn't tied to
the process that started it: whoever is the dashboard when it ends reads its
last line, writes the run's row and removes it. A run that died with the
computer is found the same way.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from tools.dashboard.plugins.backup.entrypoints.schemas import (
    PLACE_SET_ID,
    RUN_SET_ID,
    SCHEMA_REVISION,
)

logger = logging.getLogger(__name__)

NAME = "autonomy-backup"
STARTED = "autonomy.backup.started"
_CODE = "https://raw.githubusercontent.com/auto-network/autonomy/master/deploy"
RELEASES = "https://github.com/auto-network/autonomy/tree/master/deploy/releases"
#: So that a copy never slows a session: what is left over of the processor and
#: the disk (tools/node_backup.py steps back there), and never more than this.
LIMITS = ("--memory", "1g", "--memory-swap", "1g", "--pids-limit", "128", "--cpu-shares", "64")
FOLDER = "Autonomy backups"          # tools/node_backup.py names it
#: After a run that failed the next one waits this long, not a whole day.
RETRY_S = 3600.0
#: Longer than any honest copy; then it is stopped and counts as failed.
LONGEST_S = 12 * 3600.0
SAID = {"no-place": "the chosen place isn\u2019t connected", "full": "the chosen place is full",
        "own-disk-full": "this computer\u2019s own disk is full", "not-writable": "the chosen place can\u2019t be written to",
        "stopped": "it was stopped before it was done", "inside": "the chosen place is part of Autonomy\u2019s own data",
        "error": "it ended with an error"}

#: The step the running copy is at, for the page; a fact of this process.
_step: str | None = None


def _docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def _place() -> dict | None:
    from tools.graph import settings_ops
    row = settings_ops.read_set_key(PLACE_SET_ID, "default", org="machine", peers=[])
    return {"every_s": 86400, "keep": 7, "on": True, **row["payload"]} if row else None


def _runs() -> list[tuple[str, dict]]:
    """This kind's runs, newest first."""
    from tools.graph import settings_ops
    rows = settings_ops.read_set(RUN_SET_ID, org="machine", peers=[]).members
    return sorted(((m.key, m.payload) for m in rows if m.payload.get("origin") == "node"), reverse=True)


def _at(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return 0.0


def is_due(place: dict | None, runs: list[tuple[str, dict]], now: float) -> bool:
    """By the age of the last good copy, so a computer that was off catches up."""
    if not place or not place["on"]:
        return False
    # A time in the future is from a clock that was wrong: it counts for nothing.
    good = max((t for _k, p in runs if p["verdict"] == "complete" and (t := _at(p["finished_at"])) <= now), default=0.0)
    tried = max((t for _k, p in runs if (t := _at(p["started_at"])) <= now), default=0.0)
    return now - good >= place["every_s"] and now - tried >= RETRY_S


def node_argv(verb: list[str], source: str, *, topology=None, image: str | None = None,
              detached: bool = False, started: str = "", look_only: bool = False, under: str = "") -> list[str]:
    """``docker run`` for one call of tools.node_backup."""
    from agents import mount_plan
    topology = topology or mount_plan.discover_topology()
    volumes = {v.mount_point: v.name for v in topology.volumes}
    data, code, orgs = (volumes.get(place) for place in ("/app/data", "/app", "/app/orgs"))
    if not data:
        raise RuntimeError("this dashboard's data volume can't be told")
    argv = ["docker", "run", *(["-d", "--name", NAME, "--label", f"{STARTED}={started}"] if detached else ["--rm"]),
            "--network", "none", *LIMITS, "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE", "--cap-add", "CHOWN",
            "--cap-add", "FOWNER",
            # git runs as the owner of the sessions' clones (tools/code_bundles.py)
            "--cap-add", "SETUID", "--cap-add", "SETGID", "--security-opt", "no-new-privileges", "--user", "0:0",
            "--mount", f"type=volume,source={data},target=/from",
            # --mount, not -v: that would make a folder that isn't there, on the own disk
            "--mount", f"type=bind,source={source},target=/to" + (",readonly" if look_only else "")]
    if under:
        argv += ["--mount", f"type=bind,source={under},target=/under,readonly"]
    if orgs:
        argv += ["--mount", f"type=volume,source={orgs},target=/from-orgs,readonly"]
    if code:
        argv += ["--mount", f"type=volume,source={code},target=/app,readonly"]
    return [*argv, "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HOME=/tmp", "-w", "/app", "--entrypoint", "python3",
            image or _own_image(), "-m", "tools.node_backup", *verb]


def _own_image() -> str:
    from agents import mount_plan
    done = _docker("inspect", "--format", "{{.Image}}", mount_plan._own_container_id() or "")
    if done.returncode or not done.stdout.strip():
        raise RuntimeError("this dashboard's own image can't be told")
    return done.stdout.strip()


def call(verb: list[str], source: str, *, look_only: bool = False, timeout: float = 60, under: str = "") -> dict:
    """Ask the small container something short (try, choose, disks); its last line."""
    done = subprocess.run(node_argv(verb, source, look_only=look_only, under=under), capture_output=True, text=True, timeout=timeout)
    return _last(done.stdout) or {"ok": False, "why": _docker_why(done.stderr)}


def _docker_why(stderr: str) -> str:
    return "no-place" if "bind source path does not exist" in stderr else "error"


def _last(said: str) -> dict | None:
    for line in reversed(said.splitlines()):
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if isinstance(found, dict) and "ok" in found:
            return found
    return None


def start(place: dict, now: float | None = None) -> bool:
    """Start a copy; False when one is there already. What stands in its way
    from an earlier run is collected first. While the set-up has no password
    yet there's nothing to copy: that is no failure, and the first minute after
    it is finished starts one."""
    global _step
    from tools.dashboard import unfinished_setup
    if unfinished_setup.unfinished():
        return False
    if collect(wait=False) == "running":
        return False
    started = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc)
    done = subprocess.run(node_argv(
        ["run", "--node", place["node"], "--place", place["place"], "--keep", str(place["keep"]),
         *([] if place.get("same_disk", True) else ["--other-disk"])], place["source"],
        detached=True, started=started.isoformat(), under=place.get("under", "")), capture_output=True, text=True, timeout=120)
    if done.returncode:
        if "is already in use" in done.stderr:
            return False
        _docker("rm", "-fv", NAME)
        logger.warning("backup: the container didn't start: %s", done.stderr.strip()[-300:])
        record(started, {"ok": False, "why": _docker_why(done.stderr)}, place)
        return False
    _step = "copy"
    return True


def collect(*, wait: bool = True) -> str:
    """What became of the container: ``none``, ``running`` or, once its end is
    written down and it is removed, ``done``."""
    global _step
    found = _docker("inspect", "--format", '{{.State.Running}} {{index .Config.Labels "' + STARTED + '"}}', NAME)
    if found.returncode:
        _step = None
        return "none"
    running, _, started = found.stdout.strip().partition(" ")
    begun = datetime.fromisoformat(started) if started else datetime.now(timezone.utc)
    while running == "true":
        steps = re.findall(r'"step": "(\w+)"', _docker("logs", NAME).stdout)
        _step = steps[-1] if steps else "copy"
        if time.time() - begun.timestamp() > LONGEST_S:
            _docker("kill", NAME)
        elif not wait:
            return "running"
        time.sleep(2)
        running = _docker("inspect", "--format", "{{.State.Running}}", NAME).stdout.strip()
    ended = _last(_docker("logs", NAME).stdout) or {"ok": False, "why": "stopped"}
    record(begun, ended, _place() or {})
    _docker("rm", "-v", NAME)  # with the nameless volume its image asks for; never a named one
    _step = None
    return "done"


def record(started: datetime, ended: dict, place: dict) -> str:
    """The run's row. Written again it is the same row."""
    from tools.graph import settings_ops
    now = datetime.now(timezone.utc)
    why = ended.get("why") if ended.get("why") in SAID else "error"
    skipped = (ended.get("skipped") or {}).get("count", 0)
    row = {"verdict": "complete" if ended["ok"] else "failed", "started_at": started.isoformat(),
           "finished_at": now.isoformat(), "duration_seconds": round((now - started).total_seconds(), 1),
           "origin": "node", "backup_root": place.get("label", ""), "total_bytes": int(ended.get("bytes") or 0),
           "offsite": "skipped", "exit_code": 0 if ended["ok"] else 1,
           "failures": [] if ended["ok"] else [SAID[why]], "unread": skipped if ended["ok"] else 0,
           "kept": int(ended.get("kept") or 0),
           "stores": [{"name": name, "action": "copy", "status": "error", "reason": "couldn't be read"}
                      for name in (ended.get("skipped") or {}).get("first", [])[:20]] if ended["ok"] and skipped else []}
    key = f"daily:{started:%Y%m%d-%H%M%S}"
    settings_ops.upsert_by_key(RUN_SET_ID, SCHEMA_REVISION, key, row, org="machine")
    runs = _runs()
    good = next((k for k, p in runs if p["verdict"] == "complete"), None)       # "Your last good backup is from ..."
    for old in [k for k, _p in runs[60:] if k != good]:
        found = settings_ops.read_set_key(RUN_SET_ID, old, org="machine", peers=[])
        if found:
            settings_ops.remove_setting(found["id"], org="machine")
    return key


def tick(now: float | None = None) -> None:
    """Once a minute: read what ended, start what is due."""
    now = time.time() if now is None else now
    place = _place()
    if place is None and _step is None and not _runs():
        return                                          # never set up: Docker isn't even asked
    if collect(wait=False) != "running" and is_due(place, _runs(), now):
        start(place, now)


def tick_state() -> None:
    from tools.dashboard.plugins.backup import state
    state.report()


# ---------------------------------------------------------------------------
# Choosing a place

def _home() -> str:
    import os
    return os.environ.get("AUTONOMY_HOST_HOME", "").rstrip("/")


def _shown(path: str) -> str:
    """A path as the person knows it: Docker Desktop puts its own before a Mac's."""
    return path.removeprefix("/host_mnt")


def _shown_on(drive: str, path: str) -> str:
    """The same for a folder on a drive of Windows, as its Explorer has it."""
    inside = re.fullmatch(r"/mnt/[a-z]((?:/.*)?)", path) if re.fullmatch("[A-Z]:", drive) else None
    return drive + (inside[1] or "/").replace("/", "\\") if inside else _shown(path)


def _disks() -> list[dict]:
    """The computer's other disks, and Windows' own drives under WSL."""
    try:
        return call(["disks"], "/", look_only=True).get("disks") or []
    except (subprocess.TimeoutExpired, RuntimeError):
        logger.warning("backup: this computer's other disks can't be told", exc_info=True)
        return []


def _under(disks: list[dict], path: str) -> str:
    """The drive under Linux's own disk, for a folder on that one."""
    return "" if path.startswith("/mnt/") else next((d["path"] for d in disks if d.get("drive") == "C:"), "")


#: What every place keeps, where there is room.
KEEP = 7


def room_for(place: dict, taken: int) -> int:
    """How many copies a place can keep, 7 at most: one more has to fit there,
    because the oldest goes only when the newest is whole. 0: not enough room."""
    from tools.node_backup import reserve
    room = place["free"] + place.get("mine", 0) - reserve(place["total"], place["same_disk"])
    return max(0, min(KEEP, room // max(1, taken) - 1))


def _taken() -> int:
    """What the next copy takes at most, by the last one once there is one: it
    is about half of the data where that is text. 0: not known."""
    from tools.node_backup import next_takes
    last = next((int(p.get("total_bytes") or 0) for _k, p in _runs() if p["verdict"] == "complete"), 0)
    try:
        taken = int(call(["size"], "/", look_only=True, timeout=180).get("taken") or 0)
    except (subprocess.TimeoutExpired, RuntimeError):
        taken = 0
    return next_takes(taken, last) if taken else last + last // 4


def _node() -> str:
    return (_place() or {}).get("node") or _node_name()


def places() -> list[dict]:
    """What can be written to right now, other disks first. Each was tried by
    writing; what fails isn't offered. ``keeps``: how many copies there is room for."""
    found, taken, node = [], _taken(), _node()
    disks = _disks()
    for disk in disks:
        found.append({"id": disk["path"], "kind": "disk", "name": disk.get("drive") or disk["path"].rsplit("/", 1)[-1],
                      "same_disk": disk["same_disk"], "path": disk["path"]})
    home = _home()
    if home:
        found.append({"id": "home", "kind": "home", "name": "Your home folder", "same_disk": True, "path": home})
    out = []
    for one in found:
        under = _under(disks, one["path"])
        try:
            tried = call(["try", "--node", node], one["path"], under=under)
            if under and not tried.get("ok"):
                under, tried = "", call(["try", "--node", node], one["path"])
        except subprocess.TimeoutExpired:               # a network disk that hangs
            continue
        if tried.get("ok"):
            # Linux under Windows says a terabyte of its own file: not known, then.
            known = under or not tried.get("wsl") or one["path"].startswith("/mnt/")
            keeps = room_for({**tried, "same_disk": one["same_disk"]}, taken) if taken and known else None if not known else KEEP
            out.append({**one, "free": tried["free"] if known else None, "keeps": keeps, "path": _shown_on(one["name"], f"{one['path']}/{FOLDER}")})
    return sorted(out, key=lambda p: (p["same_disk"], p["kind"] == "home", p["name"]))


class CantUse(Exception):
    """The chosen folder can't be used; *why* as in :data:`SAID`."""


def choose(which: str, folder: str = "") -> dict:
    """Take a place by its id, or *folder* that the person named."""
    from tools.graph import settings_ops
    if which == "own":
        parent, own_folder = folder.rstrip("/"), False
        kind, label = "folder", folder.rstrip("/").rsplit("/", 1)[-1]
        if not parent.startswith("/") or "," in parent or ".." in parent.split("/"):
            raise CantUse("not-writable")
    else:
        one = next((p for p in places() if p["id"] == which), None)
        if one is None:
            raise CantUse("no-place")
        parent, own_folder = (_home() if which == "home" else which), True
        kind, label = one["kind"], one["name"]
    node, under = _node(), _under(_disks(), parent)
    said = call(["choose", "--node", node, *(["--own-folder"] if own_folder else [])], parent, under=under)
    if under and not said.get("ok"):                    # that drive can't be asked; the folder itself may do
        under, said = "", call(["choose", "--node", node, *(["--own-folder"] if own_folder else [])], parent)
    if not said.get("ok"):
        raise CantUse(said.get("why") or "error")
    same = said.get("same_disk", True)
    taken = _taken()
    keeps = room_for({**said, "same_disk": same}, taken) if taken else KEEP
    if not keeps:
        raise CantUse("full")
    before = _place() or {}
    row = {"place": said["place"], "source": f"{parent}/{FOLDER}" if own_folder else parent, "label": label,
           "kind": kind, "node": node, "every_s": before.get("every_s", 86400),
           "keep": keeps, "on": True, "same_disk": same, **({"under": under} if under else {})}
    settings_ops.upsert_by_key(PLACE_SET_ID, SCHEMA_REVISION, "default", row, org="machine")
    return row


def _node_name() -> str:
    """What this computer is called, and a piece of its id, which stays."""
    from tools.dashboard.tokens_rollup import machine_identity
    from tools.dashboard.vault_open_central import this_machine_label
    try:
        called = re.sub(r"[^a-z0-9]+", "-", str(this_machine_label()).lower()).strip("-")[:40].strip("-")
    except Exception:  # noqa: BLE001 -- a name for a file, no more
        called = ""
    return f"{called or 'computer'}-{(machine_identity() or '')[:6] or secrets.token_hex(3)}"


def _tracker_on() -> bool:
    """Whether tasks are kept here, in a database that no copy asks yet."""
    from tools.data_paths import resolve_store
    try:
        folder = resolve_store("beads")
        return (folder / "metadata.json").is_file() or any(folder.glob("orgs/*/metadata.json"))
    except OSError:
        return False


def restore_lines() -> tuple[str, str]:
    """The way back, as DEPLOY.md says it, for the way this computer was
    installed; and where the releases are when its own can't be told."""
    from tools.dashboard import software_release
    from tools.data_paths import resolve_data_root
    if not software_release.from_a_release(Path(__file__).resolve().parents[4]):
        return (f"curl -fsSLO {_CODE}/quickstart.sh\n"
                "bash quickstart.sh --source https://github.com/auto-network/autonomy.git --restore <backup file>"), ""
    tag = software_release.installed_tag(resolve_data_root() or Path("/app/data"))
    lock = f"{_CODE}/releases/{tag}.env" if tag else "<address of the newest release's .env file>"
    return (f"curl -fsSLO {_CODE}/install-published.sh\nbash install-published.sh --lock {lock} --restore <backup file>",
            "" if tag else RELEASES)


def view() -> dict:
    """What the page shows of this kind of backup."""
    place, runs = _place(), _runs()
    newest = runs[0][1] if runs else None
    restore, releases = restore_lines()
    # What there is to go back to, and that the last try failed; not each of its tries.
    good = [p for _k, p in runs if p["verdict"] == "complete"]
    shown = ([newest] if newest and newest["verdict"] == "failed" else []) + good[:(good[0].get("kept") if good else 0) or KEEP]
    return {
        "destination": {"id": place["source"], "name": place["label"], "path": _shown_on(place["label"], place["source"]),
                        "same_disk": place.get("same_disk", True), "keeps": place["keep"]} if place else None,
        "running": _step is not None, "step": _step,
        "problem": newest["failures"][0] if newest and newest["verdict"] == "failed" else "",
        "backups": [{"at": p["finished_at"], "ok": p["verdict"] == "complete", "bytes": p["total_bytes"],
                     "unread": int(p.get("unread") or 0), "names": [s["name"] for s in p.get("stores") or []]} for p in shown],
        "tracker": _tracker_on(),
        "restore": restore, "releases": releases,
    }
