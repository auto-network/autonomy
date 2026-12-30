"""The host's software update (auto-6ldbb): the change set's steps, the
update on the host against a real git origin with docker, install.sh and
run-container faked, the container's start through nsenter and systemd-run,
and the route and status."""

from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.fleet.hostsvc import session_api, software
from tools.fleet.hostsvc.tests.test_capacity import Clock
from tools.fleet.hostsvc.tests.test_session_api import HOST, FakeLife, _call

from tools.fleet.hostsvc import capacity as cap
from tools.fleet.hostsvc.tests.test_session_api import FakeMeasures


# ── the change set ────────────────────────────────────────────────────────

@pytest.mark.parametrize("changed, steps", [
    (None, ["build", "install", "replace"]),
    (["tools/fleet/hostsvc/session_api.py"], ["build", "replace"]),
    (["tools/dashboard/server.py"], ["build", "replace"]),
    (["tools/data_paths.py"], ["build", "replace"]),
    (["deploy/requirements.txt"], ["build", "replace"]),
    # The golden refresh's base phase imports image_builder (auto-ioidh).
    (["agents/image_builder.py"], ["build", "replace"]),
    # The Dockerfile copies all of tools/fleet, firecracker included.
    (["tools/fleet/firecracker/bin/fc-vm"], ["build", "install", "replace"]),
    (["deploy/releases/session-base.env"], ["install"]),
    # The guest files are read from /opt/firecracker/guest (the guest drive,
    # the builder), never from the host service's image: installed, nothing
    # rebuilt or restarted.
    (["tools/fleet/firecracker/guest/fc-guest-agent"], ["install"]),
    (["tools/fleet/firecracker/guest/fc-guest-agent", "tools/fleet/hostsvc/vmlife.py"],
     ["build", "install", "replace"]),
    # install.sh installs the guest agent's idkit modules (and tools/network is
    # also the host service's).
    (["tools/network/idkit/keys.py"], ["build", "install", "replace"]),
    (["musings/README.md", "agents/dispatcher.py", "tools/vault/x.py"], []),
    ([], []),
])
def test_the_change_set_decides_the_steps(changed, steps):
    assert software.actions(changed) == steps


def test_the_image_holds_every_agents_module_that_image_builder_imports():
    """The build runs ``import agents.image_builder`` in the image."""
    root = Path(software.__file__).resolve().parents[3]
    needed, open_ = {"agents/__init__.py"}, ["agents/image_builder.py"]
    while open_:
        name = open_.pop()
        if name in needed:
            continue
        needed.add(name)
        for node in ast.parse((root / name).read_text()).body:
            modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else \
                [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)] \
                if isinstance(node, ast.ImportFrom) and node.module else []
            open_ += [path for path in (module.replace(".", "/") + ".py" for module in modules)
                      if path.startswith("agents/") and (root / path).exists()]
    assert needed == set(software.AGENTS_INPUTS)
    dockerfile = (root / "tools/fleet/hostsvc/Dockerfile").read_text().replace("\\\n", " ")
    copied = next(line for line in dockerfile.splitlines() if line.startswith("COPY agents/"))
    assert set(copied.split()[1:-1]) == needed


# ── the update on the host ────────────────────────────────────────────────

def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


class Origin:
    """A GitHub stand-in: a work tree whose ``dev`` branch the host fetches."""

    def __init__(self, path):
        self.path = path
        path.mkdir()
        _git(path, "init", "-q", "-b", "dev")
        _git(path, "config", "user.email", "t@t")
        _git(path, "config", "user.name", "t")

    def commit(self, *files, msg="c"):
        for name in files:
            f = self.path / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f"{name} {msg}\n")
        _git(self.path, "add", "-A")
        _git(self.path, "commit", "-q", "-m", msg)
        return _git(self.path, "rev-parse", "HEAD")


class Host:
    """The host's commands: git runs, docker build, install.sh and
    run-container are recorded and answer *fail*'s code."""

    def __init__(self, tmp_path, origin):
        self.state = tmp_path / "state"
        self.state.mkdir()
        (self.state / "host.json").write_text('{"channel": "dev"}')
        self.checkout = tmp_path / "checkout"
        self.origin = origin
        self.calls, self.fail, self.seen, self.collected = [], {}, [], []
        #: Called once, in the first step, as if from another process.
        self.during = None
        #: Called when the named command runs (its name: the argv's basename).
        self.on = {}
        self.clock = Clock(1_764_300_000.0)

    def _record(self, name, argv):
        self.calls.append((name, argv))
        # What status reads while the step runs.
        self.seen.append(json.loads((self.state / "software.json").read_text()))
        if self.during is not None:
            during, self.during = self.during, None
            during()
        if name in self.on:
            self.on[name]()
        return self.fail.get(name, 0)

    def call(self, argv, **kw):
        if argv[0] == "git":
            return subprocess.run(argv, **kw)
        if argv[-3:-2] == ["collect"]:
            # The safe collectors at the end of every update: kept apart
            # from the steps (test_every_update_ends_with_the_safe_collectors).
            self.collected.append(argv)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        name = os.path.basename(argv[0])
        return SimpleNamespace(returncode=self._record(name, argv), stdout="", stderr="")

    def pipe(self, producer, consumer):
        assert producer[:4] == ["git", "-C", str(self.checkout), "archive"]
        return self._record("docker build", consumer)

    def update(self, unit="u1"):
        return software.Update(unit, state_dir=str(self.state), checkout=str(self.checkout),
                               origin=str(self.origin.path), call=self.call, pipe=self.pipe,
                               clock=self.clock).run()

    def names(self):
        return [name for name, _ in self.calls]

    def status(self, environ=None):
        return software.HostSoftware(run=None, state_dir=str(self.state),
                                     environ=environ or {}).status()


@pytest.fixture
def host(tmp_path):
    origin = Origin(tmp_path / "origin")
    return Host(tmp_path, origin)


def test_the_first_update_fetches_the_channel_and_runs_every_step(host):
    tip = host.origin.commit("tools/fleet/hostsvc/x.py")
    last = host.update()
    short = tip[:9]
    assert last["result"] == "done" and (last["from"], last["to"]) == (None, tip)
    assert [s["step"] for s in last["steps"]] == ["fetch", "build", "install", "replace", "golden"]
    assert host.calls == [
        ("docker build", ["docker", "build", "-f", "tools/fleet/hostsvc/Dockerfile",
                          "-t", f"autonomy-hostsvc:{short}", "-"]),
        ("install.sh", [str(host.checkout / "tools/fleet/firecracker/install.sh"), short]),
        ("run-container", [str(host.checkout / "tools/fleet/hostsvc/run-container"),
                           f"autonomy-hostsvc:{short}"]),
        # auto-a2msx: auto-ioidh's golden refresh, in the replaced service.
        ("docker", ["docker", "exec", "autonomy-hostsvc", "python3", "-m", "tools.fleet.hostsvc", "golden-refresh"])]
    assert _git(host.checkout, "rev-parse", "HEAD") == tip
    status = host.status({"AUTONOMY_HOSTSVC_IMAGE": f"autonomy-hostsvc:{short}"})
    assert status["running"] == f"autonomy-hostsvc:{short}" and status["channel"] == "dev"
    assert status["applied"] == tip and status["update"] is None
    assert status["last"]["result"] == "done" and status["last"]["unit"] == "u1"


def test_the_phase_is_in_the_status_while_each_step_runs(host):
    host.origin.commit("tools/fleet/hostsvc/x.py")
    host.update()
    assert [s["update"]["phase"] for s in host.seen] == ["build", "install", "replace", "golden"]
    assert [[x["step"] for x in s["update"]["steps"]] for s in host.seen] == [
        ["fetch"], ["fetch", "build"], ["fetch", "build", "install"],
        ["fetch", "build", "install", "replace"]]


def test_a_host_service_change_rebuilds_and_replaces_without_install(host):
    host.origin.commit("tools/fleet/hostsvc/x.py")
    host.update()
    host.calls.clear()
    tip = host.origin.commit("tools/fleet/hostsvc/session_api.py", msg="2")
    last = host.update("u2")
    assert host.names() == ["docker build", "run-container", "docker"]
    assert last["from"] != tip and last["to"] == tip and last["result"] == "done"


def test_a_firecracker_change_runs_install(host):
    host.origin.commit("tools/fleet/hostsvc/x.py")
    host.update()
    host.calls.clear()
    host.origin.commit("tools/fleet/firecracker/bin/fc-vm", msg="2")
    assert [s["step"] for s in host.update("u2")["steps"]] == ["fetch", "build", "install",
                                                               "replace", "golden"]
    host.calls.clear()
    host.origin.commit("deploy/releases/session-base.env", msg="3")
    host.update("u3")
    assert host.names() == ["install.sh", "docker"]


def test_a_change_outside_every_input_moves_the_checkout_and_checks_the_goldens(host):
    """The golden refresh decides staleness itself (a base Dockerfile is no
    input of build or install), so it runs after every update."""
    host.origin.commit("tools/fleet/hostsvc/x.py")
    host.update()
    host.calls.clear()
    tip = host.origin.commit("agents/Dockerfile", msg="2")
    last = host.update("u2")
    assert host.calls == [("docker", ["docker", "exec", "autonomy-hostsvc", "python3", "-m", "tools.fleet.hostsvc", "golden-refresh"])] and last["result"] == "done"
    assert [s["step"] for s in last["steps"]] == ["fetch", "golden"]
    assert host.status()["applied"] == tip


def test_a_failed_golden_refresh_is_the_failed_step_and_the_commit_stays_applied(host):
    host.origin.commit("tools/fleet/hostsvc/x.py")
    host.update()
    host.calls.clear()
    tip = host.origin.commit("tools/fleet/hostsvc/session_api.py", msg="2")
    host.fail["docker"] = 1
    last = host.update("u2")
    assert (last["result"], last["failed_step"]) == ("failed", "golden")
    assert last["steps"][-1] == {"step": "golden", "result": "failed"}
    assert host.status()["applied"] == tip                 # the next update redoes nothing
    host.calls.clear()
    del host.fail["docker"]
    host.origin.commit("musings/note.md", msg="3")
    host.update("u3")
    assert host.names() == ["docker"]


def test_the_golden_refreshs_phase_alone_is_in_the_status_while_it_runs(host):
    host.origin.commit("tools/fleet/hostsvc/x.py")
    seen = []

    def refreshing():
        (host.state / "golden.json").write_text(json.dumps({
            "phase": "rebuild_goldens", "workspaces": {"a1" * 32 + "/dev": {"golden": "x"}}}))
        seen.append(host.status())

    host.on["docker"] = refreshing
    host.update()
    update = seen[0]["update"]
    assert update["phase"] == "golden" and update["golden_phase"] == "rebuild_goldens"
    assert "a1" * 32 not in json.dumps(seen[0])            # no organization's workspaces
    assert "golden_phase" not in json.dumps(host.status())  # only while it runs


def test_a_failed_build_keeps_the_running_service_and_names_the_step(host):
    first = host.origin.commit("tools/fleet/hostsvc/x.py")
    host.update()
    host.calls.clear()
    host.origin.commit("tools/fleet/hostsvc/x.py", "tools/fleet/firecracker/bin/fc-vm", msg="2")
    host.fail["docker build"] = 1
    last = host.update("u2")
    assert host.names() == ["docker build"]            # no install, no run-container
    assert (last["result"], last["failed_step"]) == ("failed", "build")
    assert last["steps"][-1] == {"step": "build", "result": "failed"}
    assert host.status()["applied"] == first
    # The fix: the change set is from the last applied commit, so the
    # firecracker change the failed update never installed is installed now.
    host.calls.clear()
    host.fail.clear()
    host.origin.commit("tools/fleet/hostsvc/x.py", msg="3")
    host.update("u3")
    assert host.names() == ["docker build", "install.sh", "run-container", "docker"]


def test_a_failed_install_does_not_replace(host):
    host.origin.commit("tools/fleet/hostsvc/x.py")
    host.fail["install.sh"] = 2
    last = host.update()
    assert host.names() == ["docker build", "install.sh"]
    assert (last["failed_step"], last["detail"]) == (
        "install", "tools/fleet/firecracker/install.sh rc=2")


def test_the_tip_is_taken_even_when_it_is_not_a_descendant(host):
    base = host.origin.commit("tools/fleet/hostsvc/x.py")
    host.origin.commit("tools/fleet/hostsvc/y.py", msg="a")
    host.update()
    # Another publisher's line, from the base.
    _git(host.origin.path, "reset", "-q", "--hard", base)
    other = host.origin.commit("tools/fleet/hostsvc/z.py", msg="b")
    last = host.update("u2")
    assert last["result"] == "done" and _git(host.checkout, "rev-parse", "HEAD") == other


def test_another_channel_is_another_branch(host):
    host.origin.commit("tools/fleet/hostsvc/x.py")
    _git(host.origin.path, "branch", "release")
    host.origin.commit("tools/fleet/hostsvc/y.py", msg="dev only")
    (host.state / "host.json").write_text('{"channel": "release"}')
    last = host.update()
    assert last["to"] == _git(host.origin.path, "rev-parse", "release")


def test_a_fetch_that_fails_is_the_failed_step(host):
    host.origin.commit("tools/fleet/hostsvc/x.py")
    (host.state / "host.json").write_text('{"channel": "nosuch"}')
    last = host.update()
    assert (last["result"], last["failed_step"], last["to"]) == ("failed", "fetch", None)
    assert host.calls == [] and host.status()["applied"] is None


# ── in the container ──────────────────────────────────────────────────────

class Run:
    def __init__(self, rc=0, stderr=""):
        self.argv, self.rc, self.stderr = [], rc, stderr

    def __call__(self, argv, check=True):
        self.argv.append(argv)
        return SimpleNamespace(returncode=self.rc, stdout="", stderr=self.stderr)


def test_start_runs_the_update_in_a_new_host_unit(tmp_path):
    run = Run()
    tokens = iter(["aaaaaa", "bbbbbb"])
    sw = software.HostSoftware(run=run, state_dir=str(tmp_path), clock=Clock(1_764_300_000.0),
                               token=lambda: next(tokens))
    first, second = sw.start(), sw.start()
    script = str(tmp_path / "software-update.py")
    assert first == {"ok": True, "unit": "autonomy-hostsvc-update-20251128T032000Z-aaaaaa"}
    assert second["unit"] != first["unit"]
    assert run.argv[0] == ["nsenter", "--target", "1", "--mount", "--", "systemd-run",
                           "--quiet", "--unit", first["unit"], "--collect",
                           "python3", script, first["unit"]]
    with open(software.__file__, "rb") as f:
        assert open(script, "rb").read() == f.read()


def test_start_reports_a_refusal(tmp_path):
    sw = software.HostSoftware(run=Run(1, "Unit already exists\n"), state_dir=str(tmp_path))
    out = sw.start()
    assert (out["ok"], out["detail"]) == (False, "Unit already exists")


def test_the_status_of_a_host_never_updated(tmp_path):
    assert software.HostSoftware(run=None, state_dir=str(tmp_path), environ={}).status() == {
        "running": None, "channel": None, "applied": None, "update": None, "last": None}


def test_the_host_side_imports_only_the_standard_library():
    """The host runs this file on its own python3, outside the image."""
    import ast

    tree = ast.parse(open(software.__file__).read())
    top = {a.name.split(".")[0] for n in tree.body if isinstance(n, ast.Import) for a in n.names}
    top |= {n.module.split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom)}
    assert top <= {"__future__", "fcntl", "json", "os", "subprocess", "sys", "time"}


# ── the route ─────────────────────────────────────────────────────────────

class FakeSoftware:
    def __init__(self, ok=True):
        self.ok, self.starts = ok, 0

    def start(self):
        self.starts += 1
        return {"ok": self.ok, "unit": "autonomy-hostsvc-update-x",
                **({} if self.ok else {"detail": "refused"})}

    def status(self):
        return {"running": "autonomy-hostsvc:abc", "channel": "dev", "applied": None,
                "update": None, "last": None}


def _app(tmp_path, sw):
    capacity = cap.Capacity(FakeMeasures(), state_dir=str(tmp_path / "capacity"), clock=Clock())
    service = session_api.SessionService(FakeLife(), host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"), capacity=capacity,
                                         software=sw)
    return session_api.make_app(service)


def test_the_route_starts_an_update_and_the_status_carries_software(tmp_path):
    sw = FakeSoftware()
    app = _app(tmp_path, sw)
    assert _call(app, "POST", "/api/software/update", json_body={}) == (
        202, {"unit": "autonomy-hostsvc-update-x"})
    assert sw.starts == 1
    status, body = _call(app, "GET", "/api/machine/status")
    assert status == 200 and body["software"]["channel"] == "dev"


def test_the_route_reports_a_unit_that_did_not_start(tmp_path):
    status, body = _call(_app(tmp_path, FakeSoftware(ok=False)), "POST", "/api/software/update",
                         json_body={})
    assert (status, body["refusal"], body["error"]) == (500, "update-not-started", "refused")


# ── at most one update, at most one queued ────────────────────────────────

def test_starts_during_an_update_start_no_unit_and_it_runs_once_more(host):
    host.origin.commit("tools/fleet/hostsvc/x.py")
    run = Run()
    sw = software.HostSoftware(run=run, state_dir=str(host.state))
    answers = []

    def publishes():
        # Another publisher's commit, then many notifications while the
        # update builds the first one.
        host.origin.commit("tools/fleet/hostsvc/y.py", msg="2")
        answers.extend(sw.start() for _ in range(50))

    host.during = publishes
    last = host.update()
    assert run.argv == [] and answers == [{"ok": True, "queued": True}] * 50
    # One more run, from the tip at the time: its change set is y.py only.
    tip = _git(host.origin.path, "rev-parse", "HEAD")
    assert last["to"] == tip and last["result"] == "done"
    assert host.names() == ["docker build", "install.sh", "run-container", "docker",
                            "docker build", "run-container", "docker"]
    assert not (host.state / "software.pending").exists()
    # Finished: the next start starts a unit.
    assert sw.start()["ok"] and len(run.argv) == 1


def test_a_unit_that_finds_an_update_running_leaves_it_pending_and_exits(host):
    import fcntl

    host.origin.commit("tools/fleet/hostsvc/x.py")
    with open(host.state / "software.lock", "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)            # the running unit
        assert host.update("u2") is None
    assert host.calls == [] and (host.state / "software.pending").exists()
    assert host.status()["update"] is None


def test_concurrent_starts_write_one_whole_script(tmp_path):
    import threading

    sw = software.HostSoftware(run=Run(), state_dir=str(tmp_path))
    threads = [threading.Thread(target=sw.start) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with open(software.__file__, "rb") as f:
        assert (tmp_path / "software-update.py").read_bytes() == f.read()
    assert not (tmp_path / "software-update.py.tmp").exists()


def test_the_route_answers_queued_while_an_update_runs(tmp_path):
    class Queued(FakeSoftware):
        def start(self):
            return {"ok": True, "queued": True}

    assert _call(_app(tmp_path, Queued()), "POST", "/api/software/update", json_body={}) == (
        202, {"queued": True})


def test_every_update_ends_with_the_safe_collectors(host):
    """auto-tvqio: done or failed, an update collects what a build, an
    install or a replaced service left behind."""
    collect = ["docker", "exec", "autonomy-hostsvc", "python3", "-m", "tools.fleet.hostsvc",
               "collect", "--trigger", "update"]
    host.origin.commit("tools/fleet/hostsvc/x.py")
    assert host.update()["result"] == "done"
    host.origin.commit("tools/fleet/hostsvc/y.py", msg="2")
    host.fail["docker build"] = 1
    assert host.update("u2")["result"] == "failed"
    assert host.collected == [collect, collect]
