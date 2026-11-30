"""The session's start sequence, driven by the host service on the guest's
hello (design graph://11b8d0f1-4b0 v19 §10.3 "Start sequence"; bead
auto-is2mz, C1's host side):

0. ``folders.mount [{device, path}]``: the VM's read-only shared-folder
   drives, at the paths the create's ``folders`` plan named (auto-xdfmq),
   when it has any;
1. ``files.put`` the launch bundle the create carried to
   ``/workspace/output/.uploads/launch-bundle.tar``;
2. ``bundle.apply {path, sha256}``: the guest checks the hash and untars it;
3. ``setup.run`` with ``launch.json``'s setup (when it names one) and
   ``harness.start`` with its harness, sent together: the harness does not
   wait for setup (R-BGSTART, §5.2), as a container's entrypoint
   backgrounds its setup and execs the harness at once;
both in ``launch.json``'s ``working_dir`` (``cwd``, note v14).

Nothing waits for secrets: Home delivers them on guest.ready in parallel, and
the harness argv's prefix waits for its /run/secrets files exactly as in a
container. A setup that exits non-zero does not fail the session: its
``setup.exited`` reaches Home, which records it as a container's setup
failure is recorded (§7). Progress is the guest's own events. A step that
fails is kept in the session's record (so ``GET /api/session/{s}/vm``
reports FAILED and why, which Home's reconcile reads) and reported as
``vm.state FAILED``, with its phase and reason.

The sequence runs once per boot (P10). Each step is marked in the session's
record with the boot it ran for, so a host service restarted part-way
through resumes after the last step it marked; a step the guest already did
(``setup-running``, ``harness-running``, or a ``harness.started`` the
guest replayed after its hello) is not done again.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import tarfile
import threading

from tools.fleet.hostsvc.guest_link import GuestRefused
from tools.fleet.hostsvc.session_api import RecordUnreadable

logger = logging.getLogger(__name__)

GUEST_BUNDLE = "/workspace/output/.uploads/launch-bundle.tar"
LAUNCH_JSON = ".autonomy/launch.json"
#: Raw bytes per files.put record (the guest's own CHUNK: 64 KiB encoded).
PUT_CHUNK = 48 * 1024
APPLY_TIMEOUT_S = 300.0
#: The stored bundle is not the one the create named: never handed to the guest.
BUNDLE_CORRUPT = "bundle-corrupt-on-host"


def launch_doc(bundle_path: str) -> dict:
    """``launch.json`` out of the launch bundle the dashboard sent."""
    with tarfile.open(bundle_path, mode="r:") as tar:
        member = tar.extractfile(LAUNCH_JSON)
        if member is None:
            raise ValueError(f"{LAUNCH_JSON} is not a file in the bundle")
        doc = json.load(member)
    if not isinstance(doc, dict) or doc.get("v") != 1:
        raise ValueError(f"{LAUNCH_JSON} is not version 1")
    return doc


class StartSequence:
    def __init__(self, service, guests, hub=None, *, guest_bundle: str = GUEST_BUNDLE):
        self.service = service
        self.guests = guests
        self.hub = hub
        self.guest_bundle = guest_bundle
        self.lock = threading.Lock()
        self.running: set[str] = set()
        self.phase: dict[str, str] = {}

    def on_event(self, session: str, name: str, body: dict) -> None:
        """A guest event (GuestLinks' on_event): the hello starts it."""
        if name == "hello":
            threading.Thread(target=self.run, args=(session, body.get("boot_id")),
                             name=f"start-{session}", daemon=True).start()

    def run(self, session: str, boot_id: str | None) -> None:
        with self.lock:
            if session in self.running:
                return
            self.running.add(session)
        try:
            record = self.service.session(session)
            if record is None or record.get("stopped") \
                    or (boot_id and record.get("started_boot_id") == boot_id):
                return
            self._steps(session, boot_id)
            self._mark(session, "started_boot_id", boot_id, clear_failed=True)
        except RecordUnreadable as exc:
            logger.warning("hostsvc start %s: %s", session, exc)   # only this session stops here
        except (GuestRefused, OSError, ValueError, tarfile.TarError) as exc:
            code = getattr(exc, "code", None) or "start-sequence-failed"
            self._failed(session, boot_id, self.phase.get(session, "preparing"),
                         f"{code}: {getattr(exc, 'detail', None) or exc}")
        finally:
            with self.lock:
                self.running.discard(session)

    def _mark(self, session: str, key: str, boot_id, *, clear_failed: bool = False) -> None:
        record = self.service.session(session)
        if record is not None:
            record[key] = boot_id
            if clear_failed:
                record.pop("failed", None)
            self.service.save_session(session, record)

    def _failed(self, session: str, boot_id, phase: str, reason: str) -> None:
        """FAILED, kept in the session's record so /vm reports it (Home's
        reconcile reads it, §10.1), and as vm.state."""
        reason = reason[:1000]
        logger.warning("hostsvc start %s failed at %s: %s", session, phase, reason)
        record = self.service.session(session)
        if record is not None:
            record["failed"] = {"phase": phase, "reason": reason, "boot_id": boot_id}
            self.service.save_session(session, record)
        if self.hub is not None:
            self.hub.vm_state(session, "FAILED", reason=f"{phase}: {reason}"[:300],
                              boot_id=boot_id)

    def _done(self, session: str, key: str, boot_id) -> bool:
        """Whether *key*'s step already ran for this boot (its mark)."""
        return bool(boot_id) and (self.service.session(session) or {}).get(key) == boot_id

    def _steps(self, session: str, boot_id) -> None:
        self.phase[session] = "preparing"
        record = self.service.session(session)
        doc = launch_doc(record["bundle"])
        # The workspace's shared folders first (auto-xdfmq; graph://e76eed17-f80
        # §8.2, S2 "before the harness starts"): before bundle.apply, so a
        # repository cloned from a git-mirror share finds it (auto-ge2s4).
        mounts = self._folder_mounts(session)
        if mounts and not self._done(session, "folders_boot_id", boot_id):
            self.phase[session] = "mounting_folders"
            self.guests.request(session, "folders.mount", {"folders": mounts})
            self._mark(session, "folders_boot_id", boot_id)
        if not self._done(session, "applied_boot_id", boot_id):
            self._put_and_apply(session, record)
            self._mark(session, "applied_boot_id", boot_id)
        if doc.get("archive"):
            # Booted only so a reclaim can export its commits and output
            # through the routes (auto-gpenb): no setup, no harness.
            self.phase[session] = "archive"
            self._mark(session, "archive_boot_id", boot_id)
            logger.info("hostsvc start %s: bundle applied; an archive boot, no harness", session)
            return
        # Both run in launch.json's working_dir (note v14 §10.3), as the
        # container's -w puts them; the harness does not wait for setup.
        cwd = {"cwd": doc["working_dir"]} if doc.get("working_dir") else {}
        setup = doc.get("setup") or {}
        if setup.get("argv") and not self._done(session, "setup_boot_id", boot_id):
            self.phase[session] = "setup_running"
            self._once(session, "setup.run", "setup-running",
                       {"argv": setup["argv"], "env": setup.get("env") or {}, **cwd})
            self._mark(session, "setup_boot_id", boot_id)
        self.phase[session] = "harness_starting"
        control = self.guests.peek(session)
        if control is not None and "harness.started" in control.events:
            return          # replayed after the hello: it started this boot
        harness = doc.get("harness") or {}
        self._once(session, "harness.start", "harness-running",
                   {"argv": harness.get("argv") or [], "env": harness.get("env") or {}, **cwd})
        logger.info("hostsvc start %s: bundle applied, setup %s, harness started",
                    session, "started" if setup.get("argv") else "none")

    def _folder_mounts(self, session: str) -> list[dict]:
        """``[{device, path}]``: the read-only folder drives the VM was
        started with that carry the folder's image (vmlife's drive list, one
        per declared folder), each at the path the dashboard's plan named."""
        vm = next((v for v in self.service.life.status() if v["session"] == session), None)
        if vm is None:
            raise ValueError(f"no VM record for {session}")
        # A placeholder (no image held yet) stays attached and unmounted
        # (§8.2): an empty zvol is not a squashfs.
        # vmlife names a drive by the guest's bare device name (guest_device:
        # "vdd"); the guest mounts what it is given, so the path is /dev/<name>
        # (as folder_writer gives the slot's).
        mounts = [{"device": "/dev/" + f["device"], "path": f["path"]}
                  for f in vm.get("folders", []) if f["image"]]
        # The platform's files, when the launch asked for them (vmlife's
        # platform drive, read-only at its mount, as a container's snapshot).
        if vm.get("platform"):
            mounts.insert(0, {"device": "/dev/" + vm["platform"]["device"],
                              "path": vm["platform"]["path"]})
        return mounts

    def _once(self, session: str, op: str, already: str, body: dict) -> None:
        """*op*, where the guest's *already* refusal means it is done."""
        try:
            self.guests.request(session, op, body)
        except GuestRefused as exc:
            if exc.code != already:
                raise

    def _put_and_apply(self, session: str, record: dict) -> None:
        from tools.fleet.hostsvc.session_api import _file_sha256

        # The file the guest gets is the bundle the create named (auto-q3p11:
        # two uploads of one operation interleaved in one file, and the guest
        # found out only after the copy). A wrong file fails the step here.
        held = _file_sha256(record["bundle"])
        if held != record["bundle_sha256"]:
            raise GuestRefused(BUNDLE_CORRUPT, f"the stored bundle's sha256 is {held}, the "
                               f"create named {record['bundle_sha256']}")
        stream = self.guests.stream(session, "files.put",
                                    {"path": self.guest_bundle, "mode": 0o600,
                                     "size": os.path.getsize(record["bundle"])})
        try:
            with open(record["bundle"], "rb") as f:
                for chunk in iter(lambda: f.read(PUT_CHUNK), b""):
                    stream.send({"data_b64": base64.b64encode(chunk).decode("ascii")})
            stream.send({"end": True})
            done = stream.recv()
        finally:
            stream.close()
        if not done or not done.get("ok"):
            raise GuestRefused(str((done or {}).get("refusal") or "bundle-put-failed"),
                               str((done or {}).get("detail") or ""))
        applied = self.guests.request(session, "bundle.apply",
                                      {"path": self.guest_bundle, "sha256": record["bundle_sha256"]},
                                      timeout=APPLY_TIMEOUT_S)
        # An archive boot's clones the kept disk does not hold (the guest
        # skipped them): the one confirmed "nothing to archive" for a clone,
        # which the host's worktree list reports as such (auto-gpenb).
        absent = sorted(r["mount"] for r in (applied or {}).get("repos") or []
                        if isinstance(r, dict) and r.get("absent") and isinstance(r.get("mount"), str))
        current = self.service.session(session)
        if current is not None and (absent or current.get("archive_absent")):
            self.service.save_session(session, {**current, "archive_absent": absent})
