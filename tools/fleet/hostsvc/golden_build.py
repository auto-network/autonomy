"""A workspace's session golden, built inside a VM (design graph://11b8d0f1-4b0
§6.7, register P17; bead auto-2uxol.11).

A workspace's recipe is a Dockerfile any member of its organization can
change, so the host's own Docker never runs it. The host service starts one
session-shaped VM through vmlife: its root disk a clone of the session builder
golden (bin/fc-golden-builder), its "session disk" a new sparse zvol that
becomes the golden, its scratch disk for /tmp. Over Contract V it puts the
recipe in the builder's /build (files.put) and runs fc-build-golden
(setup.run), which builds the recipe with itself alone as context, adds
guest/Dockerfile's session target and writes the root filesystem to that zvol.
On success the host reads the size-capped result.json (files.get, json.loads),
shuts the VM down, keeps the zvol (vmlife's stop keeps the session disk) and
renames it to the golden with an @base snapshot. It never mounts the disk the
VM wrote. On failure it prints the build's last lines and keeps no golden.

A build is driven by a process (``hostsvc golden`` or the golden refresh, each a
``docker exec`` in the host service's container) that dies with the container
when an update replaces it, leaving its VM and disk with no owner (auto-pu3b6,
SJC-3 2026-11-29). So every build holds two locks for its whole life: the
host's build lock (one build at a time: a hand-run build and the refresh take
turns) and its own lock file, ``<session>.lock`` naming its VM and disk. The
kernel releases a lock when its process dies, however it dies, so a build
whose lock nobody holds has no driver: :func:`reap_orphans`, run when the
service starts and before every refresh, stops its VM and destroys its disk,
and the next refresh builds it again.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import time
import uuid

from tools.fleet.hostsvc import guest_link
from tools.fleet.hostsvc.session_api import golden_for_image
from tools.fleet.hostsvc.vmlife import DISK_ROOT, GOLDEN_ROOT, HostError

BUILDER_PREFIX = "session-builder-"
RESULT_MAX = 64 * 1024        # bytes of result.json the host reads
BUILD_TIMEOUT_S = 3600
GOLDEN_GIB, SCRATCH_GIB = 32, 16
BUILD_SIZE = {"vcpu": 4, "mem_mib": 8192}
#: Where the build locks live: beside vmlife's VM records in the host
#: service's state directory, which the container and every ``docker exec``
#: in it share.
LOCK_SUBDIR = "builds"
SESSION_PREFIX = "golden-build-"


class BuildFailed(Exception):
    def __init__(self, detail: str, log_tail: str = ""):
        super().__init__(detail)
        self.detail, self.log_tail = detail, log_tail


def newest_builder(run) -> str:
    """The newest session builder golden on this host (fc-golden-builder)."""
    out = run(["zfs", "list", "-H", "-o", "name", "-t", "snapshot", "-s", "creation", "-r", GOLDEN_ROOT]).stdout
    names = [s.split("/")[-1][:-len("@base")] for s in out.split()
             if s.split("/")[-1].startswith(BUILDER_PREFIX) and s.endswith("@base")]
    if not names:
        raise BuildFailed("no session builder golden on this host (run fc-golden-builder)")
    return names[-1]


@contextlib.contextmanager
def _locked(path: str, *, wait: bool, say=print):
    """Hold an exclusive lock on *path* for the block; *wait* False raises
    BlockingIOError when another process holds it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not wait:
                raise
            say("waiting for another image build on this host to finish")
            fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield f
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def lock_dir_of(life) -> str:
    """The build locks' directory: ``builds/`` beside the VM records."""
    return os.path.join(os.path.dirname(os.path.normpath(life.state_dir)), LOCK_SUBDIR)


def reap_orphans(life, *, lock_dir: str | None = None, say=print) -> list[str]:
    """Stop every build VM no process drives and destroy its disk; the
    sessions reaped. A build's lock file names its VM and disk; one whose
    lock is free has no driver. A build VM with no lock file at all (one
    started before builds held locks) has none either."""
    lock_dir = lock_dir or lock_dir_of(life)
    reaped, known = [], set()
    try:
        names = sorted(n for n in os.listdir(lock_dir) if n.startswith(SESSION_PREFIX) and n.endswith(".lock"))
    except FileNotFoundError:
        names = []
    for name in names:
        path = os.path.join(lock_dir, name)
        session = name[:-len(".lock")]
        known.add(session)
        try:
            with _locked(path, wait=False) as f:
                f.seek(0)
                try:
                    disk_id = json.loads(f.read() or "{}").get("disk_id")
                except ValueError:
                    disk_id = None
                _reap(life, session, disk_id, say)
                os.unlink(path)
                reaped.append(session)
        except BlockingIOError:
            continue                                   # its driver is alive
    for rec in life.records():
        if rec.get("session", "").startswith(SESSION_PREFIX) and rec["session"] not in known:
            _reap(life, rec["session"], rec.get("session_disk_id"), say)
            reaped.append(rec["session"])
    return reaped


def _reap(life, session: str, disk_id: str | None, say) -> None:
    if life.find(session):
        try:
            life.stop(session)
        except HostError as exc:
            say(f"reaping {session}: {exc}")
    if disk_id:
        life.run(["zfs", "destroy", f"{DISK_ROOT}/{disk_id}"], check=False)
    say(f"reaped {session}: no process drove it (its driver died with an update or a restart)")


def _put(links, session: str, path: str, data: bytes) -> None:
    stream = links.stream(session, "files.put", {"path": path, "mode": 0o600, "size": len(data)})
    try:
        stream.send({"data_b64": base64.b64encode(data).decode("ascii")})
        stream.send({"end": True})
        done = stream.recv()
    finally:
        stream.close()
    if not done or not done.get("ok"):
        raise BuildFailed(f"files.put {path}: {(done or {}).get('refusal')} {(done or {}).get('detail', '')}")


def _get(links, session: str, path: str, limit: int) -> bytes:
    stream = links.stream(session, "files.get", {"path": path})
    data = b""
    try:
        if (stream.result.get("size") or 0) > limit:
            raise BuildFailed(f"{path} is larger than {limit} bytes")
        while True:
            rec = stream.recv()
            if rec is None or rec.get("end"):
                break
            data += base64.b64decode(rec.get("data_b64") or "")
            if len(data) > limit:
                raise BuildFailed(f"{path} is larger than {limit} bytes")
    finally:
        stream.close()
    return data


def build(life, recipe: bytes, image_ref: str, *, name: str | None = None, builder: str | None = None,
          links=None, clock=time.monotonic, sleep=time.sleep, say=print, lock_dir: str | None = None) -> dict:
    """Build the golden for *image_ref* from *recipe* (the workspace's
    Dockerfile) in a builder VM, one build at a time on this host. Returns
    ``{golden, image_id}``; raises BuildFailed with the build's last lines."""
    name = name or golden_for_image(image_ref)
    if not name:
        raise BuildFailed(f"no golden name in image reference {image_ref!r}")
    lock_dir = lock_dir or lock_dir_of(life)
    with _locked(os.path.join(lock_dir, "build.lock"), wait=True, say=say):
        session, disk_id = f"{SESSION_PREFIX}{uuid.uuid4().hex[:12]}", str(uuid.uuid4())
        own = os.path.join(lock_dir, f"{session}.lock")
        with _locked(own, wait=False) as f:
            f.write(json.dumps({"session": session, "disk_id": disk_id}))
            f.flush()
            try:
                return _build(life, recipe, image_ref, name, builder, session, disk_id,
                              links, clock, sleep, say)
            finally:
                os.unlink(own)


def _build(life, recipe, image_ref, name, builder, session, disk_id, links, clock, sleep, say) -> dict:
    vol = f"{GOLDEN_ROOT}/{name}"
    builder = builder or newest_builder(life.run)
    links = links or guest_link.GuestLinks(guest_link.VsockConnector(life))
    say(f"building {vol} from {image_ref} in a VM from {builder} ({session})")
    life.start(session=session, golden=builder, vcpu=BUILD_SIZE["vcpu"], mem_mib=BUILD_SIZE["mem_mib"],
               session_gib=GOLDEN_GIB, session_disk_id=disk_id, scratch_gib=SCRATCH_GIB)
    built = None
    try:
        deadline = clock() + 120
        while True:                                   # the guest's hello
            try:
                control = links.control(session)
                break
            except guest_link.GuestRefused:
                if clock() > deadline:
                    raise BuildFailed("the builder VM's guest agent did not answer in 120 s")
                sleep(1)
        try:
            _put(links, session, "/build/recipe.Dockerfile", recipe)
            _put(links, session, "/build/image", image_ref.encode())
        except guest_link.GuestRefused as exc:
            raise BuildFailed(f"the builder's guest agent refused an input: {exc}") from None
        seen = control.order.get("setup.exited", 0)
        # On the guest drive (vmlife.guest_drive), as the builder's agent.
        links.request(session, "setup.run", {"argv": ["/usr/local/lib/fc-guest/fc-build-golden"]})
        deadline = clock() + BUILD_TIMEOUT_S
        while control.order.get("setup.exited", 0) <= seen:
            if control.closed.is_set():
                raise BuildFailed("the builder VM went away during the build")
            if clock() > deadline:
                raise BuildFailed(f"the build did not finish in {BUILD_TIMEOUT_S} s")
            sleep(1)
        exited = control.events["setup.exited"]
        if exited.get("code") != 0:
            raise BuildFailed(f"the build exited {exited.get('code')}", exited.get("log_tail") or "")
        result = json.loads(_get(links, session, "/build/out/result.json", RESULT_MAX))
        image_id = result.get("image_id") if isinstance(result, dict) else None
        if not isinstance(image_id, str) or not image_id.startswith("sha256:"):
            raise BuildFailed(f"result.json names no image id: {result!r}")
        try:
            links.request(session, "shutdown", {"grace_s": 10}, timeout=10)
        except guest_link.GuestRefused:
            pass                                       # the stop below forces it
        built = image_id
    finally:
        links.forget(session)
        try:
            life.stop(session)                         # keeps the output disk
        except HostError as exc:
            say(f"stopping {session}: {exc}")
        if built is None:
            life.run(["zfs", "destroy", f"{DISK_ROOT}/{disk_id}"], check=False)
    return _install(life.run, f"{DISK_ROOT}/{disk_id}", vol, built, say)


def _install(run, new: str, vol: str, image_id: str, say) -> dict:
    """The built disk becomes <vol>@base. An existing golden is replaced only
    when no VM is cloned from it (beside-the-old rebuilds are auto-ioidh)."""
    if run(["zfs", "list", "-H", "-o", "name", f"{vol}@base"], check=False).returncode == 0:
        clones = run(["zfs", "get", "-H", "-o", "value", "clones", f"{vol}@base"]).stdout.strip()
        if clones not in ("", "-"):
            run(["zfs", "destroy", new], check=False)
            raise BuildFailed(f"{vol}@base has clones ({clones}); the new build was discarded")
        run(["zfs", "destroy", "-r", vol])
        say(f"replaced {vol}")
    run(["zfs", "rename", new, vol])
    run(["zfs", "snapshot", f"{vol}@base"])
    run(["zfs", "set", f"autonomy:image-id={image_id}", vol])
    say(f"golden: {vol}@base ({image_id})")
    return {"golden": vol, "image_id": image_id}

