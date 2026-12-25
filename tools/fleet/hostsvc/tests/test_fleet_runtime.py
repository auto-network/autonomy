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


def test_fleet_transfer_reads_the_installed_holder_and_falls_back_to_the_dashboard(monkeypatch):
    from tools.network.fleet_sync_scheduler import dashboard_fleet_sync_service

    monkeypatch.setattr(dashboard_fleet_sync_service, "_scheduler", None)     # another test's dashboard leaves its own
    class Holder:
        scheduler = object()

    fleet_transfer.install_holder(Holder())
    try:
        assert fleet_transfer._scheduler() is Holder.scheduler
    finally:
        fleet_transfer.install_holder(None)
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


def test_a_vms_folder_image_carries_the_generation_and_manifest_of_the_hosts_copy(tmp_path):
    """auto-rwlxn: vmlife's folder_image names the image of the version the
    host's copy is at, with that copy's generation and manifest (its
    state.json), and nothing when the host has no copy or no image of it."""
    from tools.fleet.hostsvc.folder_volumes import FolderVolumes
    from tools.network.shared_folders import state as st
    from tools.network.shared_folders.paths import folder_root

    genesis, folder_id = "ab" * 32, "f" + "0" * 15
    images = set()
    zfs = lambda argv, check=True: SimpleNamespace(  # noqa: E731
        returncode=0 if argv[-1] in images else 1, stdout="", stderr="")
    fleet = fleet_runtime.HostFleetRuntime(
        SimpleNamespace(served={genesis: object()}), SimpleNamespace(machine_id="cd" * 32),
        orgs_dir=str(tmp_path / "orgs"), folders_root=str(tmp_path / "folders"),
        volumes=FolderVolumes(tmp_path / "folders", run=zfs))
    assert fleet.folder_image(genesis, folder_id) is None                  # no copy
    manifest = "12" * 32
    st.FolderDir(folder_root(genesis, folder_id, root=tmp_path / "folders")).write_state(
        st.LocalState(9, manifest, 0, False))
    assert fleet.folder_image(genesis, folder_id) is None                  # no image of it
    images.add(FolderVolumes.image(genesis, folder_id, manifest))
    assert fleet.folder_image(genesis, folder_id) == {
        "dataset": FolderVolumes.image(genesis, folder_id, manifest),
        "generation": 9, "manifest_sha256": manifest}


def test_destroying_an_organization_leaves_none_of_its_folder_content(host, tmp_path, monkeypatch):
    """auto-od8ch: the close-out's last step stops the organization's folders
    in the folder service, destroys its volumes, unseeds the transfer
    objects held for it (and only those), and deletes its fleet store."""
    fleet, _serving, genesis = host
    other = "cd" * 32
    store = fleet.ensure_store(genesis)
    store.with_name(store.name + "-wal").write_bytes(b"wal")
    transfer = fleet_transfer.FleetTransfer(root=str(tmp_path / "transfer" / "objects"))
    monkeypatch.setattr(fleet_transfer, "transfer", transfer)
    seeded = {}
    for org, name in ((genesis, "a"), (genesis, "b"), (other, "c")):
        path = tmp_path / f"{name}.delta"
        path.write_bytes(name.encode() * 4096)
        seeded[name] = asyncio.run(transfer.seed(str(path), org=org))
    steps = []

    class Folders:
        async def drop_org(self, org):
            steps.append(("drop_org", org))

    class Volumes:
        def destroy_org(self, org):
            steps.append(("destroy_org", org))

    fleet.folders, fleet.volumes = Folders(), Volumes()
    asyncio.run(fleet.destroy_org(genesis))
    assert steps == [("drop_org", genesis), ("destroy_org", genesis)]
    assert transfer.registry.names() == [seeded["c"]]
    assert not store.exists() and not store.with_name(store.name + "-wal").exists()


def test_a_partly_failed_destroy_is_reported_not_called_destroyed(host, caplog):
    """auto-od8ch (validator): 'destroyed' only when every step succeeded."""
    import logging

    fleet, _serving, genesis = host

    class Volumes:
        def destroy_org(self, org):
            return [("destroy", f"data/fc/folders-img/{org}", "dataset is busy")]

    fleet.folders, fleet.volumes = None, Volumes()
    with caplog.at_level(logging.WARNING):
        asyncio.run(fleet.destroy_org(genesis))
    text = caplog.text
    assert "1 step(s) undone" in text and "dataset is busy" in text
    assert "is destroyed" not in text


def test_an_arriving_workspace_recipe_starts_a_golden_refresh_for_its_organization(host, monkeypatch):
    """auto-ioidh, §6.7: a provision row a sync round applies rebuilds that
    organization's goldens, through the hook the runtime installs; a row
    of another set does not."""
    import threading

    from tools.fleet.hostsvc import golden_refresh
    from tools.network import fleet_sync_scheduler
    from tools.network.fleet_sync_scheduler import MaterializedSettingsAddress as Address

    fleet, _serving, genesis = host
    fleet.life = SimpleNamespace(run=None)
    _insert(fleet.ensure_store(genesis), golden_refresh.PROVISION_SET_ID, "dev",
            {"dockerfile": "FROM autonomy-session-platform\n"})
    refreshed, done = [], threading.Event()
    monkeypatch.setattr(golden_refresh.GoldenRefresh, "refresh",
                        lambda self, orgs: (refreshed.append(orgs), done.set()))

    async def scenario():
        await fleet.start()
        try:
            hook = fleet_sync_scheduler._settings_materialization_hook
            hook(addresses=(Address("autonomy.machine.shared-folder-disabled", 1, "x"),), gap=False)
            hook(addresses=(Address(golden_refresh.PROVISION_SET_ID, 1, "dev"),), gap=False)
            assert done.wait(5)
        finally:
            await fleet.stop()

    asyncio.run(scenario())
    assert refreshed == [[genesis]]


class _DirZfs:
    """zfs and mount over directories, for the real FolderVolumes: a created
    volume is a dataset name; mounting it makes its mountpoint hold what a
    fresh ext4 holds (lost+found), as on the host."""

    def __init__(self):
        self.datasets, self.mounted = set(), set()

    def __call__(self, argv, check=True):
        ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        no = SimpleNamespace(returncode=1, stdout="", stderr="")
        if argv[:3] == ["zfs", "list", "-H"]:
            return ok if argv[-1] in self.datasets else no
        if argv[:2] == ["zfs", "create"]:
            self.datasets.add(argv[-1])
            return ok
        if argv[:2] == ["mountpoint", "-q"]:
            return ok if argv[-1] in self.mounted else no
        if argv[0] == "mount":
            (Path(argv[-1]) / "lost+found").mkdir(parents=True, exist_ok=True)
            self.mounted.add(argv[-1])
        return ok                                   # mkfs.ext4, udevadm settle


def test_a_kept_folder_nothing_was_committed_to_is_a_copy_through_the_copy_route(host):
    """SJC-3, 2026-11-29: a folder row arrived with no head; the host's
    volume for it held only lost+found, so the copy route answered
    has_copy false and a VM session's first acquire was refused
    no_local_copy: no VM could make a folder's first commit. Through the
    real store, FolderVolumes, kept() and the copy route (only zfs and mount
    are directories here), a kept folder with no head is a copy."""
    from tools.fleet.hostsvc import folder_routes
    from tools.fleet.hostsvc.folder_volumes import FolderVolumes
    from tools.graph.schemas.shared_folder import SHARED_FOLDER_SET_ID

    fleet, _serving, genesis = host
    folder = "f" + "2" * 15
    _insert(fleet.ensure_store(genesis), SHARED_FOLDER_SET_ID, folder, {"name": "workbench"})
    fleet.volumes = FolderVolumes(fleet.folders_root, run=_DirZfs())
    assert (genesis, folder) in fleet.kept()
    assert (fleet.folders_root / genesis / folder / "lost+found").is_dir()  # mounted
    routes = folder_routes.HostFolders(volumes=fleet.volumes, root=fleet.folders_root)
    assert routes.copy("auto-vm-1", genesis, folder, {}) == {"has_copy": True, "manifest": None}
