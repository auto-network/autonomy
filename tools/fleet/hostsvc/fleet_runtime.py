"""The host service's fleet sync and folder service (bead auto-grlu2; design
graph://e76eed17-f80 §8.1.1 and §8.1.2).

The same scheduler, transfer and folder service a dashboard runs, with a host
runtime instead of a personal one:

* **store**: one graph organization database per organization the host
  serves, ``<FLEET_ORGS_DIR>/<genesis>.db``. The image sets
  ``AUTONOMY_ORGS_DIR`` to :data:`FLEET_ORGS_DIR`, so the Settings reads the
  folder service makes (``read_set``, ``keep.org_folders``) resolve to these
  files unchanged. The scope is named by the organization's genesis id
  (auto-j1n2k: a member serves a pull named by the admitted organization's
  genesis id). No personal database, root or roster: the scheduler's
  ``personal_db_path`` is None;
* **authenticator**: each organization's hello is the Host-role persona's,
  armed by org_serving (``runtime.channels``, from the host's own ledger);
* **scheduler holder**: this object (``.scheduler``), which
  ``fleet_transfer`` reads instead of the dashboard's service, and which the
  connectors' ``fleet-directed-stream/1`` offers are served through;
* **transfer**: ``FleetTransfer(root=TRANSFER_ROOT)``;
* **no listener**: the scheduler's direct listener is off
  (``direct_listener=False``): the host binds no port (auto-yhsbs.3);
* **folder service**: ``FolderService`` keeping every folder of every served
  organization, with no suspensions or disabled folders (a host keeps every
  folder and has no machine Settings store), ``machine`` the host's id.

Relay pulls run through the dashboard's own delegate
(``fleet_relay_carrier.relay_pull_delegate``) with :meth:`control` in place
of the connector control socket: here the connectors are in this process.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: The organization databases fleet sync fills (``AUTONOMY_ORGS_DIR`` in the
#: image). Apart from join's directory (``join.ORGS_DIR``), whose files are
#: opened by explicit path.
FLEET_ORGS_DIR = "/var/lib/autonomy-hostsvc/fleet/orgs"
#: Where the transfer keeps the objects it holds.
TRANSFER_ROOT = "/var/lib/autonomy-hostsvc/transfer/objects"
#: The folder service's root: each folder's copy is <root>/<genesis>/<folder_id>.
FOLDERS_ROOT = "/var/lib/autonomy-hostsvc/folders"
#: How long a control call from the scheduler's worker thread waits for the
#: connector op it runs on the event loop (the dashboard's control default).
CONTROL_TIMEOUT_S = 30.0
#: How long a read of an organization's relay slots is reused: the dashboard
#: provider's cache (org_sync_channels._SLOTS_TTL_S).
SLOTS_TTL_S = 15.0


class HostFleetRuntime:
    """The host's fleet sync scheduler holder and folder service."""

    def __init__(self, serving, host_identity, *, orgs_dir: str = FLEET_ORGS_DIR,
                 transfer_root: str = TRANSFER_ROOT, folders_root: str = FOLDERS_ROOT):
        #: org_serving.HostOrgServing: the organizations served, their armed
        #: org channels and their connectors.
        self.serving = serving
        self.identity = host_identity
        self.orgs_dir = Path(orgs_dir)
        self.transfer_root = transfer_root
        self.folders_root = Path(folders_root)
        self.scheduler = None
        self.folders = None
        self._loop: asyncio.AbstractEventLoop | None = None
        #: genesis -> (monotonic time read, slots): relay_slots' cache.
        self._slots: dict[str, tuple[float, list]] = {}

    # ---- the runtime config's providers --------------------------------------
    def store_path(self, genesis: str) -> Path:
        return self.orgs_dir / f"{genesis}.db"

    def ensure_store(self, genesis: str) -> Path:
        """The organization's database, created (schema and orgs row, the
        organization's stable id) when absent."""
        from tools.graph.db import GraphDB

        path = self.store_path(genesis)
        if not path.exists():
            record = self.serving.served[genesis].record
            GraphDB.create_org_db(genesis, path=path, org_id=record["stable_id"]).close()
            logger.info("hostsvc: fleet store for organization %s… created at %s",
                        genesis[:12], path)
        return path

    def sync_scopes(self) -> dict[str, Path]:
        return {genesis: self.store_path(genesis) for genesis in self.serving.served
                if self.store_path(genesis).exists()}

    def org_channels(self) -> dict:
        channels = self.serving.runtime.channels
        return {genesis: channels[genesis] for genesis in self.serving.served
                if genesis in channels}

    def writer_key(self, genesis: str):
        """The key this host writes into *genesis*'s fleet store under: its
        serving key in that organization (HostIdentity.serving, from the
        persistent seed: the same at every start). None for a scope the host
        does not serve."""
        if genesis not in self.serving.served:
            return None
        return self.identity.serving(genesis)

    def is_host(self, genesis: str, persona_pub: str) -> bool:
        """The scheduler's host check (FleetSyncRuntimeConfig.is_host):
        whether *persona_pub* is a host in this host's own fold of the
        organization's ledger (org_authority.hosts_of, as pull_ledger
        reads it). With it, discovery's _co_member excludes Host-role
        machines: organization sync never pulls from a host (auto-xaegu).
        An organization this host has not joined raises."""
        from tools.dashboard import org_authority

        store = self.serving.served[genesis].source.open_ledger()
        try:
            state = store.fold()
        finally:
            store.close()
        return persona_pub in {view.current_key for view in org_authority.hosts_of(state)}

    def _connector(self, genesis: str):
        org = self.serving.served.get(genesis)
        return getattr(org, "connector", None)

    def relay_slots(self) -> dict[str, list]:
        """scope -> the organization's live serving slots at its relay, read
        through this host's connector for it and reused for SLOTS_TTL_S, as
        the dashboard's provider does. A connector that is not up yields no
        slots. It never blocks the event loop: the read runs ON the loop, so
        a caller on the loop's own thread (fleet_transfer's _machines, from
        the folder service) is answered from the last read; the scheduler's
        discovery, from its worker thread, reads through."""
        import time

        from tools.network.fleet_relay_carrier import list_org_slots

        on_loop = self._on_loop_thread()
        now = time.monotonic()
        out: dict[str, list] = {}
        for genesis in list(self.serving.served):
            cached = self._slots.get(genesis)
            if on_loop or (cached is not None and now - cached[0] < SLOTS_TTL_S):
                out[genesis] = list(cached[1]) if cached is not None else []
                continue
            connector = self._connector(genesis)
            slots: list = []
            if connector is not None and connector.connected.is_set():
                try:
                    slots = list(self._on_loop(list_org_slots(connector)))
                except Exception:
                    logger.warning("hostsvc: relay slots of %s… unreadable", genesis[:12],
                                   exc_info=True)
            self._slots[genesis] = (now, slots)
            out[genesis] = list(slots)
        return out

    def _on_loop_thread(self) -> bool:
        try:
            return asyncio.get_running_loop() is self._loop
        except RuntimeError:
            return False

    def _on_loop(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(CONTROL_TIMEOUT_S)

    def control(self, org: str, op: str, args: dict, timeout: float = CONTROL_TIMEOUT_S):
        """The connector control ops the relay pull delegate sends, run on the
        organization's connector in this process (link_serving's dispatch of
        the same ops). Called from a worker thread."""
        return self._on_loop(self._control(org, op, args or {}))

    async def _control(self, org: str, op: str, args: dict) -> dict:
        from tools.network.fleet_relay_carrier import relay_pull_status, start_relay_pull

        if op == "fleet-relay-pull-status":
            return relay_pull_status(str(args.get("operation_id")))
        if op not in ("fleet-relay-pull", "fleet-relay-fetch"):
            return {"ok": False, "error_kind": "invalid-op", "error": op}
        connector = self._connector(org)
        if connector is None:
            return {"ok": False, "error_kind": "no-connector",
                    "error": f"this host serves no organization {org!r}"}
        body = {"body": "fetch-object", "job_args": args.get("job") or {}} \
            if op == "fleet-relay-fetch" else {}
        try:
            return await start_relay_pull(
                connector, self,
                peer_machine_pub=str(args["peer_machine_pub"]), scope=str(args["scope"]),
                operation_id=str(args["operation_id"]), persona_pub=args.get("persona_pub"),
                machine=args.get("machine"), locator=args.get("locator"),
                org_scope=args.get("org_scope"), timeout=float(args.get("timeout") or 10.0),
                **body)
        except KeyError as exc:
            return {"ok": False, "error_kind": "invalid-args", "error": f"missing {exc}"}

    def config(self):
        from tools.network.fleet_relay_carrier import relay_pull_delegate
        from tools.network.fleet_roster import enroll
        from tools.network.fleet_sync_scheduler import FleetSyncRuntimeConfig

        # The scheduler's own key, from the host's persistent identity. It
        # writes no organization store (each is written under that
        # organization's serving key: writer_key) and every pull is
        # authenticated by the organization's hello, so it crosses to no
        # organization.
        key = self.identity.machine_key()
        # No personal root or fleet: the personal roster is this key alone,
        # enrolled under itself, so the personal authenticator admits no other
        # machine and every personal hello from a peer is refused.
        own = enroll(key, machine_pub=key.public_hex)
        return FleetSyncRuntimeConfig(
            machine_key=key,
            personal_root_pub=key.public_hex,
            roster_entries=lambda: (own,),
            peer_addresses=lambda: {},
            personal_db_path=None,
            # No listener or port (auto-yhsbs.3): members reach the host only
            # through its connectors' fleet-directed-stream/1 offers.
            direct_listener=False,
            relay_pull=relay_pull_delegate(self.control),
            sync_scopes=self.sync_scopes,
            org_channels=self.org_channels,
            # Each organization's store is written under that organization's
            # serving key, so no key is shared between the host's organizations
            # (graph://d8214670-eb6 T2, R-UNLINK).
            scope_writer_key=self.writer_key,
            # Hosts are never pulled from, and one connecting here is served
            # Projection.HOST, as on every dashboard.
            is_host=self.is_host,
            org_relay_slots=self.relay_slots,
        )

    # ---- running --------------------------------------------------------------
    async def start(self) -> None:
        from tools.network import fleet_sync_scheduler, fleet_transfer
        from tools.network.shared_folders import arrival
        from tools.network.shared_folders.interfaces import FleetTransferAdapter
        from tools.network.shared_folders.service import FolderService

        self._loop = asyncio.get_running_loop()
        for genesis in self.serving.load():
            self.ensure_store(genesis)
        fleet_transfer.transfer = fleet_transfer.FleetTransfer(root=self.transfer_root)
        fleet_transfer.install_holder(self)
        # Rows a sync round applied wake the folder service, as on a dashboard.
        fleet_sync_scheduler.set_settings_materialization_hook(
            lambda addresses, gap=False: arrival.on_settings_materialized(addresses, gap))
        self.scheduler = fleet_sync_scheduler.FleetSyncScheduler(self.config())
        await self.scheduler.start()
        self.folders = FolderService(
            transfer=FleetTransferAdapter(),
            kept=lambda: _org_folders(list(self.serving.served)),
            root=self.folders_root, machine=self.identity.machine_id,
            suspensions=_Suspensions(), disabled=_Disabled())
        self.folders.start()
        logger.info("hostsvc: fleet sync and folder service running for %s",
                    ", ".join(g[:12] + "…" for g in sorted(self.serving.served)) or "no organization")

    async def stop(self) -> None:
        from tools.network import fleet_sync_scheduler, fleet_transfer

        if self.folders is not None:
            await self.folders.stop()
            self.folders = None
        if self.scheduler is not None:
            await self.scheduler.stop()
            self.scheduler = None
        fleet_transfer.install_holder(None)
        fleet_sync_scheduler.set_settings_materialization_hook(None)


def _org_folders(orgs: list[str]) -> set[tuple[str, str]]:
    from tools.network.shared_folders import keep

    return keep.org_folders(orgs=lambda: orgs)


class _Suspensions:
    """§8.1.2: suspensions start empty. A host has no machine Settings store,
    so a suspension the folder service records lasts until restart."""

    def __init__(self):
        self._memory: dict[tuple[str, str], dict] = {}

    def read(self, org: str, folder_id: str) -> dict | None:
        return self._memory.get((org, folder_id))

    def write(self, org: str, folder_id: str, payload: dict) -> None:
        self._memory[(org, folder_id)] = payload

    def clear(self, org: str, folder_id: str) -> None:
        self._memory.pop((org, folder_id), None)


class _Disabled:
    """§8.1.2: no folder is disabled on a host; it keeps every folder."""

    def is_disabled(self, org: str, folder_id: str) -> bool:
        return False
