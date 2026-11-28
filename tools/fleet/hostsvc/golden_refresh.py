"""Hosts rebuild a workspace's golden beside the old one when its inputs
change (auto-ioidh; design graph://11b8d0f1-4b0 §6.7, R-IMAGE, R-BOUNDARY).

A workspace's golden is a versioned dataset of its organization:
``data/fc/golden/<genesis>/<workspace>-<inputs12>@base``, its inputs
(``autonomy:inputs``) the sha256 of the workspace's recipe (the ``dockerfile``
of ``autonomy.workspace.provision``, which the host role reads: the set is
``@host_readable``) and the session builder it was built in. The builder's
name covers the base session images at the deployed commit and the guest
agent, its libraries and init (fc-golden-builder), so a change to any input
gives a new inputs hash.

:meth:`GoldenRefresh.refresh`, one at a time on this host (an flock), mirrors
the dashboard's image_builder.refresh:

1. ``rebuild_base_images``: on the host, through its own Docker
   (golden_base.py): the base images rebuilt when stale, then the builder;
2. ``rebuild_goldens``: for each workspace recipe of each organization this
   host serves, a golden whose recorded inputs differ is built anew in a VM
   from that builder (golden_build.build: the recipe never runs on the host's
   Docker) as a NEW version beside the old one. New starts and resumes clone
   the newest (:func:`current_golden`); running VMs keep the snapshot their
   root clone came from. A failed build leaves the old golden in use, records
   the build's last lines, and is not retried until the inputs change;
3. ``collect``: every older version whose @base no root clone depends on is
   destroyed.

A refresh starts when a workspace recipe row reaches this host
(:class:`OnArrival`, the fleet sync's materialization hook in
fleet_runtime.py, as the folder service wakes: on arrival, not a timer),
for the organizations whose store holds the arriving row.

The phases and results are ``golden.json`` in the state directory, which
``GET /api/machine/status`` returns under ``software`` (HostSoftware.status).
The entry point after a software update (auto-a2msx) is
``python3 -m tools.fleet.hostsvc golden-refresh``.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid

from tools.fleet.hostsvc import golden_build
from tools.fleet.hostsvc.vmlife import GOLDEN_ROOT, HOST

logger = logging.getLogger(__name__)

STATE_DIR = "/var/lib/autonomy-hostsvc"
STATE = "golden.json"
LOCK = "golden.lock"
BASE_SCRIPT = "golden-base.py"
PROVISION_SET_ID = "autonomy.workspace.provision"
INPUTS_PROPERTY = "autonomy:inputs"
PHASES = ("rebuild_base_images", "rebuild_goldens", "collect")


def inputs_of(recipe: str, builder: str) -> str:
    return hashlib.sha256(recipe.encode() + b"\0" + builder.encode()).hexdigest()


def version_name(genesis: str, workspace: str, inputs: str) -> str:
    """The golden's name under GOLDEN_ROOT: its organization's, by genesis."""
    return f"{genesis}/{workspace}-{inputs[:12]}"


def _versions(run, genesis: str, workspace: str) -> list[str]:
    """The workspace's golden versions (names under GOLDEN_ROOT) with an
    @base snapshot, oldest first."""
    p = run(["zfs", "list", "-H", "-o", "name", "-t", "snapshot", "-s", "creation", "-r",
             f"{GOLDEN_ROOT}/{genesis}"], check=False)
    if p.returncode != 0:
        return []
    shape = re.compile(rf"{re.escape(GOLDEN_ROOT)}/{re.escape(genesis)}/"
                       rf"({re.escape(workspace)}-[0-9a-f]{{12}})@base")
    return [f"{genesis}/{m.group(1)}" for m in map(shape.fullmatch, p.stdout.split()) if m]


def current_golden(run, genesis: str, workspace: str) -> "str | None":
    """The newest golden version of *workspace* in organization *genesis*,
    the one new starts and resumes clone, or None when it has none."""
    versions = _versions(run, genesis, workspace)
    return versions[-1] if versions else None


class GoldenRefresh:
    def __init__(self, life, *, state_dir: str = STATE_DIR, recipes=None, run_base=None,
                 build=golden_build.build, clock=time.time, say=logger.info):
        self.life = life
        self.run = life.run
        self.state_dir = state_dir
        self.recipes = recipes or _org_recipes
        self.run_base = run_base or self._run_base
        self.build = build
        self.clock = clock
        self.say = say

    def status(self) -> dict:
        try:
            with open(os.path.join(self.state_dir, STATE)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save(self, state: dict) -> None:
        path = os.path.join(self.state_dir, STATE)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, path)

    def refresh(self, orgs) -> dict:
        """One pass over every organization in *orgs* (genesis ids); the state."""
        os.makedirs(self.state_dir, exist_ok=True)
        with open(os.path.join(self.state_dir, LOCK), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = {**self.status(), "phase": PHASES[0], "started_at": self.clock()}
            state.setdefault("workspaces", {})
            self._save(state)
            base = self.run_base()
            state["base"] = base
            if not base.get("ok"):
                state["phase"] = "failed"
                self._save(state)
                return state
            builder = base["builder"]
            state["phase"] = PHASES[1]
            self._save(state)
            seen = []
            for genesis in orgs:
                for workspace, recipe in self.recipes(genesis):
                    seen.append((genesis, workspace))
                    key = f"{genesis}/{workspace}"
                    state["workspaces"][key] = self._one(
                        genesis, workspace, recipe, builder, state["workspaces"].get(key) or {})
                    self._save(state)
            state["phase"] = PHASES[2]
            self._save(state)
            for genesis, workspace in seen:
                for name in self.collect(genesis, workspace):
                    self.say(f"golden refresh: destroyed {name}, superseded and unused")
            state["phase"] = "done"
            state["finished_at"] = self.clock()
            self._save(state)
            return state

    def _one(self, genesis: str, workspace: str, recipe: str, builder: str, last: dict) -> dict:
        inputs = inputs_of(recipe, builder)
        current = current_golden(self.run, genesis, workspace)
        if current is not None and self._inputs(current) == inputs:
            return {"golden": current, "inputs": inputs}
        if last.get("error") and last.get("inputs") == inputs:
            return last                                  # not retried until the inputs change
        name = version_name(genesis, workspace, inputs)
        self.run(["zfs", "create", "-p", "-o", "mountpoint=none", "-o", "canmount=off",
                  f"{GOLDEN_ROOT}/{genesis}"], check=False)
        try:
            self.build(self.life, recipe.encode(), f"golden/{workspace}", name=name,
                       builder=builder, say=self.say)
        except (golden_build.BuildFailed, golden_build.HostError) as exc:
            # The old golden stays the newest, so new starts keep using it.
            return {"golden": current, "inputs": inputs, "error": str(getattr(exc, "detail", exc)),
                    "log_tail": getattr(exc, "log_tail", "")}
        self.run(["zfs", "set", f"{INPUTS_PROPERTY}={inputs}", f"{GOLDEN_ROOT}/{name}"])
        return {"golden": name, "inputs": inputs, "replaced": current}

    def _inputs(self, name: str) -> str:
        return self.run(["zfs", "get", "-H", "-o", "value", INPUTS_PROPERTY,
                         f"{GOLDEN_ROOT}/{name}"]).stdout.strip()

    def collect(self, genesis: str, workspace: str) -> list[str]:
        """Destroy every version but the newest whose @base no clone
        depends on; the names destroyed."""
        destroyed = []
        for name in _versions(self.run, genesis, workspace)[:-1]:
            clones = self.run(["zfs", "get", "-H", "-o", "value", "clones",
                               f"{GOLDEN_ROOT}/{name}@base"]).stdout.strip()
            if clones in ("", "-"):
                self.run(["zfs", "destroy", "-r", f"{GOLDEN_ROOT}/{name}"])
                destroyed.append(name)
        return destroyed

    def _run_base(self) -> dict:
        """golden_base.py on the host, as root, through its systemd (the
        container has no Docker): its last line of output."""
        script = os.path.join(self.state_dir, BASE_SCRIPT)
        shutil.copyfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden_base.py"),
                        script)
        p = self.run(HOST + ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
                             "--unit", f"golden-base-{uuid.uuid4().hex[:12]}",
                             "python3", script], check=False)
        lines = (p.stdout or "").strip().splitlines()
        try:
            return json.loads(lines[-1])
        except (IndexError, ValueError):
            return {"ok": False, "error": f"golden-base.py ended {p.returncode}",
                    "log_tail": ((p.stderr or "") + (p.stdout or ""))[-3000:]}


class OnArrival:
    """The materialization hook's golden step: a refresh for each served
    organization whose store holds an arriving autonomy.workspace.provision
    row (every served organization on a ``gap``, which may hide one), run
    off the sync worker's thread, one at a time; organizations arriving
    while one runs are refreshed together after it."""

    def __init__(self, refresh: GoldenRefresh, served, *, holds=None, spawn=None):
        self.refresh = refresh
        self.served = served                      # () -> genesis ids served now
        self.holds = holds or _holds_recipe
        self.spawn = spawn or (lambda fn: threading.Thread(
            target=fn, name="golden-refresh", daemon=True).start())
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._running = False

    def __call__(self, addresses=(), gap: bool = False) -> None:
        keys = {a.key for a in addresses or () if getattr(a, "set_id", None) == PROVISION_SET_ID}
        if not keys and not gap:
            return
        orgs = {g for g in self.served()
                if gap or any(self.holds(g, key) for key in keys)}
        if not orgs:
            return
        with self._lock:
            self._pending |= orgs
            if self._running:
                return
            self._running = True
        self.spawn(self._drain)

    def _drain(self) -> None:
        while True:
            with self._lock:
                orgs = sorted(self._pending)
                self._pending.clear()
                if not orgs:
                    self._running = False
                    return
            try:
                self.refresh.refresh(orgs)
            except Exception:
                logger.warning("golden refresh failed", exc_info=True)


def _holds_recipe(genesis: str, key: str) -> bool:
    from tools.graph import ops

    return ops.read_set_key(PROVISION_SET_ID, key, org=genesis, peers=[]) is not None


def _org_recipes(genesis: str) -> list[tuple[str, str]]:
    """``[(workspace, dockerfile)]`` of organization *genesis*'s
    autonomy.workspace.provision rows the host holds (host_readable)."""
    from tools.graph import ops

    out = []
    for member in ops.read_set(PROVISION_SET_ID, org=genesis, peers=[]):
        dockerfile = (member.payload or {}).get("dockerfile")
        if isinstance(dockerfile, str) and dockerfile.strip():
            out.append((member.key, dockerfile))
    return sorted(out)


def served_orgs(orgs_dir: str) -> list[str]:
    """The organizations whose fleet store this host holds, by genesis."""
    try:
        names = os.listdir(orgs_dir)
    except FileNotFoundError:
        return []
    return sorted(n[:-3] for n in names if n.endswith(".db") and re.fullmatch(r"[0-9a-f]{64}\.db", n))
