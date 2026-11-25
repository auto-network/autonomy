"""The host service's fleet sync and folder service (auto-grlu2; design
graph://e76eed17-f80 §8.1.1, §8.1.2): the dashboard's scheduler, transfer and
folder service with a host runtime -- organization stores named by genesis
id, no personal scope, no listener, the host's own scheduler holder, and
fleet-directed-stream/1 on its connectors."""

from __future__ import annotations

import asyncio
import json
import re
import socket
import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.fleet.hostsvc import fleet_runtime, org_serving
from tools.fleet.hostsvc.tests.test_org_serving import (  # noqa: F401 (fixtures)
    _host_app,
    organization,
    two_hosts,
)
from tools.network import fleet_transfer
from tools.network.relaykit.fleet_stream_wire import CAP_FLEET_DIRECTED_STREAM

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def host(organization, tmp_path, monkeypatch):  # noqa: F811
    """A joined host's serving and fleet runtime, with the host's directories
    under tmp_path and AUTONOMY_ORGS_DIR set as the image sets it."""
    _registry, genesis, _home_id, host_id, _tmp = organization
    orgs_dir = tmp_path / "fleet" / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    serving = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                         orgs_dir=str(tmp_path / "host" / "orgs"))
    serving.load()
    fleet = fleet_runtime.HostFleetRuntime(
        serving, host_id, orgs_dir=str(orgs_dir),
        transfer_root=str(tmp_path / "transfer" / "objects"),
        folders_root=str(tmp_path / "folders"))
    serving.fleet = fleet
    yield fleet, serving, genesis
    fleet_transfer.install_holder(None)


def _insert(path: Path, set_id: str, key: str, payload: dict) -> None:
    db = sqlite3.connect(path)
    db.execute("INSERT INTO settings (id, set_id, schema_revision, key, payload, created_at, "
               "updated_at) VALUES (?, ?, 1, ?, ?, '2026-11-25', '2026-11-25')",
               (str(uuid.uuid4()), set_id, key, json.dumps(payload)))
    db.commit()
    db.close()


def test_the_store_is_the_organizations_graph_database_named_by_its_genesis(host):
    fleet, serving, genesis = host
    path = fleet.ensure_store(genesis)
    assert path == fleet.orgs_dir / f"{genesis}.db"
    db = sqlite3.connect(path)
    (org_id,) = db.execute("SELECT id FROM orgs").fetchone()
    assert org_id == serving.served[genesis].record["stable_id"]
    assert fleet.sync_scopes() == {genesis: path}


def test_the_folder_service_reads_heads_and_folders_from_that_store(host):
    """read_set and keep.org_folders, unchanged, resolve the genesis-named
    store through AUTONOMY_ORGS_DIR (§8.1.2: read_head from the org
    database; kept = every folder of every served organization)."""
    from tools.graph.schemas.shared_folder import SHARED_FOLDER_HEAD_SET_ID, SHARED_FOLDER_SET_ID
    from tools.network.shared_folders import service

    fleet, _serving, genesis = host
    path = fleet.ensure_store(genesis)
    folder = "f" + "0" * 15
    _insert(path, SHARED_FOLDER_SET_ID, folder, {"name": "repo"})
    _insert(path, SHARED_FOLDER_HEAD_SET_ID, folder, {"generation": 3})
    assert service._read_head_row(genesis, folder) == {"generation": 3}
    assert fleet_runtime._org_folders([genesis]) == {(genesis, folder)}


def test_the_runtime_config_has_no_personal_scope_and_no_listener(host):
    fleet, serving, genesis = host
    fleet.ensure_store(genesis)
    serving.arm(serving.served[genesis])
    config = fleet.config()
    assert (config.personal_root_pub, config.machine_key, config.roster_entries,
            config.peer_addresses, config.personal_db_path) == (None,) * 5
    assert config.direct_listener is False and config.serves_org_pulls is False
    assert set(config.org_channels()) == {genesis}
    assert config.org_channels()[genesis].org == genesis
    from tools.network.fleet_sync_scheduler import FleetSyncScheduler

    scheduler = FleetSyncScheduler(config)
    assert scheduler.store is None
    assert scheduler._scope_paths() == {genesis: fleet.store_path(genesis)}
    assert scheduler.port is None


def test_the_scheduler_starts_and_stops_without_binding_a_port(host, monkeypatch):
    """auto-yhsbs.3: the host service binds no listener."""
    fleet, serving, genesis = host
    listened = []
    real_listen = socket.socket.listen
    monkeypatch.setattr(socket.socket, "listen",
                        lambda self, *a: (listened.append(self.family), real_listen(self, *a))[1])

    async def scenario():
        await fleet.start()
        assert fleet.scheduler.running
        assert fleet_transfer._scheduler() is fleet.scheduler
        await fleet.stop()

    asyncio.run(scenario())
    assert [f for f in listened if f in (socket.AF_INET, socket.AF_INET6)] == []


def test_fleet_transfer_reads_the_installed_holder_and_falls_back_to_the_dashboard():
    from tools.network.fleet_sync_scheduler import dashboard_fleet_sync_service

    class Holder:
        scheduler = object()

    fleet_transfer.install_holder(Holder())
    try:
        assert fleet_transfer._scheduler() is Holder.scheduler
    finally:
        fleet_transfer.install_holder(None)
    assert dashboard_fleet_sync_service.scheduler is None
    with pytest.raises(fleet_transfer.TransferUnavailable):
        fleet_transfer._scheduler()


def test_the_folder_service_is_the_hosts(host):
    fleet, _serving, _genesis = host

    async def scenario():
        await fleet.start()
        try:
            service = fleet.folders
            assert service.machine == fleet.identity.machine_id
            assert service.root == fleet.folders_root
            assert service.suspensions.read("o", "f") is None
            assert service.disabled.is_disabled("o", "f") is False
            assert isinstance(fleet_transfer.transfer, fleet_transfer.FleetTransfer)
            assert fleet_transfer.transfer.registry.root == fleet.transfer_root
        finally:
            await fleet.stop()

    asyncio.run(scenario())


def test_connectors_offer_fleet_directed_streams_served_by_the_hosts_scheduler(host):
    fleet, serving, genesis = host
    made = []

    class Connector:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs
            made.append(self)

    serving._connector_factory = Connector
    org = serving.served[genesis]
    serving.arm(org)
    serving.connector_for(org)
    (connector,) = made
    assert CAP_FLEET_DIRECTED_STREAM in connector.kwargs["caps"]

    class Endpoint:
        ready = asyncio.Event()
        closed = asyncio.Event()

    # No scheduler yet: the offer is refused, as an unarmed dashboard refuses.
    assert asyncio.run(connector.kwargs["fleet_stream_offer"](Endpoint())) is False


def test_relay_pull_control_runs_on_the_organizations_connector(host, monkeypatch):
    """The dashboard's relay pull delegate, given the host's control, starts
    the pull on that organization's connector in this process and polls it."""
    from tools.network import fleet_relay_carrier

    fleet, serving, genesis = host
    org = serving.served[genesis]
    org.connector = object()
    calls = []

    async def start(connector, runtime, **kwargs):
        calls.append((connector, runtime, kwargs))
        return {"ok": True, "operation_id": kwargs["operation_id"], "state": "running"}

    monkeypatch.setattr(fleet_relay_carrier, "start_relay_pull", start)
    monkeypatch.setattr(fleet_relay_carrier, "relay_pull_status",
                        lambda op: {"ok": True, "state": "done", "scope": genesis,
                                    "slot_source": "caller"})
    async def scenario():
        fleet._loop = asyncio.get_running_loop()
        delegate = fleet_relay_carrier.relay_pull_delegate(fleet.control, poll_interval=0.01)
        return await delegate(peer_machine_pub="ab" * 32, scope=genesis,
                              operation_id="op-1", org=genesis, slot=("cd" * 32, "ef" * 32))

    out = asyncio.run(scenario())
    assert out == {"outcome": "ok", "channel": "relay", "slot_source": "caller"}
    ((connector, runtime, kwargs),) = calls
    assert connector is org.connector and runtime is fleet
    assert kwargs["org_scope"] == genesis and kwargs["persona_pub"] == "cd" * 32


def test_the_image_roots_the_graph_orgs_dir_at_the_fleet_store():
    dockerfile = (ROOT / "tools/fleet/hostsvc/Dockerfile").read_text()
    assert re.search(rf"^ENV AUTONOMY_ORGS_DIR={re.escape(fleet_runtime.FLEET_ORGS_DIR)}$",
                     dockerfile, re.M)


def test_another_host_is_never_an_org_sync_peer(two_hosts, tmp_path, monkeypatch):  # noqa: F811
    """SJC-3 picked SJC-4's host as a sync peer (destination-capability-not-
    negotiated). Organization sync never pulls from a host (auto-xaegu): the
    host's runtime gives the scheduler its host check, so discovery's
    _co_member excludes Host-role machines exactly as on a dashboard, while
    folder transfer still records them as holders (_org_host_locators)."""
    import dataclasses

    from tools.network.fleet_sync_scheduler import FleetSyncScheduler

    _registry, genesis, home_id, host_id, _tmp, _org, host2_id = two_hosts
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "fleet" / "orgs"))
    serving = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                         orgs_dir=str(tmp_path / "host" / "orgs"))
    serving.load()
    serving.arm(serving.served[genesis])
    fleet = fleet_runtime.HostFleetRuntime(serving, host_id,
                                           orgs_dir=str(tmp_path / "fleet" / "orgs"))
    fleet.ensure_store(genesis)
    home, host2 = home_id.persona(genesis).public_hex, host2_id.persona(genesis).public_hex
    assert fleet.is_host(genesis, host2) and fleet.is_host(genesis, host_id.persona(genesis).public_hex)
    assert not fleet.is_host(genesis, home)

    slots = {genesis: [{"persona_pub": home, "machine": "aa" * 32},
                       {"persona_pub": host2, "machine": "bb" * 32}]}
    config = dataclasses.replace(fleet.config(), org_relay_slots=lambda: slots)
    scheduler = FleetSyncScheduler(config)
    channel = config.org_channels()[genesis]
    assert scheduler._co_member(channel, home) and not scheduler._co_member(channel, host2)
    scheduler._org_peer_candidates(config.org_channels())
    assert set(scheduler._org_relay_locators[genesis]) == {"aa" * 32}
    assert set(scheduler._org_host_locators[genesis]) == {"bb" * 32}


def test_each_organizations_store_has_its_own_writer_identity_across_restarts(tmp_path,
                                                                              monkeypatch):
    """graph://d8214670-eb6 T2, R-UNLINK (Q4: 0 keys shared): a host's
    organizations cannot link it, so each organization's fleet store is written
    under that organization's serving key, never one key for all, and each
    stays writable after a restart (the key derives from the persistent seed)."""
    from types import SimpleNamespace

    from tools.fleet.hostsvc import identity
    from tools.network.fleet_sync_scheduler import FleetSyncScheduler

    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "fleet" / "orgs"))
    orgs = ["1" * 64, "2" * 64]
    serving = SimpleNamespace(
        served={g: SimpleNamespace(record={"stable_id": str(uuid.uuid4())}) for g in orgs},
        runtime=SimpleNamespace(channels={}), load=lambda: list(orgs))

    def started(host_identity):
        fleet = fleet_runtime.HostFleetRuntime(serving, host_identity,
                                               orgs_dir=str(tmp_path / "fleet" / "orgs"))
        scheduler = FleetSyncScheduler(fleet.config())
        for genesis in orgs:
            fleet.ensure_store(genesis)
            scheduler._store_for(genesis)               # activates, or re-opens
        return fleet

    host_id = identity.ensure(str(tmp_path / "identity"))
    fleet = started(host_id)

    def writer(genesis):
        db = sqlite3.connect(fleet.store_path(genesis))
        try:
            return db.execute("SELECT origin_incarnation FROM fleet_sync_state").fetchone()[0]
        finally:
            db.close()

    writers = {g: writer(g) for g in orgs}
    assert writers == {g: host_id.serving(g).public_hex for g in orgs}
    assert len(set(writers.values())) == 2
    restarted = started(identity.ensure(str(tmp_path / "identity")))   # no IntegrityError
    assert {g: writer(g) for g in orgs} == writers
    # ...and the restarted scheduler writes: each store's machine write floor
    # is signed by that organization's serving key.
    from tools.network.fleet_sync.write_floors import machine_write_floor_records

    FleetSyncScheduler(restarted.config())._seal_write_floors(set())
    for genesis in orgs:
        db = sqlite3.connect(fleet.store_path(genesis))
        try:
            floors = machine_write_floor_records(db)
        finally:
            db.close()
        assert set(floors) == {writers[genesis]}
        assert floors[writers[genesis]]["signer"] == host_id.serving(genesis).public_hex


def test_folder_transfer_finds_the_relay_member_on_the_loop_without_blocking(
        host, organization, monkeypatch):  # noqa: F811
    """SJC-3: fleet_transfer._machines runs on the event loop (the folder
    service's ask), and the host's relay_slots waited there for a read the
    blocked loop could never run: 30 s per call, then no slots, so every pull
    ended "no_holders 0 machine(s) answered". On the loop, relay_slots answers
    from the read the scheduler's discovery last made (the dashboard
    provider's cache), and never blocks."""
    import time

    from tools.network import fleet_relay_carrier
    from tools.network.fleet_sync_scheduler import FleetSyncScheduler

    fleet, serving, genesis = host
    _registry, _genesis, home_id, _host_id, _tmp = organization
    member = home_id.persona(genesis).public_hex
    slot = {"persona_pub": member, "machine": "ab" * 32, "caps": []}
    org = serving.served[genesis]
    serving.arm(org)
    fleet.ensure_store(genesis)

    class Connector:
        connected = asyncio.Event()

    Connector.connected.set()
    org.connector = Connector()
    reads = []

    async def list_slots(connector, timeout=10.0):
        reads.append(connector)
        return [slot]

    monkeypatch.setattr(fleet_relay_carrier, "list_org_slots", list_slots)

    async def scenario():
        fleet._loop = asyncio.get_running_loop()
        scheduler = FleetSyncScheduler(fleet.config())
        # Cold cache, on the loop: answered at once with nothing, no deadlock.
        started = time.monotonic()
        assert fleet_transfer._machines(genesis, scheduler) == []
        assert time.monotonic() - started < 1.0 and reads == []
        # The scheduler's discovery reads from its worker thread...
        await asyncio.to_thread(fleet.relay_slots)
        assert len(reads) == 1
        # ...and the folder service's ask, on the loop, finds that member.
        started = time.monotonic()
        machines = fleet_transfer._machines(genesis, scheduler)
        assert time.monotonic() - started < 1.0
        assert [m for m, _auth, addresses, channel in machines] == ["ab" * 32]
        assert len(reads) == 1                       # answered from the cache

    asyncio.run(scenario())


# ---- the org-only scheduler (graph://d8214670-eb6 Q3) ----------------------


def test_an_org_only_config_names_no_personal_identity():
    """personal_root_pub None is org-only, and then the rest of the personal
    identity must be absent, each org scope needs its writer key, and there is
    no listener."""
    from tools.network.fleet_sync_scheduler import FleetSyncRuntimeConfig, FleetSyncScheduler
    from tools.network.idkit import KeyPair

    writer = lambda scope: KeyPair.generate()  # noqa: E731
    FleetSyncScheduler(FleetSyncRuntimeConfig(scope_writer_key=writer, direct_listener=False))
    for bad in ({"machine_key": KeyPair.generate()}, {"roster_entries": lambda: ()},
                {"peer_addresses": lambda: {}}, {"personal_db_path": Path("/x.db")},
                {"roster_machine_pub": "ab" * 32}, {"delegation_cert": object()},
                {"require_delegation": True},
                {"scope_writer_key": None}, {"direct_listener": True}):
        kwargs = {"scope_writer_key": writer, "direct_listener": False, **bad}
        with pytest.raises(ValueError):
            FleetSyncScheduler(FleetSyncRuntimeConfig(**kwargs))


def test_an_org_only_scheduler_refuses_every_personal_hello(host):
    from tools.network.fleet_sync_channel import FleetHandshakeRefused
    from tools.network.fleet_sync_scheduler import FleetSyncScheduler

    fleet, _serving, _genesis = host
    scheduler = FleetSyncScheduler(fleet.config())
    assert scheduler.authenticator.machine_pub is None
    with pytest.raises(FleetHandshakeRefused):
        scheduler.authenticator.accept_client(b"{}", session="s")
    with pytest.raises(FleetHandshakeRefused):
        scheduler.authenticator.authorize("ab" * 32)


def test_an_org_only_scheduler_starts_and_pulls_its_org_scope(host, organization, monkeypatch):  # noqa: F811
    """It starts with no roster (no roster task), and its round pulls the
    organization scope from the member the relay lists, through the relay
    delegate, under that organization's channel."""
    import dataclasses

    from tools.network.fleet_sync_scheduler import FleetSyncScheduler

    fleet, serving, genesis = host
    _registry, _g, home_id, _host_id, _tmp = organization
    serving.arm(serving.served[genesis])
    fleet.ensure_store(genesis)
    member = home_id.persona(genesis).public_hex
    pulled = asyncio.Event()
    calls = []

    async def relay_pull(**kwargs):
        calls.append(kwargs)
        pulled.set()
        raise RuntimeError("stop here: the pull was attempted")

    config = dataclasses.replace(
        fleet.config(), relay_pull=relay_pull, poll_interval=0.1,
        org_relay_slots=lambda: {genesis: [{"persona_pub": member, "machine": "ab" * 32}]})

    async def scenario():
        scheduler = FleetSyncScheduler(config)
        await scheduler.start()
        try:
            assert scheduler.running and scheduler._roster_task is None
            await asyncio.wait_for(pulled.wait(), 10)
        finally:
            await scheduler.stop()

    asyncio.run(scenario())
    assert calls[0]["peer_machine_pub"] == "ab" * 32
    assert calls[0]["scope"] == genesis and calls[0]["org"] == genesis
    assert calls[0]["slot"] == (member, "ab" * 32)


def test_the_host_refuses_an_org_sync_pull_and_answers_a_fountain_ask(host, organization,
                                                                       tmp_path):  # noqa: F811
    """auto-80b38: a member that pulled a host's store adopted the positions of
    rows the host may not hold and never received them. The host refuses every
    sync pull (auto-xaegu, graph://d8214670-eb6 Q7) and still answers
    fountain.* as a holder."""
    from tools.network.fleet_sync_scheduler import (
        FleetSyncProtocolError, FleetSyncScheduler, canonical_json, encode_pull_request,
    )

    fleet, serving, genesis = host
    _registry, _g, home_id, _host_id, _tmp = organization
    serving.arm(serving.served[genesis])
    fleet.ensure_store(genesis)
    member = home_id.serving(genesis).public_hex
    scheduler = FleetSyncScheduler(fleet.config())
    held = tmp_path / "held.bin"
    held.write_bytes(b"x" * 1024)
    fleet_transfer.transfer = fleet_transfer.FleetTransfer(root=str(tmp_path / "objects"))

    async def answer(org, query, peer):
        return str(held)

    fleet_transfer.transfer.set_answer(answer)

    async def scenario():
        pull = encode_pull_request("00" * 32, compat="11" * 32, scope=genesis, bootstrap=True)
        with pytest.raises(FleetSyncProtocolError, match="serves no sync pulls"):
            await scheduler._handle("t", pull, member, admitted_org=genesis,
                                    authorize=lambda pub: None)
        blob = canonical_json({"v": 1, "op": "blob", "digests": []})
        with pytest.raises(FleetSyncProtocolError, match="serves no sync pulls"):
            await scheduler._handle("t", blob, member, admitted_org=genesis,
                                    authorize=lambda pub: None)
        ask = canonical_json({"v": 1, "op": "fountain.ask", "query": {"folder": "f"}})
        return json.loads(await scheduler._handle("t", ask, member, admitted_org=genesis,
                                                  authorize=lambda pub: None))

    reply = asyncio.run(scenario())
    assert reply["ok"] is True and reply["object"]


# ---- folder volumes wiring (auto-2uklq, graph://e76eed17-f80 §8.1.3-§8.1.4) --


class _RecordingVolumes:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args))
            if args[:2] in self.fail:
                raise RuntimeError("no volume")
            return f"image-of-{args[2][:4]}" if name == "current_image" and args[2] else None
        return call


def test_each_kept_folder_is_on_its_volume_before_the_service_writes_there(host, monkeypatch):
    """A folder's volume is made at its first arrival (the kept refresh),
    sized from the head row's folder_bytes; a folder whose volume cannot be
    made is not kept."""
    fleet, _serving, genesis = host
    fleet.volumes = _RecordingVolumes(fail={(genesis, "f2")})
    monkeypatch.setattr(fleet_runtime, "_org_folders",
                        lambda orgs: {(genesis, "f1"), (genesis, "f2")})
    monkeypatch.setattr(fleet, "_head", lambda g, f: {"folder_bytes": 7} if f == "f1" else None)
    assert fleet.kept() == {(genesis, "f1")}
    assert sorted(fleet.volumes.calls) == [("ensure", (genesis, "f1", 7)),
                                           ("ensure", (genesis, "f2", 0))]


def test_syncing_grows_the_volume_and_current_snapshots_under_the_lock_then_images(host):
    import contextlib

    fleet, _serving, genesis = host
    log = []

    class Volumes(_RecordingVolumes):
        def snapshot(self, g, f, m):
            log.append(("snapshot", m, folders.locked))

        def build_image(self, g, f, m):
            log.append(("image", m, folders.locked))

        def collect(self, g, f, current, attached):
            log.append(("collect", current, attached))

    class Folders:
        locked = False

        @contextlib.asynccontextmanager
        async def at_head(self, g, f, *, timeout):
            Folders.locked = True
            try:
                yield SimpleNamespace(manifest_sha256="ab" * 32), {}
            finally:
                Folders.locked = False

    folders = Folders()
    fleet.volumes, fleet.folders = Volumes(), folders
    fleet.life = SimpleNamespace(records=lambda: [
        {"folders": [{"dataset": "img-in-vm", "image": True}, {"dataset": "ph", "image": False}]}])
    fleet._head = lambda g, f: {"folder_bytes": 5}

    def status(state):
        return {"org": genesis, "folder": {"id": "f1", "local": {"state": state}}}

    async def scenario():
        fleet.published("shared-folder", status("syncing"))
        fleet.published("shared-folder", status("current"))
        fleet.published("shared-folder", status("current"))    # one pass per folder at a time
        while fleet._versions:
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert fleet.volumes.calls == [("grow_if_needed", (genesis, "f1", 5))]
    assert log == [("snapshot", "ab" * 32, True), ("image", "ab" * 32, False),
                   ("collect", "ab" * 32, {"img-in-vm"})]


def test_a_vms_folder_drive_is_the_folders_current_image(host):
    from tools.network.shared_folders import state as st
    from tools.network.shared_folders.paths import folder_root

    fleet, _serving, genesis = host
    fleet.volumes = _RecordingVolumes()
    assert fleet.folder_image(genesis, "f" + "0" * 15) is None       # no copy yet
    folder = st.FolderDir(folder_root(genesis, "f" + "0" * 15, root=fleet.folders_root))
    folder.write_state(st.LocalState(3, "cd" * 32, 0.0, False))
    assert fleet.folder_image(genesis, "f" + "0" * 15) == "image-of-cdcd"


def test_a_version_reached_during_an_image_build_still_gets_its_image(host):
    """The folder service reports only changes of state, and a "current"
    reported while a version's pass runs is not a second pass: after its
    image, the pass re-reads the copy's manifest and goes again when the copy
    moved on, so every version gets its snapshot and image (§8.1.4)."""
    import contextlib

    fleet, _serving, genesis = host
    m1, m2 = "11" * 32, "22" * 32
    copy = {"at": m1}
    built = []

    class Volumes(_RecordingVolumes):
        def snapshot(self, g, f, m):
            built.append(("snapshot", m))

        def build_image(self, g, f, m):
            built.append(("image", m))
            if m == m1:
                copy["at"] = m2                                  # applied meanwhile
                fleet.published("s", {"org": genesis, "folder": {
                    "id": "f1", "local": {"state": "current"}}})  # not a second pass

        def collect(self, g, f, current, attached):
            pass

    class Folders:
        @contextlib.asynccontextmanager
        async def at_head(self, g, f, *, timeout):
            yield SimpleNamespace(manifest_sha256=copy["at"]), {}

    fleet.volumes, fleet.folders = Volumes(), Folders()
    fleet._local_manifest = lambda g, f: copy["at"]

    async def scenario():
        fleet.published("s", {"org": genesis, "folder": {"id": "f1", "local": {"state": "current"}}})
        while fleet._versions:
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert built == [("snapshot", m1), ("image", m1), ("snapshot", m2), ("image", m2)]


def test_an_image_attached_during_a_newer_generation_is_collected_once_its_vm_stops(tmp_path):
    """§8.1.4: an image is kept while its version is current or a VM has it
    attached, and destroyed after. A newer generation's pass keeps the image a
    running VM attaches; when that VM stops, its folders get the pass, and the
    old image goes, then its snapshot."""
    from tools.fleet.hostsvc.tests.test_folder_volumes import F, G, M1, M2, Host, Volumes

    host_zfs = Host()
    volumes = Volumes(tmp_path / "folders", run=host_zfs)
    volumes.ensure(G, F)
    volumes.snapshot(G, F, M1)
    old = volumes.build_image(G, F, M1)
    in_vm = [{"org": G, "folder_id": F, "image": True, "dataset": old},
             {"org": G, "folder_id": "p" + "0" * 15, "image": False, "dataset": "placeholder"}]
    records = [{"session": "s-a", "folders": in_vm}]
    life = SimpleNamespace(records=lambda: list(records))
    serving = SimpleNamespace(served={G: object()})
    fleet = fleet_runtime.HostFleetRuntime(serving, SimpleNamespace(machine_id="ab" * 32),
                                           orgs_dir=str(tmp_path / "orgs"), life=life,
                                           volumes=volumes, folders_root=str(tmp_path / "folders"))
    fleet._local_manifest = lambda g, f: M2
    volumes.snapshot(G, F, M2)                                   # the newer generation
    volumes.build_image(G, F, M2)
    volumes.collect(G, F, M2, fleet._attached())
    assert old in host_zfs.datasets                              # attached: kept
    records.clear()                                              # the VM stopped
    fleet.folders_released(in_vm)
    assert old not in host_zfs.datasets
    assert [d for d in host_zfs.datasets if "@" in d] == [f"{volumes.dataset(G, F)}@m{M2[:16]}"]
