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

The update, under one lock so updates run one after another, each moving to
the branch's tip at the time it runs:

1. ``fetch``: fetch the branch named by ``channel`` in host.json from GitHub
   into one checkout and move to its tip, descendant or not (R15);
2. the change set is ``git diff --name-only APPLIED NEW``, where APPLIED is
   the commit of the last update that finished; with none, every action runs;
3. ``build``: when the change set touches what tools/fleet/hostsvc/Dockerfile
   copies, build ``autonomy-hostsvc:COMMIT``;
4. ``install``: when it touches tools/fleet/firecracker/ or deploy/releases/,
   run install.sh;
5. ``replace``: when ``build`` ran, run-container with the new image.

The first failing step ends the update; nothing after it runs, so a failed
build never replaces the running service. Each command's output goes to the
unit's journal. The phase is kept in software.json in the state directory,
which survives a container replacement (run-container mounts it), and
``GET /api/machine/status`` returns it as ``software`` (:meth:`HostSoftware.status`).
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
LOCK = "software.lock"
SCRIPT = "software-update.py"
CHECKOUT = "/opt/firecracker/checkout"
ORIGIN = "https://github.com/auto-network/autonomy.git"
IMAGE = "autonomy-hostsvc"
#: What tools/fleet/hostsvc/Dockerfile copies (its COPY lines).
HOSTSVC_INPUTS = ("tools/fleet/", "tools/dashboard/", "tools/network/", "tools/init/",
                  "tools/graph/", "tools/data_paths.py", "deploy/requirements.txt")
#: What install.sh installs from.
INSTALL_INPUTS = ("tools/fleet/firecracker/", "deploy/releases/")
#: The environment variable run-container sets to the image it runs.
RUNNING_ENV = "AUTONOMY_HOSTSVC_IMAGE"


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
        """Start one update in a new host systemd unit, named uniquely
        (systemd-run refuses a name that is still active): ``{ok, unit}``,
        and ``detail`` when systemd-run refused."""
        from tools.fleet.hostsvc.vmlife import HOST

        unit = f"autonomy-hostsvc-update-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(self.clock()))}" \
               f"-{self.token()}"
        script = os.path.join(self.state_dir, SCRIPT)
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
        return {"running": self.environ.get(RUNNING_ENV), "channel": host.get("channel"),
                "applied": state.get("applied"), "update": state.get("update"),
                "last": state.get("last")}


# ---- on the host ----------------------------------------------------------

def actions(changed) -> list[str]:
    """The steps after ``fetch`` for a change set (*changed*: the changed
    paths, or None when no update has finished here: every step)."""
    def touches(prefixes):
        return changed is None or any(p.startswith(prefixes) for p in changed)

    out = []
    if touches(HOSTSVC_INPUTS):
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

    def run(self) -> dict:
        with open(self._path(LOCK), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return self._locked()

    def _locked(self) -> dict:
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
                           "deploy/requirements.txt"],
                          ["docker", "build", "-f", "tools/fleet/hostsvc/Dockerfile",
                           "-t", f"{IMAGE}:{commit['short']}", "-"])
            if r != 0:
                raise Failed(f"docker build rc={r}")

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
            result = {"result": "done"}
            state["applied"] = commit["full"]
        except Failed as e:
            result = {"result": "failed", "failed_step": update["phase"], "detail": str(e)}
            print(f"software update {self.unit}: {update['phase']} failed: {e}", flush=True)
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
    print(f"software update {argv[0]}: {json.dumps(last, sort_keys=True)}", flush=True)
    return 0 if last["result"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
