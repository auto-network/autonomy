"""The host's software update (bead auto-6ldbb; plan of record
graph://2018893a-478 §3.2, §3.4).

``POST /api/software/update`` (session_api) starts an update and returns. The
update runs on the host itself, as root, in a transient host systemd unit
(auto-83x8j): the container mounts /opt/firecracker read-only, has no Docker
socket, and its own replacement would kill a process it parented. The
container copies this file into the state directory, which is the same path on
the host, and starts

    nsenter --target 1 --mount -- systemd-run --quiet --unit <unit> --collect \
        python3 /var/lib/autonomy-hostsvc/software-update.py <unit>

so everything below ``# ---- on the host`` is standard library only and runs
on the host's python3 (Ubuntu 22.04: 3.10).

At most one update runs, and at most one more is queued (bead review,
2026-11-28). The running unit holds ``software.lock`` for its whole life; the
kernel releases it when the unit's process ends, however it ends. A start
while it is held starts no unit: it leaves the ``software.pending`` marker, and
before the running unit exits it finds the marker, clears it and runs once
more from the then-current tip. ``software.state.lock``, held only briefly,
makes the check and the marker atomic with the unit's decision to exit: the
unit releases ``software.lock`` while holding it. A unit started anyway (two
starts before the first unit took the lock) finds the lock held, leaves the
marker and exits. Unit names are unique, so a start never collides with a
unit that is still exiting.

Each update moves to the branch's tip at the time it runs:

1. ``fetch``: fetch the branch named by ``channel`` in host.json from GitHub
   into one checkout and move to its tip, descendant or not (R15);
2. the change set is ``git diff --name-only APPLIED NEW``, where APPLIED is
   the commit of the last update that finished; with none, every action runs;
3. ``build``: when the change set touches what tools/fleet/hostsvc/Dockerfile
   copies, build ``autonomy-hostsvc:COMMIT``;
4. ``install``: when it touches what install.sh installs from
   (tools/fleet/firecracker/, deploy/releases/, tools/network/idkit/), run
   install.sh;
5. ``replace``: when ``build`` ran, run-container with the new image;
6. ``golden``: always, once the actions above are done: auto-ioidh's golden
   refresh through its entry point, in the host service's container
   (``docker exec autonomy-hostsvc python3 -m tools.fleet.hostsvc
   golden-refresh``, auto-a2msx). The refresh decides what is stale: the base
   images (whose Dockerfiles are no input above), the session builder (the
   guest files install.sh installs) and each workspace's golden. The unit
   waits for it, so a later update's ``replace`` never stops a build. The
   commit is applied before it runs: a failed refresh is the failed step and
   the result, and the next update does not redo the actions.

The first failing step ends the update; nothing after it runs, so a failed
build never replaces the running service. Each command's output goes to the
unit's journal. The phase is kept in software.json in the state directory,
which survives a container replacement (run-container mounts it), and
``GET /api/machine/status`` returns it as ``software`` (:meth:`HostSoftware.status`),
with the golden refresh's phase (only its phase: its record names every
organization's workspaces) while ``golden`` runs.
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time

STATE_DIR = "/var/lib/autonomy-hostsvc"
#: ``{"channel": "dev"}``: the branch this host follows (R16). install.sh
#: writes it when absent; editing it changes the channel.
HOST_JSON = "host.json"
SOFTWARE_JSON = "software.json"
#: Held by the running update unit for its whole life.
LOCK = "software.lock"
#: Held briefly: the pending marker, and the running unit's decision to exit.
STATE_LOCK = "software.state.lock"
#: A start that arrived while an update ran: the running unit runs once more.
PENDING = "software.pending"
SCRIPT = "software-update.py"
CHECKOUT = "/opt/firecracker/checkout"
ORIGIN = "https://github.com/auto-network/autonomy.git"
IMAGE = "autonomy-hostsvc"
#: run-container's container name.
CONTAINER = "autonomy-hostsvc"
#: The golden refresh's record (golden_refresh.STATE), in the same directory.
GOLDEN_JSON = "golden.json"
#: The dashboard modules the golden refresh's base phase imports
#: (image_builder.build_base, auto-ioidh) and those that they import, copied
#: into the image. A host builds with the list of the version it runs, so an
#: update that needs one more is built by hand once (the Dockerfile's head).
AGENTS_INPUTS = ("agents/__init__.py", "agents/env_sources.py", "agents/image_build_run.py",
                 "agents/image_builder.py", "agents/organization_trust.py", "agents/workspace_settings.py")
#: What tools/fleet/hostsvc/Dockerfile copies (its COPY lines).
HOSTSVC_INPUTS = ("tools/fleet/", "tools/dashboard/", "tools/network/", "tools/init/",
                  "tools/graph/", "tools/data_paths.py", "deploy/requirements.txt",
                  *AGENTS_INPUTS)
#: The guest files: installed to /opt/firecracker/guest and read from there
#: (the guest drive, the builder), never from the host service's image, so a
#: change to them alone rebuilds and restarts nothing.
GUEST_INPUTS = ("tools/fleet/firecracker/guest/",)
#: What install.sh installs from (its guest agent's idkit modules included).
INSTALL_INPUTS = ("tools/fleet/firecracker/", "deploy/releases/", "tools/network/idkit/")
#: The environment variable run-container sets to the image it runs.
RUNNING_ENV = "AUTONOMY_HOSTSVC_IMAGE"


def _held(lock) -> bool:
    """Whether another open file holds *lock* (an open file of software.lock)."""
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    fcntl.flock(lock, fcntl.LOCK_UN)
    return False


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


# ---- in the host service container ---------------------------------------

class HostSoftware:
    """The container's side: start an update on the host, and read its state."""

    def __init__(self, run=None, state_dir: str = STATE_DIR, environ=os.environ,
                 clock=time.time, token=None):
        if run is None:
            from tools.fleet.firecracker.lib.microvm import _run as run
        self.run = run
        self.state_dir = state_dir
        self.environ = environ
        self.clock = clock
        self.token = token or (lambda: os.urandom(3).hex())

    def start(self) -> dict:
        """Start an update: ``{ok, queued: True}`` while one runs (it runs
        once more when it finishes); else ``{ok, unit}``, a new host systemd
        unit, and ``detail`` when systemd-run refused. The script is copied
        under the state lock, so two starts never write it at once."""
        from tools.fleet.hostsvc.vmlife import HOST

        path = lambda name: os.path.join(self.state_dir, name)  # noqa: E731
        with open(path(STATE_LOCK), "a") as state, open(path(LOCK), "a") as lock:
            fcntl.flock(state, fcntl.LOCK_EX)
            if _held(lock):
                open(path(PENDING), "w").close()
                return {"ok": True, "queued": True}
            unit = f"autonomy-hostsvc-update-" \
                   f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(self.clock()))}-{self.token()}"
            script = path(SCRIPT)
            with open(__file__, "rb") as src, open(script + ".tmp", "wb") as dst:
                dst.write(src.read())
            os.replace(script + ".tmp", script)
            r = self.run(HOST + ["systemd-run", "--quiet", "--unit", unit, "--collect",
                                 "python3", script, unit], check=False)
        if r.returncode != 0:
            return {"ok": False, "unit": unit, "detail": (r.stderr or "").strip()}
        return {"ok": True, "unit": unit}

    def status(self) -> dict:
        """``software`` in GET /api/machine/status: the running image, the
        channel, the update in progress (with its phase) and the last result."""
        host = _read_json(os.path.join(self.state_dir, HOST_JSON)) or {}
        state = _read_json(os.path.join(self.state_dir, SOFTWARE_JSON)) or {}
        update = state.get("update")
        if update and update.get("phase") == "golden":
            golden = _read_json(os.path.join(self.state_dir, GOLDEN_JSON)) or {}
            update = {**update, "golden_phase": golden.get("phase")}
        return {"running": self.environ.get(RUNNING_ENV), "channel": host.get("channel"),
                "applied": state.get("applied"), "update": update,
                "last": state.get("last")}


# ---- on the host ----------------------------------------------------------

def actions(changed) -> list[str]:
    """The steps after ``fetch`` for a change set (*changed*: the changed
    paths, or None when no update has finished here: every step)."""
    def touches(prefixes, unless=()):
        return changed is None or any(p.startswith(prefixes) and not p.startswith(unless)
                                      for p in changed)

    out = []
    if touches(HOSTSVC_INPUTS, unless=GUEST_INPUTS):
        out.append("build")
    if touches(INSTALL_INPUTS):
        out.append("install")
    if "build" in out:
        out.append("replace")
    return out


class Failed(Exception):
    pass


class Update:
    """One update on the host. *call(argv, **kw)* runs a command with its
    output to the journal (subprocess.run); *pipe(producer, consumer)* runs
    ``producer | consumer``."""

    def __init__(self, unit: str, state_dir: str = STATE_DIR, checkout: str = CHECKOUT,
                 origin: str = ORIGIN, call=subprocess.run, pipe=None, clock=time.time):
        self.unit, self.state_dir, self.checkout, self.origin = unit, state_dir, checkout, origin
        self.call, self.clock = call, clock
        self.pipe = pipe or _pipe

    def _now(self):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))

    def _path(self, name):
        return os.path.join(self.state_dir, name)

    def _save(self, state):
        path = self._path(SOFTWARE_JSON)
        with open(path + ".tmp", "w") as f:
            json.dump(state, f, sort_keys=True)
        os.replace(path + ".tmp", path)

    def _git(self, *args, out=False):
        r = self.call(["git", "-C", self.checkout, *args],
                      **({"capture_output": True, "text": True} if out else {}))
        if r.returncode != 0:
            raise Failed(f"git {args[0]} rc={r.returncode}")
        return r.stdout if out else None

    def _script(self, path, arg):
        """A script of the checkout, as root on the host."""
        r = self.call([os.path.join(self.checkout, path), arg])
        if r.returncode != 0:
            raise Failed(f"{path} rc={r.returncode}")

    def run(self) -> "dict | None":
        """Run updates until none is pending: the last one's result, or None
        when another unit was running (the pending marker left for it)."""
        pending = self._path(PENDING)
        with open(self._path(STATE_LOCK), "a") as state, open(self._path(LOCK), "a") as lock:
            fcntl.flock(state, fcntl.LOCK_EX)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                open(pending, "w").close()
                return None
            while True:
                if os.path.exists(pending):
                    os.unlink(pending)
                fcntl.flock(state, fcntl.LOCK_UN)
                last = self._once()
                fcntl.flock(state, fcntl.LOCK_EX)
                if not os.path.exists(pending):
                    # Released under the state lock: a start from here on
                    # starts a new unit.
                    fcntl.flock(lock, fcntl.LOCK_UN)
                    return last

    def _once(self) -> dict:
        state = _read_json(self._path(SOFTWARE_JSON)) or {}
        applied = state.get("applied")
        update = {"unit": self.unit, "started_at": self._now(), "from": applied, "to": None,
                  "phase": "fetch", "steps": []}
        state["update"] = update
        self._save(state)

        def step(name, fn):
            update["phase"] = name
            self._save(state)
            try:
                fn()
            except Failed:
                update["steps"].append({"step": name, "result": "failed"})
                raise
            update["steps"].append({"step": name, "result": "done"})

        commit = {}

        def fetch():
            channel = (_read_json(self._path(HOST_JSON)) or {}).get("channel")
            if not channel:
                raise Failed("host.json names no channel")
            if not os.path.isdir(os.path.join(self.checkout, ".git")):
                if self.call(["git", "init", "-q", self.checkout]).returncode != 0:
                    raise Failed("git init")
            self._git("fetch", "--quiet", self.origin, f"refs/heads/{channel}")
            self._git("checkout", "--quiet", "--force", "--detach", "FETCH_HEAD")
            commit["full"] = self._git("rev-parse", "HEAD", out=True).strip()
            commit["short"] = self._git("rev-parse", "--short=9", "HEAD", out=True).strip()
            update["to"] = commit["full"]
            commit["changed"] = None if applied is None else \
                self._git("diff", "--name-only", applied, commit["full"], out=True).split()

        def build():
            r = self.pipe(["git", "-C", self.checkout, "archive", commit["full"], "tools",
                           "deploy/requirements.txt", *AGENTS_INPUTS],
                          ["docker", "build", "-f", "tools/fleet/hostsvc/Dockerfile",
                           "-t", f"{IMAGE}:{commit['short']}", "-"])
            if r != 0:
                raise Failed(f"docker build rc={r}")

        def golden():
            r = self.call(["docker", "exec", CONTAINER, "python3", "-m", "tools.fleet.hostsvc",
                           "golden-refresh"])
            if r.returncode != 0:
                raise Failed(f"golden-refresh rc={r.returncode}")

        try:
            step("fetch", fetch)
            todo = actions(commit["changed"])
            steps = {"build": build,
                     "install": lambda: self._script("tools/fleet/firecracker/install.sh",
                                                     commit["short"]),
                     "replace": lambda: self._script("tools/fleet/hostsvc/run-container",
                                                     f"{IMAGE}:{commit['short']}")}
            for name in todo:
                step(name, steps[name])
            state["applied"] = commit["full"]
            step("golden", golden)
            result = {"result": "done"}
        except Failed as e:
            result = {"result": "failed", "failed_step": update["phase"], "detail": str(e)}
            print(f"software update {self.unit}: {update['phase']} failed: {e}", flush=True)
        # The safe collectors after every update, done or failed (auto-tvqio):
        # a failed build or install leaves its images and trees behind.
        collected = self.call(["docker", "exec", CONTAINER, "python3", "-m", "tools.fleet.hostsvc",
                               "collect", "--trigger", "update"])
        if collected.returncode != 0:
            print(f"software update {self.unit}: collect rc={collected.returncode}", flush=True)
        state["update"] = None
        update.pop("phase")
        state["last"] = {**update, **result, "finished_at": self._now()}
        self._save(state)
        return state["last"]


def _pipe(producer, consumer) -> int:
    """``producer | consumer``, the consumer's return code (the producer's
    when it alone failed)."""
    p = subprocess.Popen(producer, stdout=subprocess.PIPE)
    c = subprocess.run(consumer, stdin=p.stdout)
    p.stdout.close()
    produced = p.wait()
    return c.returncode or produced


def main(argv) -> int:
    last = Update(argv[0]).run()
    if last is None:
        print(f"software update {argv[0]}: another update is running; it runs once more",
              flush=True)
        return 0
    print(f"software update {argv[0]}: {json.dumps(last, sort_keys=True)}", flush=True)
    return 0 if last["result"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
