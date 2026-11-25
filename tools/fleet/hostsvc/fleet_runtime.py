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
  genesis id). The scheduler is org-only (``personal_root_pub`` None): no
  personal root, roster, machine key or database (graph://d8214670-eb6 Q3),
  every personal hello refused, each organization's store written under its
  serving key (``scope_writer_key``);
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

from tools.fleet.hostsvc.folder_volumes import FolderVolumes

logger = logging.getLogger(__name__)

#: The organization databases fleet sync fills (``AUTONOMY_ORGS_DIR`` in the
#: image). Apart from join's directory (``join.ORGS_DIR``), whose files are
#: opened by explicit path.
FLEET_ORGS_DIR = "/var/lib/autonomy-hostsvc/fleet/orgs"
#: Where the transfer keeps the objects it holds.
TRANSFER_ROOT = "/var/lib/autonomy-hostsvc/transfer/objects"
#: The folder service's root: each folder's copy is <root>/<genesis>/<folder_id>.
FOLDERS_ROOT = "/var/lib/autonomy-hostsvc/folders"
#: How long a version's snapshot waits for the folder's lock at its head: the
#: folder service has just reported it current, so only a pass in flight is
#: waited for.
AT_HEAD_TIMEOUT_S = 60.0
#: How long a control call from the scheduler's worker thread waits for the
#: connector op it runs on the event loop (the dashboard's control default).
CONTROL_TIMEOUT_S = 30.0
#: How long a read of an organization's relay slots is reused: the dashboard
#: provider's cache (org_sync_channels._SLOTS_TTL_S).
SLOTS_TTL_S = 15.0


class HostFleetRuntime:
    """The host's fleet sync scheduler holder and folder service."""

    def __init__(self, serving, host_identity, *, orgs_dir: str = FLEET_ORGS_DIR,
                 transfer_root: str = TRANSFER_ROOT, folders_root: str = FOLDERS_ROOT,
                 life=None, volumes=None):
        #: org_serving.HostOrgServing: the organizations served, their armed
        #: org channels and their connectors.
        self.serving = serving
        self.identity = host_identity
        self.orgs_dir = Path(orgs_dir)
        self.transfer_root = transfer_root
        self.folders_root = Path(folders_root)
        #: vmlife.Lifecycle: which VMs have which folder images attached, and
        #: the folder images it attaches (its folder_image).
        self.life = life
        #: Each folder's volume, version snapshots and images (folder_volumes).
        self.volumes = volumes or FolderVolumes(self.folders_root)
        self._versions: set = set()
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
        from tools.network.fleet_sync_scheduler import FleetSyncRuntimeConfig

        return FleetSyncRuntimeConfig(
            # Org-only: no personal root, no member credential, no roster
            # entry (graph://d8214670-eb6 Q3), so no machine key, root, roster,
            # peers or personal database. Each organization scope is written
            # under its own serving key (scope_writer_key) and pulled through
            # its org channel.
            # No listener or port (auto-yhsbs.3): members reach the host only
            # through its connectors' fleet-directed-stream/1 offers.
            direct_listener=False,
            # Members never pull from a host: it refuses every sync pull and
            # answers fountain.* as a holder (auto-80b38, auto-xaegu,
            # graph://d8214670-eb6 Q7).
            serves_org_pulls=False,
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
            kept=self.kept, publish=self.published,
            root=self.folders_root, machine=self.identity.machine_id,
            suspensions=_Suspensions(), disabled=_Disabled())
        if self.life is not None:
            # A VM's read-only folder drive is the folder's current image.
            self.life.folder_image = self.folder_image
            # A stopped VM's old folder images are collected then, not only
            # when a newer generation arrives.
            self.life.folders_released = self.folders_released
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


    # ---- folder volumes (§8.1.3, §8.1.4) ------------------------------------
    def kept(self) -> set[tuple[str, str]]:
        """Every folder of every served organization (§8.1.2), each on its own
        volume: made at the folder's first arrival, mounted at its FolderDir
        root before the folder service writes there. A folder whose volume
        cannot be made is not kept, so its copy is never written beside it."""
        out = set()
        for genesis, folder_id in _org_folders(list(self.serving.served)):
            head = self._head(genesis, folder_id)
            try:
                self.volumes.ensure(genesis, folder_id, (head or {}).get("folder_bytes", 0))
            except Exception:
                logger.error("hostsvc: no volume for folder %s…/%s; not kept", genesis[:12],
                             folder_id, exc_info=True)
                continue
            out.add((genesis, folder_id))
        return out

    def _head(self, genesis: str, folder_id: str) -> dict | None:
        from tools.network.shared_folders.service import _read_head_row

        try:
            return _read_head_row(genesis, folder_id)
        except Exception:
            return None

    def published(self, topic: str, data: dict) -> None:
        """The folder service's status: before a pull ("syncing") the volume
        grows if an apply could not fit; at a new version ("current") the
        version's snapshot, image and the lifetime pass run (a task: this is
        called holding the folder's lock, which at_head takes)."""
        folder = data.get("folder") or {}
        genesis, folder_id = data.get("org"), folder.get("id")
        state = (folder.get("local") or {}).get("state")
        if not genesis or not folder_id:
            return
        if state == "syncing":
            head = self._head(genesis, folder_id) or {}
            try:
                self.volumes.grow_if_needed(genesis, folder_id, head.get("folder_bytes", 0))
            except Exception:
                logger.error("hostsvc: folder volume %s…/%s not grown", genesis[:12], folder_id,
                             exc_info=True)
        elif state == "current" and (genesis, folder_id) not in self._versions:
            self._versions.add((genesis, folder_id))
            task = asyncio.get_running_loop().create_task(self._version(genesis, folder_id))
            task.add_done_callback(lambda _t: self._versions.discard((genesis, folder_id)))

    async def _version(self, genesis: str, folder_id: str) -> None:
        """Snapshot the folder at its head inside at_head (no apply can start),
        then build that version's image and run the lifetime pass; again for
        as long as the copy moved to a newer version meanwhile (a "current"
        reported while this ran is not a second pass, and the folder service
        reports only changes of state, so every version gets its image)."""
        try:
            while True:
                async with self.folders.at_head(genesis, folder_id,
                                                timeout=AT_HEAD_TIMEOUT_S) as (local, _head):
                    if local is None:
                        return
                    manifest = local.manifest_sha256
                    await asyncio.to_thread(self.volumes.snapshot, genesis, folder_id, manifest)
                await asyncio.to_thread(self.volumes.build_image, genesis, folder_id, manifest)
                await asyncio.to_thread(self.volumes.collect, genesis, folder_id, manifest,
                                        self._attached())
                if self._local_manifest(genesis, folder_id) in (None, manifest):
                    return
        except Exception:
            logger.error("hostsvc: version of folder %s…/%s not snapshotted or imaged",
                         genesis[:12], folder_id, exc_info=True)

    def folders_released(self, folders: list) -> None:
        """vmlife's folders_released: a VM stopped. Each folder whose image it
        had attached gets the lifetime pass now, so an old version's image no
        VM attaches any more is destroyed, then its snapshot (§8.1.4)."""
        for f in folders:
            genesis, folder_id = f.get("org"), f.get("folder_id")
            if not f.get("image") or genesis not in self.serving.served:
                continue
            current = self._local_manifest(genesis, folder_id)
            if current is None:
                continue
            self.volumes.collect(genesis, folder_id, current, self._attached())

    def _attached(self) -> set:
        if self.life is None:
            return set()
        return {f.get("dataset") for rec in self.life.records()
                for f in rec.get("folders", []) if f.get("image")}

    def _local_manifest(self, genesis: str, folder_id: str) -> str | None:
        """The manifest this host's copy of the folder is at, or None."""
        from tools.network.shared_folders import state as st
        from tools.network.shared_folders.paths import folder_root

        try:
            local = st.FolderDir(folder_root(genesis, folder_id, root=self.folders_root)).read_state()
        except Exception:
            return None
        return local.manifest_sha256 if local else None

    def folder_image(self, genesis: str, folder_id: str) -> str | None:
        """vmlife's folder_image: the finished image of the folder's current
        version on this host (the version its copy is at), or None."""
        return self.volumes.current_image(genesis, folder_id,
                                          self._local_manifest(genesis, folder_id))


def _org_folders(orgs: list[str]) -> set[tuple[str, str]]:
    from tools.network.shared_folders import keep

    return keep.org_folders(orgs=lambda: orgs)


class _Suspensions:
    """§8.1.2: suspensions empty. A host keeps every folder and has no
    machine Settings store: none is read, and none is recorded."""

    def read(self, org: str, folder_id: str) -> None:
        return None

    def write(self, org: str, folder_id: str, payload: dict) -> None:
        pass

    def clear(self, org: str, folder_id: str) -> None:
        pass


class _Disabled:
    """§8.1.2: no folder is disabled on a host; it keeps every folder."""

    def is_disabled(self, org: str, folder_id: str) -> bool:
        return False
