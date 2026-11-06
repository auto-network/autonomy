"""The session's start sequence, driven by the host service on the guest's
hello (design graph://11b8d0f1-4b0 v13 §10.3 "Start sequence"; bead
auto-is2mz, C1's host side):

1. ``files.put`` the launch bundle the create carried to
   ``/workspace/output/.uploads/launch-bundle.tar``;
2. ``bundle.apply {path, sha256}``: the guest checks the hash and untars it;
3. ``setup.run`` with ``launch.json``'s setup (when it names one), and
   its ``setup.exited``: the harness starts only when setup exits 0 (§5.2);
4. ``harness.start`` with ``launch.json``'s harness;
both in ``launch.json``'s ``working_dir`` (``cwd``, note v14).

Nothing waits for secrets: Home delivers them on guest.ready in parallel, and
the harness argv's prefix waits for its /run/secrets files exactly as in a
container. Progress is the guest's own events (setup.exited,
harness.started). A step that fails is kept in the session's record (so
``GET /api/session/{s}/vm`` reports FAILED and why, which Home's reconcile
reads) and reported as ``vm.state FAILED``, with its phase and reason. The sequence runs once per boot: a control connection
that reconnects to the same boot (same boot_id) does not start it again.
"""

from __future__ import annotations

import base64
import json
import logging
import tarfile
import threading
import time

from tools.fleet.hostsvc.guest_link import GuestRefused

logger = logging.getLogger(__name__)

GUEST_BUNDLE = "/workspace/output/.uploads/launch-bundle.tar"
LAUNCH_JSON = ".autonomy/launch.json"
#: Raw bytes per files.put record (the guest's own CHUNK: 64 KiB encoded).
PUT_CHUNK = 48 * 1024
APPLY_TIMEOUT_S = 300.0
#: How often the wait for setup.exited looks again.
SETUP_POLL_S = 0.2


class StepFailed(Exception):
    """A step of the sequence failed: *phase* (§5.2) and a typed reason."""

    def __init__(self, phase: str, code: str, detail: str):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.phase, self.code, self.detail = phase, code, detail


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
            if record is None or (boot_id and record.get("started_boot_id") == boot_id):
                return
            self._steps(session, record)
            record = self.service.session(session)
            if record is not None:
                record["started_boot_id"] = boot_id
                record.pop("failed", None)
                self.service.save_session(session, record)
        except StepFailed as exc:
            self._failed(session, boot_id, exc.phase, str(exc))
        except (GuestRefused, OSError, ValueError, tarfile.TarError) as exc:
            code = getattr(exc, "code", None) or "start-sequence-failed"
            self._failed(session, boot_id, self.phase.get(session, "preparing"),
                         f"{code}: {getattr(exc, 'detail', None) or exc}")
        finally:
            with self.lock:
                self.running.discard(session)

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

    def _steps(self, session: str, record: dict) -> None:
        self.phase[session] = "preparing"
        doc = launch_doc(record["bundle"])
        stream = self.guests.stream(session, "files.put",
                                    {"path": self.guest_bundle, "mode": 0o600})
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
        self.guests.request(session, "bundle.apply",
                            {"path": self.guest_bundle, "sha256": record["bundle_sha256"]},
                            timeout=APPLY_TIMEOUT_S)
        # Both run in launch.json's working_dir (note v14 §10.3), as the
        # container's -w puts them.
        cwd = {"cwd": doc["working_dir"]} if doc.get("working_dir") else {}
        setup = doc.get("setup") or {}
        if setup.get("argv"):
            # The harness starts only after setup exits 0 (§5.2); a non-zero
            # exit fails the launch at setup_running with the log tail (§7).
            self.phase[session] = "setup_running"
            control = self.guests.control(session)
            seen = control.order.get("setup.exited", 0)
            self.guests.request(session, "setup.run",
                                {"argv": setup["argv"], "env": setup.get("env") or {}, **cwd})
            while control.order.get("setup.exited", 0) <= seen:
                if control.closed.is_set():
                    raise GuestRefused("guest-unreachable", "the guest went away during setup")
                time.sleep(SETUP_POLL_S)
            exited = control.events["setup.exited"]
            if exited.get("code") != 0:
                tail = exited.get("log_tail") or ""
                raise StepFailed("setup_running", "setup-failed",
                                 f"setup exited {exited.get('code')}"
                                 + (f": {tail[-1000:]}" if tail else ""))
        self.phase[session] = "harness_starting"
        harness = doc.get("harness") or {}
        self.guests.request(session, "harness.start",
                            {"argv": harness.get("argv") or [], "env": harness.get("env") or {},
                             **cwd})
        logger.info("hostsvc start %s: bundle applied, setup %s, harness started",
                    session, "run" if setup.get("argv") else "none")

