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

1. ``rebuild_base_images``: the dashboard's own
   ``image_builder.build_base`` over the host's checkout, its commands run on
   the host through its systemd (the container has no Docker), its record the
   machine store's ``autonomy.session.base-image-build`` row; then the
   session builder made current with fc-golden-builder;
2. ``rebuild_goldens``: for each workspace recipe of each organization this
   host serves, a golden whose recorded inputs differ is built anew in a VM
   from that builder (golden_build.build: the recipe never runs on the host's
   Docker) as a NEW version beside the old one. New starts and resumes clone
   the newest (:func:`current_golden`); running VMs keep the snapshot their
   root clone came from. A failed build leaves the old golden in use, records
   the build's last lines, and is not retried until the inputs change. Each
   organization gets at most one build per pass, so one organization's
   changing recipes cannot keep another's stale; its other stale workspaces
   are carried (``carried``) to the next pass. One organization's failure is
   recorded under ``orgs`` and does not stop the others;
3. ``collect``: every older version whose @base no root clone depends on is
   destroyed (folder_volumes.collect_plan, the folder versions' planner).

A refresh starts when a workspace recipe row reaches this host
(:class:`OnArrival`, the fleet sync's materialization hook in
fleet_runtime.py, as the folder service wakes: on arrival, not a timer),
for the organizations whose store holds the arriving row, and again for
those with carried work.

The phases and results are ``golden.json`` in the state directory, which
names every organization's workspaces and so is not served to any caller
(a per-organization view is auto-a2msx). The entry point after a software
update (auto-a2msx) is ``python3 -m tools.fleet.hostsvc golden-refresh``.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from tools.fleet.hostsvc import folder_volumes, golden_build
from tools.fleet.hostsvc.vmlife import GOLDEN_ROOT, GUEST_DIR, HOST

logger = logging.getLogger(__name__)

STATE_DIR = "/var/lib/autonomy-hostsvc"
STATE = "golden.json"
LOCK = "golden.lock"
#: The host's checkout of the deployed commit (software.py), mounted
#: read-only at the same path in the container.
CHECKOUT = "/opt/firecracker/checkout"
BUILDER = "/opt/firecracker/bin/fc-golden-builder"
TAIL = 3000
PROVISION_SET_ID = "autonomy.workspace.provision"
INPUTS_PROPERTY = "autonomy:inputs"
PHASES = ("rebuild_base_images", "rebuild_goldens", "collect")


#: The guest files a session golden carries (guest/Dockerfile's session
#: target): the agent, idkit and session init are on the guest drive instead
#: (vmlife), so they are not a golden's input.
SESSION_LAYER_FILES = ("Dockerfile", "fc-init-stub")


def inputs_of(recipe: str, layer: str) -> str:
    """A workspace golden's inputs: its recipe and *layer*, the base images it
    builds on and the session layer added to it (:func:`session_layer`)."""
    return hashlib.sha256(recipe.encode() + b"\0" + layer.encode()).hexdigest()


def session_layer(bases: str, guest_dir: "str | None" = None) -> str:
    """The base images' hash (fc-golden-builder's "bases:") and the session
    target's own files: what a golden is made of besides its recipe."""
    guest_dir = guest_dir or GUEST_DIR
    h = hashlib.sha256(bases.encode())
    for name in SESSION_LAYER_FILES:
        with open(f"{guest_dir}/{name}", "rb") as f:
            h.update(b"\0" + name.encode() + b"\0" + f.read())
    return h.hexdigest()


def bases_of(output: str) -> "str | None":
    """The base images' hash fc-golden-builder prints, built or found."""
    found = re.findall(r"^bases: ([0-9a-f]{64})$", output, re.M)
    return found[-1] if found else None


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


def builder_name(output: str) -> "str | None":
    """The builder golden fc-golden-builder made or found."""
    found = re.findall(r"(?:exists|golden): data/fc/golden/([^@\s]+)@base", output)
    return found[-1] if found else None


def on_host(argv, *, cwd=None, capture_output=True, text=True, timeout=None):
    """*argv* as root on the host, through its systemd and outside this
    container's cgroup (as software.py runs the update); image_builder's
    runner."""
    unit = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
            "--unit", f"golden-base-{uuid.uuid4().hex[:12]}"]
    if cwd:
        unit += ["--working-directory", cwd]
    return subprocess.run(HOST + unit + list(argv), capture_output=capture_output, text=text,
                          timeout=timeout)


def current_golden(run, genesis: str, workspace: str) -> "str | None":
    """The newest golden version of *workspace* in organization *genesis*,
    the one new starts and resumes clone, or None when it has none."""
    versions = _versions(run, genesis, workspace)
    return versions[-1] if versions else None


class GoldenRefresh:
    def __init__(self, life, *, state_dir: str = STATE_DIR, recipes=None, run_base=None,
                 build=golden_build.build, clock=time.time, say=logger.info,
                 host=on_host, checkout: str = CHECKOUT, after=None):
        self.life = life
        self.run = life.run
        self.state_dir = state_dir
        self.recipes = recipes or _org_recipes
        self.run_base = run_base or self._run_base
        self.build = build
        self.clock = clock
        self.say = say
        self.host = host
        self.checkout = checkout
        #: Run after every pass, whatever its outcome (the safe collectors,
        #: collect.py: a failed refresh still collects, auto-tvqio).
        self.after = after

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
        """One pass over every organization in *orgs* (genesis ids); the
        state. *after* runs once the pass ends, however it ends."""
        try:
            return self._refresh(orgs)
        finally:
            if self.after is not None:
                try:
                    self.after()
                except Exception:
                    logger.warning("golden refresh: the after-pass step raised", exc_info=True)

    def _refresh(self, orgs) -> dict:
        os.makedirs(self.state_dir, exist_ok=True)
        with open(os.path.join(self.state_dir, LOCK), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = {**self.status(), "phase": PHASES[0], "started_at": self.clock()}
            state.setdefault("workspaces", {})
            self._save(state)
            # Builds whose driver died with an update or a restart (auto-pu3b6):
            # their VMs and disks go, and this pass builds them again.
            try:
                golden_build.reap_orphans(self.life, say=self.say)
            except Exception:
                logger.warning("golden refresh: reaping orphaned builds raised", exc_info=True)
            try:
                base = self.run_base()
            except Exception as exc:
                logger.warning("golden refresh: the base phase raised", exc_info=True)
                base = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            state["base"] = base
            if not base.get("ok"):
                state["phase"] = "failed"
                self._save(state)
                return state
            builder, layer = base["builder"], base["layer"]
            # The current builder, kept through a later failed pass: the one
            # collect.py's expired_builders keeps.
            state["builder"] = builder
            state["phase"] = PHASES[1]
            state["carried"] = []
            orgs_state = state.setdefault("orgs", {})
            self._save(state)
            seen: dict[str, list[str]] = {}
            for genesis in orgs:
                # One organization's failure is its own: recorded, and the
                # others go on.
                try:
                    seen[genesis], carried = self._org(genesis, builder, layer, state)
                    orgs_state[genesis] = {"at": self.clock(), "carried": carried}
                    if carried:
                        state["carried"].append(genesis)
                except Exception as exc:
                    logger.warning("golden refresh of %s failed", genesis, exc_info=True)
                    orgs_state[genesis] = {"at": self.clock(),
                                           "error": f"{type(exc).__name__}: {exc}"}
                self._save(state)
            state["phase"] = PHASES[2]
            self._save(state)
            for genesis, workspaces in seen.items():
                try:
                    for workspace in workspaces:
                        for name in self.collect(genesis, workspace):
                            self.say(f"golden refresh: destroyed {name}, superseded and unused")
                except Exception as exc:
                    logger.warning("golden collect of %s failed", genesis, exc_info=True)
                    orgs_state[genesis]["error"] = f"collect: {type(exc).__name__}: {exc}"
            # The guest and platform drives no VM uses (vmlife: one per guest
            # tree and per commit the host has run).
            try:
                for name in self.life.collect_drives():
                    self.say(f"golden refresh: destroyed {name}, a drive no VM uses")
            except Exception:
                logger.warning("drive collect failed", exc_info=True)
            state["phase"] = "done"
            state["finished_at"] = self.clock()
            self._save(state)
            return state

    def _org(self, genesis: str, builder: str, layer: str,
             state: dict) -> tuple[list[str], list[str]]:
        """One organization's workspaces, at most one built: (every
        workspace, the stale ones carried to the next pass)."""
        workspaces, carried, built = [], [], False
        for workspace, recipe in self.recipes(genesis):
            workspaces.append(workspace)
            key = f"{genesis}/{workspace}"
            last = state["workspaces"].get(key) or {}
            inputs = inputs_of(recipe, layer)
            row = self._unchanged(genesis, workspace, inputs, last)
            if row is None:
                if built:
                    carried.append(workspace)
                    continue
                row, built = self._build(genesis, workspace, recipe, builder, inputs), True
            state["workspaces"][key] = row
            self._save(state)
        return workspaces, carried

    def _unchanged(self, genesis: str, workspace: str, inputs: str, last: dict) -> "dict | None":
        """The workspace's row when it needs no build, else None."""
        current = current_golden(self.run, genesis, workspace)
        if current is not None and self._inputs(current) == inputs:
            return {"golden": current, "inputs": inputs}
        if last.get("error") and last.get("inputs") == inputs:
            return last                                  # not retried until the inputs change
        return None

    def _build(self, genesis: str, workspace: str, recipe: str, builder: str, inputs: str) -> dict:
        current = current_golden(self.run, genesis, workspace)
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
        versions = _versions(self.run, genesis, workspace)
        if not versions:
            return []
        cloned = {name for name in versions[:-1]
                  if self.run(["zfs", "get", "-H", "-o", "value", "clones",
                               f"{GOLDEN_ROOT}/{name}@base"]).stdout.strip() not in ("", "-")}
        destroyed = []
        for _kind, name in folder_volumes.collect_plan(versions, versions[-1], set(), set(), cloned):
            self.run(["zfs", "destroy", "-r", f"{GOLDEN_ROOT}/{name}"])
            destroyed.append(name)
        return destroyed

    def _run_base(self) -> dict:
        """The base images through image_builder.build_base (its staleness,
        its not-retried rule, its record), then the session builder."""
        from agents import image_builder

        result = image_builder.build_base(Path(self.checkout), runner=self.host)
        if result.action == "failed":
            return {"ok": False, "error": "the base images did not build",
                    "log_tail": result.detail[-TAIL:]}
        p = self.host([BUILDER])
        name = builder_name(p.stdout or "") if p.returncode == 0 else None
        bases = bases_of(p.stdout or "") if p.returncode == 0 else None
        if name is None or bases is None:
            return {"ok": False, "error": "the session builder did not build",
                    "log_tail": ((p.stderr or "") + (p.stdout or "")).strip()[-TAIL:]}
        return {"ok": True, "builder": name, "layer": session_layer(bases)}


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
                state = self.refresh.refresh(orgs)
            except Exception:
                logger.warning("golden refresh failed", exc_info=True)
                continue
            with self._lock:
                self._pending |= set(state.get("carried") or ())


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
