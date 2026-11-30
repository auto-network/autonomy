"""The session golden built inside a VM (auto-2uxol.11): the host service's
side, against fakes of vmlife, ZFS and the guest link."""
import base64
import json
import subprocess
import threading

import fcntl
import json
import os
import tempfile
import threading
import time

import pytest

from tools.fleet.hostsvc import golden_build
from tools.fleet.hostsvc.vmlife import DISK_ROOT

IMAGE_ID = "sha256:" + "ab" * 32
RECIPE = b"FROM autonomy-session-platform\nRUN touch /marker\n"


class FakeRun:
    def __init__(self):
        self.datasets = {"data/fc/golden/session-builder-111111111111@base",
                         "data/fc/golden/session-builder-222222222222@base"}
        self.clones: dict[str, str] = {}
        self.calls: list[list[str]] = []

    def __call__(self, argv, check=True):
        a = list(argv)
        self.calls.append(a)
        rc, out = 0, ""
        if a[:2] == ["zfs", "list"]:
            if "snapshot" in a:
                out = "\n".join(sorted(d for d in self.datasets if "@" in d))   # creation order = name here
            else:
                rc = 0 if a[-1] in self.datasets else 1
        elif a[:3] == ["zfs", "get", "-H"]:
            out = self.clones.get(a[-1], "-")
        elif a[:2] == ["zfs", "destroy"]:
            root = a[-1]
            self.datasets = {d for d in self.datasets if d != root and not d.startswith(root + "@")
                             and not d.startswith(root + "/")}
        elif a[:2] == ["zfs", "rename"]:
            self.datasets.discard(a[2]); self.datasets.add(a[3])
        elif a[:2] == ["zfs", "snapshot"]:
            self.datasets.add(a[2])
        if check and rc:
            raise subprocess.CalledProcessError(rc, a)
        return subprocess.CompletedProcess(a, rc, out, "")


class FakeLife:
    def __init__(self):
        self.run = FakeRun()
        self.log: list[str] = []
        self.state_dir = os.path.join(tempfile.mkdtemp(), "vms")
        self.vms: dict = {}

    def start(self, **kw):
        self.log.append(f"start {kw['golden']}")
        self.run.datasets.add(f"{DISK_ROOT}/{kw['session_disk_id']}")
        self.disk = f"{DISK_ROOT}/{kw['session_disk_id']}"
        self.vms[kw["session"]] = {"session": kw["session"], "session_disk_id": kw["session_disk_id"]}
        return {"vmid": "fcs-0"}

    def stop(self, session):
        self.log.append("stop")
        self.vms.pop(session, None)
        return {"stopped": True, "kept": getattr(self, "disk", None)}

    def records(self):
        return list(self.vms.values())

    def find(self, session):
        return self.vms.get(session)


class FakeControl:
    def __init__(self):
        self.events, self.order, self.closed = {}, {}, threading.Event()


class FakeStream:
    def __init__(self, links, op, body):
        if op == "files.put":
            # The guest agent's contract: files.put declares its size, an integer.
            if links.refuse_put or not isinstance(body.get("size"), int) or isinstance(body.get("size"), bool):
                raise golden_build.guest_link.GuestRefused("bad-request", "size must be an integer")
        self.links, self.op, self.body, self.data = links, op, body, b""
        payload = links.files.get(body["path"], b"") if op == "files.get" else b""
        self.result = {"size": len(payload)} if op == "files.get" else {}
        self.out = [{"data_b64": base64.b64encode(payload).decode()}, {"end": True}] if op == "files.get" else []

    def send(self, rec):
        if "data_b64" in rec:
            self.data += base64.b64decode(rec["data_b64"])
        if rec.get("end"):
            assert len(self.data) == self.body["size"], "the declared size is not what was sent"
            self.links.put[self.body["path"]] = self.data
            self.out = [{"ok": True, "end": True}]

    def recv(self):
        return self.out.pop(0) if self.out else None

    def close(self):
        pass


class FakeLinks:
    """The builder's guest agent: setup.run 'builds' and reports its exit."""

    def __init__(self, life, code=0, result=None):
        self.life, self.code, self.ctl = life, code, FakeControl()
        self.put: dict[str, bytes] = {}
        self.refuse_put = False
        self.files = {"/build/out/result.json": json.dumps(result or {"image_id": IMAGE_ID}).encode()}

    def control(self, session):
        return self.ctl

    def stream(self, session, op, body):
        self.life.log.append(f"{op} {body['path']}")
        return FakeStream(self, op, body)

    def request(self, session, op, body, timeout=10):
        self.life.log.append(op)
        if op == "setup.run":
            self.ctl.events["setup.exited"] = {"code": self.code, "log_tail": "step 3/4\nERROR: nope"}
            self.ctl.order["setup.exited"] = 1
        return {}

    def forget(self, session):
        pass


def build(life, links, **kw):
    return golden_build.build(life, RECIPE, "autonomy/autonomy-developer", links=links,
                              sleep=lambda s: None, say=lambda m: None, **kw)


def test_the_recipe_builds_in_a_vm_and_its_disk_becomes_the_golden():
    life = FakeLife()
    links = FakeLinks(life)
    out = build(life, links)
    assert out == {"golden": "data/fc/golden/autonomy-developer", "image_id": IMAGE_ID}
    assert life.log == ["start session-builder-222222222222",          # the newest builder
                        "files.put /build/recipe.Dockerfile", "files.put /build/image",
                        "setup.run", "files.get /build/out/result.json", "shutdown", "stop"]
    assert links.put["/build/recipe.Dockerfile"] == RECIPE
    assert links.put["/build/image"] == b"autonomy/autonomy-developer"
    run = life.run
    assert ["zfs", "rename", life.disk, "data/fc/golden/autonomy-developer"] in run.calls
    assert "data/fc/golden/autonomy-developer@base" in run.datasets
    assert ["zfs", "set", f"autonomy:image-id={IMAGE_ID}", "data/fc/golden/autonomy-developer"] in run.calls
    assert not any(c[:2] == ["mount"] or "mount" in c for c in run.calls)   # the disk is never mounted


def test_a_guest_refusal_is_a_typed_build_failure_with_nothing_left():
    life = FakeLife()
    links = FakeLinks(life)
    links.refuse_put = True
    with pytest.raises(golden_build.BuildFailed, match="bad-request"):
        build(life, links)
    assert life.log[-1] == "stop" and life.disk not in life.run.datasets


def test_a_failed_build_reports_its_last_lines_and_leaves_no_golden():
    life = FakeLife()
    with pytest.raises(golden_build.BuildFailed) as e:
        build(life, FakeLinks(life, code=1))
    assert e.value.log_tail.endswith("ERROR: nope") and "exited 1" in e.value.detail
    assert life.log[-1] == "stop" and life.disk not in life.run.datasets
    assert not any(c[:2] == ["zfs", "rename"] for c in life.run.calls)


def test_a_result_larger_than_the_cap_is_refused():
    life = FakeLife()
    links = FakeLinks(life)
    links.files["/build/out/result.json"] = b" " * (golden_build.RESULT_MAX + 1)
    with pytest.raises(golden_build.BuildFailed, match="larger than"):
        build(life, links)
    assert life.disk not in life.run.datasets


@pytest.mark.parametrize("result", [{"image_id": "not-an-id"}, ["x"], {}])
def test_a_result_without_an_image_id_is_refused(result):
    life = FakeLife()
    with pytest.raises(golden_build.BuildFailed, match="no image id"):
        build(life, FakeLinks(life, result=result or {"other": 1}))


def test_a_golden_with_clones_is_not_replaced():
    life = FakeLife()
    life.run.datasets |= {"data/fc/golden/autonomy-developer", "data/fc/golden/autonomy-developer@base"}
    life.run.clones["data/fc/golden/autonomy-developer@base"] = "data/fc/session/run/fcs-3/root"
    with pytest.raises(golden_build.BuildFailed, match="clones"):
        build(life, FakeLinks(life))
    assert "data/fc/golden/autonomy-developer@base" in life.run.datasets
    assert life.disk not in life.run.datasets


def test_no_builder_golden_is_a_typed_failure():
    life = FakeLife()
    life.run.datasets = set()
    with pytest.raises(golden_build.BuildFailed, match="fc-golden-builder"):
        build(life, FakeLinks(life))


# ---- builds hold locks; orphans are reaped (auto-pu3b6) -----------------------

def _locks(life):
    d = golden_build.lock_dir_of(life)
    return sorted(n for n in os.listdir(d) if n != "build.lock") if os.path.isdir(d) else []


def test_a_build_holds_its_own_lock_and_leaves_none_behind():
    """A build's lock file names its VM and disk while it runs, and is gone
    when it ends, whether the build succeeds or fails."""
    life = FakeLife()
    links = FakeLinks(life)
    seen = {}
    real_put = golden_build._put

    def spying_put(links_, session, path, data):
        (name,) = _locks(life)
        seen.update(json.load(open(os.path.join(golden_build.lock_dir_of(life), name))))
        return real_put(links_, session, path, data)

    golden_build._put = spying_put
    try:
        golden_build.build(life, b"FROM autonomy-session\n", "autonomy/dev", links=links, say=lambda m: None)
    finally:
        golden_build._put = real_put
    assert seen["session"].startswith("golden-build-") and seen["disk_id"]
    assert _locks(life) == []
    life2 = FakeLife()
    with pytest.raises(golden_build.BuildFailed):
        golden_build.build(life2, b"x", "autonomy/dev", links=FakeLinks(life2, code=1), say=lambda m: None)
    assert _locks(life2) == []


def test_a_build_whose_driver_died_is_reaped_and_a_live_one_is_not():
    """SJC-3, 2026-11-29: an update replaced the host service mid-build and
    the build VMs ran on with no owner. A lock nobody holds means no driver:
    its VM is stopped and its disk destroyed. A held lock is left alone, and
    a build VM from before builds held locks is reaped too."""
    life = FakeLife()
    d = golden_build.lock_dir_of(life)
    os.makedirs(d)
    for session, disk in (("golden-build-dead00000000", "d-dead"), ("golden-build-live00000000", "d-live")):
        life.vms[session] = {"session": session, "session_disk_id": disk}
        life.run.datasets.add(f"{DISK_ROOT}/{disk}")
        with open(os.path.join(d, f"{session}.lock"), "w") as f:
            json.dump({"session": session, "disk_id": disk}, f)
    life.vms["golden-build-old000000000"] = {"session": "golden-build-old000000000", "session_disk_id": "d-old"}
    life.run.datasets.add(f"{DISK_ROOT}/d-old")
    life.vms["auto-1130-000000"] = {"session": "auto-1130-000000", "session_disk_id": "d-user"}
    held = open(os.path.join(d, "golden-build-live00000000.lock"))
    fcntl.flock(held, fcntl.LOCK_EX)                  # its driver is alive
    try:
        reaped = golden_build.reap_orphans(life, say=lambda m: None)
    finally:
        held.close()
    assert sorted(reaped) == ["golden-build-dead00000000", "golden-build-old000000000"]
    assert sorted(life.vms) == ["auto-1130-000000", "golden-build-live00000000"]   # a session VM is never touched
    assert f"{DISK_ROOT}/d-dead" not in life.run.datasets and f"{DISK_ROOT}/d-old" not in life.run.datasets
    assert f"{DISK_ROOT}/d-live" in life.run.datasets
    assert sorted(os.listdir(d)) == ["golden-build-live00000000.lock"]


def test_a_second_build_waits_for_the_first():
    """A hand-run build and the refresh take turns instead of colliding."""
    life = FakeLife()
    d = golden_build.lock_dir_of(life)
    os.makedirs(d)
    said = []
    held = open(os.path.join(d, "build.lock"), "a")
    fcntl.flock(held, fcntl.LOCK_EX)
    t = threading.Thread(target=golden_build.build, args=(life, b"FROM autonomy-session\n", "autonomy/dev"),
                         kwargs={"links": FakeLinks(life), "say": said.append})
    t.start()
    time.sleep(0.3)
    assert life.log == [] and any("waiting for another image build" in m for m in said)
    held.close()                                       # the first build ends
    t.join(5)
    assert not t.is_alive() and life.log[-1] == "stop"
