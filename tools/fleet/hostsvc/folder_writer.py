"""The writer's copy in microVM sessions: the ``WriterCopies`` Firecracker
variant (bead auto-z766l; design graph://e76eed17-f80 §8.1.6, threat T1, T3).

The Docker variant (tools/network/shared_folders/writer.py) mounts an overlay
on the session's working directory. A VM's working copy is instead a ZFS
clone of the folder version's snapshot behind the VM's writable slot drive:

* **create**: ``zfs clone -o volsize=<origin volsize + max(10 GiB, 2 x
  folder_bytes)>`` (sparse) of the version's snapshot, named
  ``data/fc/session/run/<vm>/w-<folder_id>``, with the version's manifest as
  the clone's ``autonomy:base`` property; its device node in the jail and
  ``PATCH /drives/slot`` (microvm.Host.patch_drive); then the guest agent's
  ``slot.mount``: the guest grows the ext4, binds ``current/`` at the working
  path and the clone's ``commit/`` at ``<working path>-commit``. The base
  version's ``base.bundle`` and ``base.json`` are placed there with
  ``files.put`` (the host never mounts the clone, T1). A clone that already
  exists is the copy: create answers with it (the idempotent grant).
* **freeze** / **thaw**: the guest's ``slot.remount`` ro / rw.
* **destroy**: the guest's ``slot.unmount``; only once it answered, the slot
  is PATCHed back to its empty zvol and the clone destroyed. A guest that
  does not unmount keeps the clone attached until the VM stops, and vmlife
  destroys it with the run dataset (T3): a VM is never stopped here.
* **dirty**: the guest's ``slot.dirty`` (release's uncommitted check).
* **mark**: the guest's ``slot.mark`` once a commit landed: the copy is clean
  as of that commit's freeze, so dirty no longer counts what it carried.
* **take**: ``files.get`` of the guest's ``candidate.delta`` into a host file,
  bounded by the clone's size (no honest candidate is larger; not a quota,
  decision 10); the guest's file is read, never parsed here. Every stream
  record waits at most STREAM_RECORD_TIMEOUT_S, and a whole transfer at most
  TRANSFER_BASE_S plus its limit at TRANSFER_MIN_BYTES_PER_S.
"""

from __future__ import annotations

import base64
import io
import json
import tempfile
import time
from pathlib import Path

from tools.fleet.hostsvc import vmlife
from tools.network.shared_folders import candidate as candidate_mod
from tools.network.shared_folders.writer import WriterCopyError

GIB = 1024 ** 3
#: The headroom a writer's clone gets over its origin: max(10 GiB, 2 x
#: folder_bytes) (§8.1.6, P5). Sparse: it costs nothing until written.
HEADROOM_MIN = 10 * GIB
#: The clone's property naming the manifest it was made from (its base).
BASE_PROPERTY = "autonomy:base"
#: Where the guest mounts the slot, and its commit directory on the clone
#: (fc-guest-agent FOLDER_W, COMMIT_ROOT): files.get/put address it here.
GUEST_COMMIT_ROOT = "/run/folder-w/commit"
#: Raw bytes per files.put record (runtime_api's PUT_CHUNK).
PUT_CHUNK = 48 * 1024
#: How long a files.get/files.put stream waits for each record or write
#: before it is refused guest-timeout (guest_link's OP_TIMEOUT_S): a silent
#: guest does not hold a worker thread (graph://11b8d0f1-4b0 §11 P1).
STREAM_RECORD_TIMEOUT_S = 10.0
#: A whole files.get or files.put also has a deadline, scaled to what it may
#: carry: TRANSFER_BASE_S plus its byte limit at TRANSFER_MIN_BYTES_PER_S, a
#: rate far below a local vsock's, so honest transfers never meet it while a
#: guest sending a tiny record just inside each record's deadline cannot hold
#: a worker for ever (graph://11b8d0f1-4b0 §11 P1, T2). A changeable default.
TRANSFER_BASE_S = 30.0
TRANSFER_MIN_BYTES_PER_S = 8_000_000


def transfer_deadline(limit: int, now: float) -> float:
    return now + TRANSFER_BASE_S + int(limit) / TRANSFER_MIN_BYTES_PER_S


def headroom(folder_bytes: int) -> int:
    return max(HEADROOM_MIN, 2 * int(folder_bytes))


def commit_path(working_path: str) -> str:
    """Where the session sees the clone's commit directory (§8.1.6)."""
    return working_path.rstrip("/") + "-commit"


class FirecrackerWriterCopies:
    """Create, freeze, thaw and destroy writers' copies in this host's VMs.

    *life* is vmlife.Lifecycle (the VM's record, its jail through life.fc,
    zfs through life.run); *guests* is guest_link.GuestLinks; *volumes* is
    folder_volumes.FolderVolumes (the folder's volume and snapshots)."""

    def __init__(self, life, guests, volumes, *, clock=time.monotonic):
        self.life = life
        self.guests = guests
        self.volumes = volumes
        self.clock = clock

    def _wait(self, deadline: float) -> float:
        """How long the next stream record may take: the record's deadline,
        within what the transfer's own deadline leaves. GuestRefused
        guest-timeout once that is spent."""
        from tools.fleet.hostsvc.guest_link import GUEST_TIMEOUT, GuestRefused

        left = deadline - self.clock()
        if left <= 0:
            raise GuestRefused(GUEST_TIMEOUT, "the transfer's deadline passed")
        return min(STREAM_RECORD_TIMEOUT_S, left)

    def _patch(self, rec: dict, node: str, dataset: str) -> None:
        """PATCH the slot; a refusal is WriterCopyError, so a route answers it
        as {"error", "detail"} (§8.3)."""
        try:
            self.life.fc.patch_drive(rec["vmid"], "slot", node, dataset=dataset, uid=rec["uid"])
        except vmlife.HostError as exc:
            raise WriterCopyError(f"slot: {exc}") from None

    # ---- names ---------------------------------------------------------------
    def _vm(self, session: str) -> dict:
        rec = self.life.find(session)
        if rec is None:
            raise WriterCopyError(f"no VM for {session} on this host")
        return rec

    @staticmethod
    def clone_name(vmid: str, folder_id: str) -> str:
        return f"{vmlife.RUN_ROOT}/{vmid}/w-{folder_id}"

    def _folder(self, rec: dict, org: str, folder_id: str) -> dict:
        """The VM's mount-plan entry for the folder (vmlife's rec["folders"])."""
        for f in rec.get("folders", []):
            if (f["org"], f["folder_id"]) == (org, folder_id):
                return f
        raise WriterCopyError(f"{rec['session']}'s VM does not mount {org}/{folder_id}")

    def working_path(self, org: str, folder_id: str, session: str) -> str:
        return self._folder(self._vm(session), org, folder_id)["working_path"]

    def _exists(self, dataset: str) -> bool:
        return self.life.run(["zfs", "list", "-H", "-o", "name", dataset], check=False).returncode == 0

    def base(self, org: str, folder_id: str, session: str) -> tuple[bool, str | None]:
        """(whether the session's writer's copy exists, the manifest it was
        made from: None for a folder with no version)."""
        rec = self._vm(session)
        clone = self.clone_name(rec["vmid"], folder_id)
        if not self._exists(clone):
            return False, None
        value = self.life.run(["zfs", "get", "-H", "-o", "value", BASE_PROPERTY, clone]).stdout.strip()
        return True, (None if value in ("", "-", "none") else value)

    def set_base(self, org: str, folder_id: str, session: str, manifest: str | None) -> None:
        """The copy's base moved (a processed commit, §8.4 C7), or moved back
        (that commit abandoned)."""
        clone = self.clone_name(self._vm(session)["vmid"], folder_id)
        self.life.run(["zfs", "set", f"{BASE_PROPERTY}={manifest or '-'}", clone])

    def volsize(self, org: str, folder_id: str, session: str) -> int:
        """The writer's clone's size: no candidate built from it is larger."""
        clone = self.clone_name(self._vm(session)["vmid"], folder_id)
        return int(self.life.run(["zfs", "get", "-H", "-p", "-o", "value", "volsize",
                                  clone]).stdout.strip())

    # ---- the copy's lifecycle ------------------------------------------------
    def create(self, org: str, folder_id: str, session: str, snapshot: str, base: str | None,
               folder_bytes: int) -> str:
        """The session's writer's copy from the version snapshot *snapshot*
        (whose manifest is *base*), mounted at its working path; returns the
        working path. A copy that already exists is answered as it is."""
        rec = self._vm(session)
        f = self._folder(rec, org, folder_id)
        clone = self.clone_name(rec["vmid"], folder_id)
        if not self._exists(clone):
            origin = self.volumes.dataset(org, folder_id)
            volsize = int(self.life.run(["zfs", "get", "-H", "-p", "-o", "value", "volsize",
                                         origin]).stdout.strip()) + headroom(folder_bytes)
            self.life.run(["zfs", "clone", "-o", f"volsize={volsize}",
                           "-o", f"{BASE_PROPERTY}={base or '-'}", snapshot, clone])
            self._patch(rec, f"/w-{folder_id}", clone)
        self._request(session, "slot.mount", {
            # The guest agent mounts the device path as given (fc-guest-agent
            # _device): the slot is the drive after the folders' (vmlife).
            "device": "/dev/" + vmlife.guest_device(5 + len(rec.get("folders", []))),
            "path": f["working_path"], "commit_dir": commit_path(f["working_path"])})
        return f["working_path"]

    def freeze(self, org: str, folder_id: str, session: str) -> None:
        self._request(session, "slot.remount", {"mode": "ro"})

    def thaw(self, org: str, folder_id: str, session: str) -> None:
        self._request(session, "slot.remount", {"mode": "rw"})

    def dirty(self, org: str, folder_id: str, session: str) -> bool:
        return bool(self._request(session, "slot.dirty", {}).get("dirty"))

    def mark(self, org: str, folder_id: str, session: str) -> bool:
        """The commit landed: dirty counts only changes after its freeze.
        False from a guest agent older than slot.mark (its image not yet
        rebuilt): the copy keeps its old mark, as before."""
        from tools.fleet.hostsvc.guest_link import GuestRefused

        try:
            self.guests.request(session, "slot.mark", {})
        except GuestRefused as exc:
            if exc.code != "unknown-op":
                raise WriterCopyError(f"slot.mark: {exc}") from None
            return False
        return True

    def destroy(self, org: str, folder_id: str, session: str) -> bool:
        """Unmount in the guest, swap the slot back to its empty zvol, destroy
        the clone. False, with the clone left attached, when the guest did
        not unmount (T3). Idempotent: no clone is nothing to do."""
        from tools.fleet.hostsvc.guest_link import GuestRefused

        rec = self._vm(session)
        clone = self.clone_name(rec["vmid"], folder_id)
        if not self._exists(clone):
            return True
        try:
            self.guests.request(session, "slot.unmount", {})
        except GuestRefused as exc:
            if exc.code != "slot-not-mounted":
                return False
        self._patch(rec, "/slot", rec["disks"]["slot"])
        self.life.run(vmlife.HOST + ["udevadm", "settle"])
        self.life.run(["zfs", "destroy", clone])
        return True

    # ---- the commit directory, through the guest agent ----------------------
    def place_base(self, org: str, folder_id: str, session: str, indexes, base: str | None,
                   generation: int) -> None:
        """``base.bundle`` (none for a folder with no version) and
        ``base.json`` into the clone's commit directory, as
        candidate.place_base writes them into a container's."""
        if base is not None:
            with tempfile.TemporaryDirectory(dir=indexes.root) as scratch:
                built = Path(scratch) / candidate_mod.BUNDLE_NAME
                indexes.bundle(base, built)
                with open(built, "rb") as source:
                    self._put(session, candidate_mod.BUNDLE_NAME, source, built.stat().st_size)
        body = json.dumps({"manifest": base, "generation": generation}).encode()
        self._put(session, candidate_mod.BASE_NAME, io.BytesIO(body), len(body))

    def take(self, org: str, folder_id: str, session: str, dest: Path) -> Path:
        """The guest's candidate into host-owned *dest*. Refused once it is
        larger than the writer's clone it was built from (no honest candidate
        is: this bounds a hostile guest, it is not a quota; decision 10), or
        when the guest leaves a record unanswered for STREAM_RECORD_TIMEOUT_S."""
        from tools.fleet.hostsvc.guest_link import GUEST_TIMEOUT, GuestRefused

        limit = self.volsize(org, folder_id, session)
        deadline = transfer_deadline(limit, self.clock())
        path = f"{GUEST_COMMIT_ROOT}/{candidate_mod.CANDIDATE_NAME}"
        try:
            stream = self.guests.stream(session, "files.get", {"path": path},
                                        timeout=self._wait(deadline))
        except GuestRefused as exc:
            if exc.code == "not-found":
                raise candidate_mod.CandidateRefused("no_candidate",
                                                     "no candidate was handed over") from None
            raise candidate_mod.CandidateRefused(
                "guest_timeout" if exc.code == GUEST_TIMEOUT else "bad_candidate",
                f"the candidate cannot be read: {exc}") from None
        dest.parent.mkdir(parents=True, exist_ok=True)
        too_large = candidate_mod.CandidateRefused(
            "candidate_too_large", f"the candidate is larger than its writer's copy ({limit} bytes)")
        try:
            if (stream.result.get("size") or 0) > limit:
                raise too_large
            taken = 0
            with open(dest, "wb") as out:
                while True:
                    try:
                        rec = stream.recv(timeout=self._wait(deadline))
                    except GuestRefused as exc:
                        raise candidate_mod.CandidateRefused("guest_timeout", str(exc)) from None
                    if rec is None:
                        raise candidate_mod.CandidateRefused(
                            "bad_candidate", "the candidate stream ended early")
                    if rec.get("end"):
                        break
                    data = base64.b64decode(rec.get("data_b64") or "")
                    taken += len(data)
                    if taken > limit:
                        raise too_large
                    out.write(data)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        finally:
            stream.close()
        return dest

    def _put(self, session: str, name: str, source, size: int) -> None:
        from tools.fleet.hostsvc.guest_link import GuestRefused

        deadline = transfer_deadline(size, self.clock())
        try:
            stream = self.guests.stream(session, "files.put", {
                "path": f"{GUEST_COMMIT_ROOT}/{name}", "mode": 0o644, "size": size},
                timeout=self._wait(deadline))
            try:
                for chunk in iter(lambda: source.read(PUT_CHUNK), b""):
                    stream.send({"data_b64": base64.b64encode(chunk).decode("ascii")},
                                timeout=self._wait(deadline))
                stream.send({"end": True}, timeout=self._wait(deadline))
                done = stream.recv(timeout=self._wait(deadline))
            finally:
                stream.close()
        except GuestRefused as exc:
            raise WriterCopyError(f"placing {name}: {exc}") from None
        if not done or not done.get("ok"):
            raise WriterCopyError(f"placing {name}: {(done or {}).get('refusal')} "
                                  f"{(done or {}).get('detail', '')}")

    def _request(self, session: str, op: str, body: dict) -> dict:
        from tools.fleet.hostsvc.guest_link import GuestRefused

        try:
            return self.guests.request(session, op, body)
        except GuestRefused as exc:
            raise WriterCopyError(f"{op}: {exc}") from None


#: The version tag of a folder with no generation yet (a head row of null):
#: its empty volume is snapshotted under this, so a VM can make the folder's
#: first commit as a container can (parity, E5; kp5u3's grant {head: null}).
NO_VERSION = "0" * 64

__all__ = ["FirecrackerWriterCopies", "NO_VERSION", "commit_path", "headroom"]
