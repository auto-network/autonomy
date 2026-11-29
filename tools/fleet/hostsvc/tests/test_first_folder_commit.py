"""A folder's first commit from a VM session, from the true starting state
(the standing gate for this path; SJC-3, 2026-11-29).

Every earlier test of this path started from a state a real host never
starts from: an organization already synced, a folder already committed, a
copy already holding current/. Here nothing is pre-seeded on the host:

1. the member's store holds the folder row (no head); the host's store is
   empty and is filled only by fleet sync from the member, two real
   schedulers over a real listener;
2. the host keeps the folder (its real fleet runtime: kept(), FolderVolumes)
   and its real folder service runs;
3. VM session 1 acquires through the member's real lease host, which calls
   the host's real folder routes through its real session app and route
   layer (remote_api.dispatch); it writes a file and commits; the member
   writes the head, which syncs to the host, whose copy reaches it;
4. VM session 2 acquires at that head, and its writer's copy holds the file.

Stood in, because a test process has none of them, and covered by the real
SJC-3 run against a throwaway organization: ZFS and mount (FolderVolumes over
directories), Firecracker and the guest's mount of its writer's copy (a
directory, test_folder_routes.GuestCopy, running the real candidate build),
and the org admission (the member's projection choice forced to HOST; the
fold's choice is test_host_projection's). The folder service's transfer has
no holders to ask: the host is the folder's only copy, as on a first commit.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from pathlib import Path

import pytest

from tools.network import folderkit

try:
    folderkit.desync_path()
except folderkit.DesyncError as exc:      # pragma: no cover - the image carries desync
    pytest.skip(f"desync unavailable: {exc}", allow_module_level=True)

from tools.dashboard import remote_api
from tools.dashboard.shared_folder_host import LeaseHost
from tools.dashboard.shared_folder_remote import _METHODS, reply
from tools.dashboard.tests.test_shared_folder_host import FakeApprovals, Rows
from tools.fleet.hostsvc import fleet_runtime, folder_routes, session_api
from tools.fleet.hostsvc.fleet_runtime import _Disabled, _Suspensions
from tools.fleet.hostsvc.folder_volumes import FolderVolumes
from tools.fleet.hostsvc.tests import test_session_api as tsa
from tools.fleet.hostsvc.tests.test_fleet_runtime import _DirZfs
from tools.fleet.hostsvc.tests.test_folder_routes import GuestCopy, NoHolders
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import validate_payload
from tools.graph.schemas.shared_folder import SHARED_FOLDER_HEAD_SET_ID, SHARED_FOLDER_SET_ID
from tools.network import fleet_sync_scheduler as fss
from tools.network.fleet_roster import enroll
from tools.network.fleet_sync.projection import Projection
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.shared_folders import arrival
from tools.network.shared_folders import state as st
from tools.network.shared_folders.lease import LeaseStore
from tools.network.shared_folders.service import FolderService

GENESIS = tsa.ORG
FID = "f" + "3" * 15
MOUNT = {"container_path": "/shared/workbench", "kind": "dir", "mode": "rw",
         "shared_folder": FID}
VM1, VM2 = tsa.SESSION, "auto-1106-230001"


class _Transfer(NoHolders):
    def install(self, answer):
        pass


class _Copies:
    """The writer's copy of each VM session: a GuestCopy each, cloned from
    what the host's copy holds when the session is granted."""

    def __init__(self, tmp: Path, fdir: st.FolderDir):
        self.tmp, self.fdir, self.by_session = tmp, fdir, {}

    def of(self, session: str) -> GuestCopy:
        if session not in self.by_session:
            self.by_session[session] = GuestCopy(self.tmp / session, self.fdir)
            (self.tmp / session).mkdir(parents=True, exist_ok=True)
        return self.by_session[session]

    def __getattr__(self, verb):
        def call(org, folder_id, session, *args):
            return getattr(self.of(session), verb)(org, folder_id, session, *args)
        return call


class _Routed:
    """The member's HostCalls, through the host's real session app and its
    remote_api route layer instead of the org channel."""

    def __init__(self, app):
        self.app, self.calls = app, []

    async def call(self, host, session, org, folder_id, verb, body=None):
        self.calls.append((session, verb))
        method = _METHODS.get(verb, "POST")
        payload = {"method": method, "path": f"/api/session/{session}/folder/{org}/{folder_id}/{verb}",
                   "query": "", "headers": {"content-type": "application/json"}}

        async def chunks():
            yield json.dumps(body or {}).encode()

        answer = await remote_api.dispatch(self.app, payload, tsa._caller(),
                                           chunks() if method == "POST" else None)
        if isinstance(answer, dict):
            return reply(None, None, answer)
        messages = [m async for m in answer]
        return reply(json.loads(messages[0])["result"]["status"], json.loads(b"".join(messages[1:])))


def _prepare(path: Path, machine: KeyPair) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = GraphDB(path)
    try:
        db.activate_fleet_sync_writers(machine.public_hex)
    finally:
        db.close()


def _upsert(path: Path, set_id: str, key: str, payload: dict) -> None:
    """A Settings write on the member's store (what ops.upsert_by_key does
    there), captured by its fleet writers so sync carries it."""
    db = GraphDB(path)
    try:
        with db.conn:
            if db.conn.execute("SELECT 1 FROM settings WHERE set_id=? AND key=?",
                               (set_id, key)).fetchone():
                db.conn.execute("UPDATE settings SET payload=? WHERE set_id=? AND key=?",
                                (json.dumps(payload), set_id, key))
            else:
                db.conn.execute(
                    "INSERT INTO settings(id,set_id,schema_revision,key,payload) VALUES(?,?,1,?,?)",
                    (str(uuid.uuid4()), set_id, key, json.dumps(payload)))
    finally:
        db.close()


def _read(path: Path, set_id: str, key: str) -> dict | None:
    with sqlite3.connect(path) as conn:
        row = conn.execute("SELECT payload FROM settings WHERE set_id=? AND key=?",
                           (set_id, key)).fetchone()
    return json.loads(row[0]) if row else None


async def _until(predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return predicate()


def _keys():
    now = int(time.time())
    cert = issue_cert(tsa.PERSONA_KEY, tsa.SERVING_KEY.public_hex, scope=("fleet:sync",),
                      org=GENESIS, subject=Subject("persona", tsa.PERSONA_KEY.public_hex),
                      not_before=now - 60, not_after=now + 7 * 86_400)
    return tsa.SERVING_KEY, cert


def test_a_vm_makes_a_new_folders_first_commit_and_another_vm_sees_it(tmp_path, monkeypatch):
    orgs = tmp_path / "host" / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.setattr(fss.FleetSyncScheduler, "_projection_for",
                        lambda self, follow, org, peer: Projection.HOST)
    root, member_key, host_key = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    member_db, host_db = tmp_path / "member" / f"{GENESIS}.db", orgs / f"{GENESIS}.db"
    _prepare(member_db, member_key)
    _prepare(host_db, host_key)               # a fresh join: the host's store holds nothing
    # The member founds the folder: its row, and no head.
    _upsert(member_db, SHARED_FOLDER_SET_ID, FID, {"name": "workbench"})

    # The host: its fleet runtime (kept(), FolderVolumes), its folder routes
    # and its session app, two VM sessions created through it.
    folders_root = tmp_path / "host" / "folders"
    runtime = fleet_runtime.HostFleetRuntime(
        type("Serving", (), {"served": {GENESIS: object()}})(), type("Id", (), {"machine_id": "cd" * 32})(),
        orgs_dir=str(orgs), folders_root=str(folders_root),
        volumes=FolderVolumes(folders_root, run=_DirZfs()))
    host_fdir = st.FolderDir(folders_root / GENESIS / FID)
    copies = _Copies(tmp_path / "guests", host_fdir)
    service = None
    host_folders = folder_routes.HostFolders(writers=copies, folder_service=lambda: service,
                                             volumes=runtime.volumes, root=folders_root)
    sessions = session_api.SessionService(tsa.FakeLife(), host_machine_pub=tsa.HOST,
                                          state_dir=str(tmp_path / "svc"),
                                          capacity=tsa.capacity_for(tmp_path))
    app = session_api.make_app(sessions, folders=host_folders)
    keys = _keys()
    for session, disk in ((VM1, tsa.DISK), (VM2, {**tsa.DISK, "session_disk_id": str(uuid.uuid4())})):
        assert tsa._create(app, tsa._launch(tsa._grant(keys, session=session, disk=disk)))[0] == 202

    # The member's lease host for its VM sessions, its heads in its store.
    rows, approvals, routed = Rows(), FakeApprovals(), _Routed(app)
    lease_host = LeaseHost(
        lease_store=lambda org: LeaseStore(org, read_key=rows.read_key, upsert=rows.upsert,
                                           remove=rows.remove),
        machine=lambda: member_key.public_hex, persona=lambda org: tsa.PERSONA,
        alive=lambda s: False, workspace_of=lambda s: "autonomy-developer",
        declared_mount=lambda org, f, ws: MOUNT if f == FID else None,
        has_copy=lambda org, f: False,
        read_head=lambda org, f: _read(member_db, SHARED_FOLDER_HEAD_SET_ID, f),
        write_head=lambda org, f, payload: (validate_payload(SHARED_FOLDER_HEAD_SET_ID, 1, payload),
                                            _upsert(member_db, SHARED_FOLDER_HEAD_SET_ID, f, payload)),
        approvals=lambda: approvals, root=tmp_path / "member" / "folders", settle_s=0,
        sync_wait_s=20, host_retry_s=0.1,
        runtime_host=lambda s: tsa.HOST, vm_live=lambda s: s in (VM1, VM2), host_calls=routed,
        lease_rows=lambda org: [(k, v["payload"]) for k, v in rows.rows.items()],
    )
    entries = [enroll(root, machine_pub=member_key.public_hex),
               enroll(root, machine_pub=host_key.public_hex)]

    async def scenario():
        nonlocal service
        fss.set_settings_materialization_hook(
            lambda addresses, gap=False: arrival.on_settings_materialized(addresses, gap))
        member = fss.FleetSyncScheduler(fss.FleetSyncRuntimeConfig(
            machine_key=member_key, personal_root_pub=root.public_hex, roster_entries=lambda: entries,
            peer_addresses=lambda: {}, personal_db_path=member_db, poll_interval=0.05,
            min_backoff=0.01, max_backoff=0.05, listen_host="127.0.0.1", listen_port=0))
        await member.start()
        puller = fss.FleetSyncScheduler(fss.FleetSyncRuntimeConfig(
            machine_key=host_key, personal_root_pub=root.public_hex, roster_entries=lambda: entries,
            peer_addresses=lambda: {member_key.public_hex: [f"ws://127.0.0.1:{member.port}"]},
            personal_db_path=host_db, poll_interval=0.05, min_backoff=0.01, max_backoff=0.05))
        await puller.start()
        service = FolderService(
            transfer=_Transfer(), kept=runtime.kept, root=folders_root, machine="host",
            suspensions=_Suspensions(), disabled=_Disabled())
        service.start()
        try:
            # 1. The host joins from nothing: the folder row arrives by sync.
            assert await _until(lambda: _read(host_db, SHARED_FOLDER_SET_ID, FID) is not None)
            # ... and the host's folder service keeps it: its volume is made
            # and mounted (lost+found, as a fresh ext4 holds). True on master
            # too; what master lacks is the copy the next step asks for.
            assert await _until(lambda: (host_fdir.root / "lost+found").is_dir())
            # 2-3. VM session 1: the first acquire, a file, the first commit.
            held = await lease_host.acquire(GENESIS, FID, VM1, wait_s=20)
            assert held["state"] == "held", held
            assert routed.calls[:2] == [(VM1, "copy"), (VM1, "grant")]
            await lease_host.begin(GENESIS, FID, VM1)
            guest1 = copies.of(VM1)
            (guest1.current / "first.txt").write_text("the first file\n")
            guest1.build()
            prepared = await lease_host.prepare(GENESIS, FID, VM1)
            assert prepared["changed_files"] == 1 and not prepared["approval_required"], prepared
            done = await lease_host.confirm(GENESIS, FID, VM1, prepared["commit_id"])
            assert (done["state"], done["generation"]) == ("committed", 1), done
            head = _read(member_db, SHARED_FOLDER_HEAD_SET_ID, FID)
            assert head["generation"] == 1
            await lease_host.release(GENESIS, FID, VM1)
            # The head syncs to the host, whose copy reaches it.
            assert await _until(lambda: (host_fdir.read_state() or st.LocalState(0, None, 0, False))
                                .manifest_sha256 == head["manifest_sha256"])
            assert (host_fdir.current / "first.txt").read_text() == "the first file\n"
            # 4. VM session 2 is granted at that head, its copy holding the file.
            held = await lease_host.acquire(GENESIS, FID, VM2, wait_s=20)
            assert (held["state"], held["base_generation"]) == ("held", 1), held
            assert (copies.of(VM2).current / "first.txt").read_text() == "the first file\n"
        finally:
            await service.stop()
            await puller.stop()
            await member.stop()
            fss.set_settings_materialization_hook(None)

    asyncio.run(scenario())
