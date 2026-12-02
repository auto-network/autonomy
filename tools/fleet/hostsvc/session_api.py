"""The host service's session routes (bead auto-is2mz, C1's host side;
design graph://11b8d0f1-4b0 §3.4, §5.1, §10.1, §10.4, register §11 P3 P7 P9).

The host service answers the dashboard's own session routes at the same
paths (R-API). The member's dashboard reaches them over its organization's
member channel as the remote API's ``api`` op, so each route is
``@remote(*HOST_CALLERS)`` (the organization caller only) and the caller is
the member and serving key the org hello proved (``remote_api.SCOPE_KEY``).
This module is the route layer only: VM start and stop are the skeleton's
``Lifecycle`` (lane 1), used as they are.

* ``POST /api/session/create``: a multipart body (note v11 §10.1), part
  ``launch`` the create JSON with the grant and ``bundle_sha256`` (and,
  optionally, ``folders``: the dashboard's mount plan ``[{org, folder_id,
  path, working_path}]``, one read-only drive each, graph://e76eed17-f80
  §8.2), part ``bundle`` the launch tar, streamed to a file as it arrives. The grant
  must verify for this host and be in date (``session_grant.verify``,
  ``check_expiry``), and name the calling dashboard as the one its relays go
  to. Every create of a new VM is admitted by the capacity rule (§10.2).
  The session is recorded ALLOCATED as soon as the grant is accepted,
  before the bundle arrives, PREPARING while its disks and tap are made,
  then started (§5.1). Idempotent (P9): a repeated (grant_id, operation id)
  returns its first answer, the grant verified first, and a second create
  under the same grant returns the VM that grant started; either is
  marked ``repeated``, as the dashboard's own create marks it, and makes
  sure the session's guest watch and relay are open.
* ``POST /api/terminal/{s}/kill``: stops the VM, keeping its session disk,
  and answers ``{status: "killed", id, vm_state, kept}``; the session's
  record stays, STOPPED, and a repeated kill returns the same answer. A
  stopped record does not hold the name against a new grant.
* ``GET /api/session/{s}/vm``: ``{vm_state, reason, boot_id, guest_pub,
  setup}``.
* ``/api/session/{s}/folder/{genesis}/{folder_id}/{verb}``: the host's
  shared-folder steps for its VM sessions (folder_routes, auto-z766l).
* ``POST /api/software/update``: start this host's software update to the
  tip of its channel (software.py, auto-6ldbb); ``GET /api/machine/status``
  carries its state as ``software``.
* ``GET /api/machine/resources``: ``{sampled_at, vms: {<session>: {vmid,
  cpu_ns, mem_bytes, disk: {components: {run_dir, nested_docker,
  container_fs}, total}, disk_sampled_at}}}`` for the running VMs of the
  caller's organization (graph://34c55915-196 §5, v3): CPU the VM cgroup's
  cumulative ``usage_usec`` in ns, memory the guest's latest heartbeat
  ``mem_used_bytes``, disk ``zfs used`` of its three zvols on the resource
  monitor's fast disk clocks, under the component names the session card
  renders: the session disk as ``run_dir``, the scratch disk as
  ``nested_docker``, the root clone's own blocks as ``container_fs``.

Every request to an existing session is checked against the grant it was
created under (P3): the stored grant must still verify for this host, and
the caller must be the machine that created the session. Neither the
grant's dates nor its certificate's are checked after create (§3.4: a
running VM keeps working).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import subprocess
import threading
import time
from pathlib import PurePosixPath

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import remote_api
from tools.fleet.hostsvc.multipart import MultipartStream
from tools.fleet.hostsvc.guest_link import GuestRefused
from tools.fleet.hostsvc.vmlife import HostError
from tools.network import session_grant

logger = logging.getLogger(__name__)

STATE_DIR = "/var/lib/autonomy-hostsvc/sessions"
#: How long a repeated operation id returns its first answer (§3.1).
OP_TTL_S = 24 * 3600
#: How long a kill waits for a guest's worktree status before its shutdown.
WORKTREE_AT_STOP_S = 10.0
#: The one deadline for kill's guest shutdown, the guest's answer and the
#: VM's exit together (harness stopped, disks synced, VM off), before the
#: forced stop.
SHUTDOWN_GRACE_S = 10

BAD_REQUEST = "create-malformed"
BUNDLE_MISMATCH = "bundle-sha256-mismatch"
NO_SUCH_SESSION = "no-such-session"
NOT_OWNER = "not-owner"
SESSION_MISMATCH = "grant-session-mismatch"
IMAGE_UNAVAILABLE = "image-unavailable"
RECORD_UNREADABLE = "session-record-unreadable"
#: A session whose grant its dashboard revoked (POST /api/host/grants/revoke,
#: graph://11b8d0f1-4b0 §10.2, §6.5): its VM is stopped with this reason, and
#: its relayed calls are refused with this code.
GRANT_REVOKED = "grant-revoked"
REVOKE_MALFORMED = "revoke-malformed"
#: This host's revoked grants, {grant_id: {reason, at}}, in its state directory.
#: This host's revoked grants, keyed "<dashboard>/<persona>/<org>/<grant_id>"
#: (_revoked_key), each {reason, grant_id, issuer}.
REVOKED_FILE = "revoked-grants.json"
#: auto-q3p11: a repeat (launch.repeat, no bundle) for an operation this host
#: never had; a second full create of an operation whose upload is still
#: arriving; a create whose session was stopped while its bundle arrived.
OPERATION_UNKNOWN = "operation-unknown"
OPERATION_IN_FLIGHT = "operation-in-flight"
SESSION_STOPPED = "session-stopped"
#: A resume_of grant with no STOPPED record of that grant and disk here.
NOT_RESUMABLE = "not-resumable"
#: A resume whose kept session disk is not on this host (design §9 Q4, D13).
SESSION_DISK_LOST = "session-disk-lost"


def _org_folders(org: str) -> set[tuple[str, str]]:
    """Every ``(org, folder_id)`` of organization *org* (its shared-folder
    rows, as the host's fleet runtime keeps them)."""
    from tools.network.shared_folders import keep

    return keep.org_folders(orgs=lambda: [org])


class RecordUnreadable(Exception):
    """A session or operation record that does not parse: only its own
    session is affected (auto-2uxol.9)."""

    def __init__(self, path: str, error):
        super().__init__(f"unreadable record {path}: {error}")
        self.path = path

#: The grant's own session-name rule, so every name a verified grant can
#: carry has a record here (and can be killed).
_SESSION_RE = session_grant.SESSION_RE

#: Who reaches the host's routes (auto-yhsbs.3): a member's dashboard in an
#: organization the host joined, as an ``org`` caller over that organization's
#: member channel, each route authorizing it against its own records
#: (``self_authorizing``). The personal fleet reaches no host (auto-yhsbs
#: cutover: no route accepts a ``fleet`` caller).
HOST_CALLERS = ("org",)
WRONG_ORG = "grant-other-organization"
SESSION_NOT_STOPPED = "session-not-stopped"
NOT_HOST_OWNER = "not-host-owner"
RECLAIM_RUNNING = "reclaim-running"
_OP_RE = re.compile(r"^[0-9a-f]{32}$")


def golden_for_image(image: str) -> str | None:
    """The golden disk a grant's ``image`` (the workspace's image reference)
    maps to on this host: its last path component, untagged. None for a
    reference that names none."""
    name = (image or "").rsplit("/", 1)[-1].split(":", 1)[0].split("@", 1)[0]
    return name or None


def _issuer(grant: dict) -> dict:
    """Who issued *grant*: its dashboard, persona and organization."""
    return {k: grant.get(k) for k in ("dashboard_machine_pub", "persona_pub", "org")}


def _revoked_key(grant: dict) -> str:
    """A revocation's key: its issuer and its grant id together."""
    issuer = _issuer(grant)
    return "/".join([issuer["dashboard_machine_pub"] or "", issuer["persona_pub"] or "",
                     issuer["org"] or "", grant.get("grant_id") or ""])


def _refuse(code: str, status: int, detail: str = "") -> JSONResponse:
    return JSONResponse({"error": detail or code, "refusal": code}, status_code=status)


#: begin()'s answer for a repeat that waits on the in-flight upload.
JOIN = "join"


class _Aborted(Exception):
    """A create's upload aborted because its session was killed."""


class _Upload:
    """A create whose bundle is still arriving (auto-q3p11)."""

    def __init__(self, session: str):
        self.session = session
        self.path: str | None = None         # where its bundle is written (bundle_upload)
        self.done = threading.Event()        # its answer is remembered (or none will be)
        self.aborted = threading.Event()     # its session was killed


def _file_sha256(path: str) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class SessionService:
    """The session routes' state: one record per session (its grant, its
    creator, its bundle) and the operation ids already answered, kept as
    files under *state_dir* so a host-service restart keeps them."""

    def __init__(self, life, *, host_machine_pub, state_dir: str = STATE_DIR,
                 capacity, golden_for=golden_for_image, clock=time.time, sleep=time.sleep,
                 host_key_for=None, software=None):
        self.life = life
        #: The host's software update (software.HostSoftware): ``software``
        #: in the status, and POST /api/software/update.
        self.software = software
        #: The capacity rule (capacity.Capacity), always: admission (§6.3).
        self.capacity = capacity
        #: The key a grant names this host by: one key, or a callable giving
        #: the current set (a host's serving key in each organization it
        #: joined, auto-yhsbs.3).
        self.host_machine_pub = host_machine_pub
        #: ``host_key_for(genesis_id) -> str | None``: this host's serving key
        #: in that organization (status answers an organization's caller with
        #: its own key, never another organization's).
        self.host_key_for = host_key_for
        self.state_dir = state_dir
        self.golden_for = golden_for
        self.clock = clock
        self.sleep = sleep
        self._lock = threading.Lock()
        #: The revoked grants, read once (_revoked_grants).
        self._revoked: dict | None = None
        #: (session, vmid) -> (sampled_at, disk): each VM's last zfs reading.
        self._disk: dict[tuple[str, str], tuple[float, dict]] = {}
        self._usage = None          # usage.Usage, made on the first GET /api/machine/usage
        #: collect.Collectors (the reclaim's shared items) and the host's owner
        #: in an organization (org_serving.owner), set once the app is built.
        self.collectors = None
        self.host_owner = None
        self._reclaiming: set[str] = set()      # organizations whose reclaim runs
        #: (grant_id, operation_id) -> _Upload: the creates whose bundle is
        #: still arriving (auto-q3p11), so a repeat waits on one, a second
        #: upload of it is refused, and a kill aborts it.
        self._inflight: dict[tuple[str, str], _Upload] = {}

    def golden(self, grant: dict) -> "str | None":
        """The golden a start under *grant* clones: the newest version of its
        workspace in its organization (golden_refresh.current_golden, auto-ioidh),
        else the golden named by its image alone (built before versions)."""
        from tools.fleet.hostsvc.golden_refresh import current_golden

        name = self.golden_for(grant["image"])
        if not name:
            return None
        return current_golden(self.life.run, grant["org"], name) or name
    def host_pubs(self) -> set[str]:
        hp = self.host_machine_pub
        return set(hp()) if callable(hp) else {hp}

    def host_for(self, grant) -> str:
        """The host key to verify *grant* against: the one it names when that
        is one of this host's, else none (the grant then names another host)."""
        named = grant.get("host_machine_pub") if isinstance(grant, dict) else None
        return named if isinstance(named, str) and named in self.host_pubs() else ""

    # ---- records ---------------------------------------------------------
    def _path(self, *parts) -> str:
        return os.path.join(self.state_dir, *parts)

    def _write_json(self, path: str, doc: dict) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"   # one per writer
        with open(tmp, "w") as f:
            json.dump(doc, f, sort_keys=True)
        os.replace(tmp, path)

    def _read_json(self, path: str) -> dict | None:
        """The record at *path*, None when there is none; RecordUnreadable
        when it does not parse."""
        try:
            with open(path) as f:
                doc = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise RecordUnreadable(path, exc) from None
        if not isinstance(doc, dict):
            raise RecordUnreadable(path, "not an object")
        return doc

    def session(self, name: str) -> dict | None:
        return self._read_json(self._path("session", f"{name}.json")) \
            if _SESSION_RE.fullmatch(name or "") else None

    def records(self) -> list[tuple[str, dict]]:
        """``[(session, record)]`` of every readable session record here."""
        out = []
        for name in self.sessions():
            try:
                record = self.session(name)
            except RecordUnreadable as exc:
                logger.warning("hostsvc: %s", exc)
                continue
            if record is not None:
                out.append((name, record))
        return out

    def usage(self, org: str | None) -> dict:
        """``GET /api/machine/usage`` (auto-6ojyn, usage.py)."""
        from tools.fleet.hostsvc import usage as host_usage

        if self._usage is None:
            self._usage = host_usage.Usage(self.life, self.records, self.capacity.measures)
        report = self._usage.report(org)
        running = (self.software.status().get("running") if self.software is not None else None) or ""
        report["version"] = running.rsplit(":", 1)[-1] or None     # autonomy-hostsvc:<commit>
        # The collector runs this organization may see (the history's, auto-c6byu):
        # the host's own and its own reclaims, as totals per rule (no item names).
        runs = self.collectors.status()["runs"] if self.collectors is not None else []
        report["collections"] = [
            {"at": r.get("at"), "finished_at": r.get("finished_at"), "trigger": r.get("trigger"),
             "tiers": r.get("tiers"), "freed": r.get("freed") or {}}
            for r in runs if r.get("org") in (None, org)]
        return report

    def running_vms(self) -> list[dict]:
        """``{session, vmid, workspace}`` of each VM the skeleton reports up."""
        out = []
        for vm in self.life.status():
            if not vm.get("running"):
                continue
            try:
                record = self.session(vm["session"]) or {}
            except RecordUnreadable:
                record = {}
            out.append({"session": vm["session"], "vmid": vm.get("vmid"),
                        "workspace": (record.get("grant") or {}).get("workspace")})
        return out

    def status(self, workspace: str | None = None, org: str | None = None) -> dict:
        """``GET /api/machine/status`` as the host service answers it: the
        dashboard route's fields that a host has, and §10.2's
        ``firecracker`` block. ``machine_pub`` is the key the caller knows
        this host by: for an organization's caller (*org*, the hello's
        organization) the host's serving key in that organization; for the
        fleet caller the one host key."""
        from tools.dashboard import machine_resources

        vms = self.running_vms()
        if org is not None and self.host_key_for is not None:
            machine_pub = self.host_key_for(org)
        else:
            machine_pub = self.host_machine_pub if isinstance(self.host_machine_pub, str) else None
        out = {"machine_pub": machine_pub,
               "active": len(vms),
               "live_sessions": len(vms), "resources": self._resources(machine_resources.sample("/")),
               "firecracker": self.capacity.firecracker_status(len(vms), workspace)}
        if org is not None:
            # The organization's folders whose current version's image this
            # host holds, by version (auto-ge2s4; graph://5c028ad6-074 §6.7):
            # a launch ships no repository bundle for a mirror it holds.
            out["folders"] = self.held_folders(org)
        if self.software is not None:
            out["software"] = self.software.status()
        return out

    def _resources(self, sampled: dict) -> dict:
        """The machine resources with the disk meter on the pool (where the
        VMs' disks are), not the host service container's / (auto-6ojyn)."""
        try:
            size, free = self.capacity.measures.pool_bytes()
        except (OSError, ValueError, AttributeError, IndexError, subprocess.CalledProcessError):
            return sampled
        gib = 1024 ** 3
        return {**sampled, "disk_free_gb": round(free / gib, 1), "disk_total_gb": round(size / gib, 1)}

    def held_folders(self, org: str) -> dict:
        """``{folder_id: {generation, manifest_sha256}}`` of *org*'s folders
        whose current-version image this host holds (vmlife.folder_image,
        the fleet runtime's)."""
        held = {}
        for _org, folder_id in sorted(_org_folders(org)):
            image = self.life.folder_image(org, folder_id)
            if image:
                held[folder_id] = {"generation": image["generation"],
                                   "manifest_sha256": image["manifest_sha256"]}
        return held

    def resources(self, org: str | None, heartbeat=lambda session: None) -> dict:
        """``GET /api/machine/resources``: each running VM of organization
        *org* (its grant's), with its CPU counter, the guest's memory in use
        from *heartbeat(session)* (the latest heartbeat body, or None), and
        its disk."""
        from pathlib import Path

        from tools.dashboard import cgroup_sample

        now = self.clock()
        vms = {}
        for vm in self.life.status():
            if not vm.get("running"):
                continue
            name = vm["session"]
            record = self.session(name) or {}
            if (record.get("grant") or {}).get("org") != org:
                continue
            usec = cgroup_sample.read_stat_field(
                Path(self.life.cgroup_parent) / vm["vmid"] / "cpu.stat", "usage_usec")
            disk_at, disk = self._vm_disk(name, vm, record, now)
            vms[name] = {"vmid": vm["vmid"], "cpu_ns": usec * 1000,
                         "mem_bytes": (heartbeat(name) or {}).get("mem_used_bytes"),
                         "disk": disk, "disk_sampled_at": disk_at}
        return {"sampled_at": now, "vms": vms}

    def _vm_disk(self, name: str, vm: dict, record: dict, now: float) -> tuple[float, dict]:
        """``zfs used`` of the VM's session disk, scratch disk and root
        clone, read again when the fast disk clock is due (young sessions
        every 60 s, older ones every 300 s, as the resource monitor)."""
        from tools.dashboard import cgroup_sample

        key = (name, vm["vmid"])
        young, old = cgroup_sample.DISK_FAST_CADENCE
        interval = young if now - record["created_at"] < cgroup_sample.DISK_YOUNG_AGE_S else old
        kept = self._disk.get(key)
        if kept is not None and now - kept[0] < interval:
            return kept
        disks = vm["disks"]
        # The session card's component names (sessions.js renders only those).
        names = {"run_dir": disks["session"], "nested_docker": disks["scratch"],
                 "container_fs": disks["root"]}
        out = self.life.run(["zfs", "get", "-Hp", "-o", "name,value", "used", *names.values()]).stdout
        used = dict(line.split("\t") for line in out.splitlines() if line)
        components = {k: int(used[ds]) for k, ds in names.items()}
        self._disk[key] = (now, {"components": components, "total": sum(components.values())})
        return self._disk[key]

    def sessions(self) -> list[str]:
        """The sessions with a record here."""
        try:
            names = os.listdir(self._path("session"))
        except FileNotFoundError:
            return []
        return sorted(n[:-5] for n in names if n.endswith(".json"))

    def save_session(self, name: str, record: dict) -> None:
        self._write_json(self._path("session", f"{name}.json"), record)

    def _op_path(self, grant_id: str, operation_id: str) -> str:
        """The operation record, keyed by (grant_id, operation_id) (§3.1)."""
        key = hashlib.sha256(f"{grant_id}\0{operation_id}".encode()).hexdigest()[:40]
        return self._path("ops", f"{key}.json")

    def _answered(self, grant_id: str, operation_id: str) -> dict | None:
        try:
            doc = self._read_json(self._op_path(grant_id, operation_id))
        except RecordUnreadable as exc:
            # Never run the operation again: a repeat could boot a second VM (P9).
            logger.error("hostsvc: %s; refusing the repeated operation", exc)
            return {"status": 500, "body": {"refusal": RECORD_UNREADABLE, "error": str(exc)}}
        if doc is None or self.clock() - doc.get("at", 0) > OP_TTL_S:
            return None
        return doc

    def _remember(self, grant_id: str, operation_id: str, status: int, body: dict) -> None:
        # Refusals a retry could not change are remembered, so a repeat is
        # answered the same; a start failure, a full host, an unreadable
        # capacity history or measurement is not, so a retry may try again.
        if body.get("refusal") not in ("start-failed", "host-at-capacity",
                                       "capacity-history-unreadable", "capacity-unmeasurable"):
            self._write_json(self._op_path(grant_id, operation_id),
                             {"status": status, "body": body, "at": self.clock()})

    # ---- the grant on every request (P3) ---------------------------------
    def authorize(self, name: str, caller, *, quiet: bool = False) -> tuple[dict | None, JSONResponse | None]:
        """The session's record, when *caller* may act on it: the stored
        grant still verifies for this host and the caller created it.

        A refused grant is logged, unless *quiet*: a list path asks about
        every session here and skips the caller's others (auto-kiet7)."""
        try:
            record = self.session(name)
        except RecordUnreadable as exc:
            logger.warning("hostsvc: %s", exc)
            return None, _refuse(RECORD_UNREADABLE, 500, str(exc))
        if record is None:
            return None, _refuse(NO_SUCH_SESSION, 404, name or "no session named")
        try:
            session_grant.verify(record["grant"], host_machine_pub=self.host_for(record["grant"]),
                                 check_expiry=False)
        except session_grant.GrantRefused as exc:
            if not quiet:
                logger.warning("hostsvc %s refused: %s: %s", name, exc.code, exc.detail)
            return None, _refuse(exc.code, 403, exc.detail)
        try:
            # The grant is the caller's own: its persona is the one the
            # organization hello proved. Membership is checked at start and
            # resume only: removing a member does not stop its sessions
            # (R-NOSTOP).
            session_grant.check_caller(record["grant"], persona=getattr(caller, "persona", None))
        except session_grant.GrantRefused as exc:
            if not quiet:
                logger.warning("hostsvc %s refused: %s: %s", name, exc.code, exc.detail)
            return None, _refuse(exc.code, 403, exc.detail)
        if caller is None or caller.machine_pub != record["caller"]:
            return None, _refuse(NOT_OWNER, 403, "only the dashboard that created this session")
        if caller.org != record["grant"].get("org"):
            # An organization caller acts only in the organization the
            # session's grant names (the org hello proved its organization).
            return None, _refuse(WRONG_ORG, 403, "this session belongs to another organization")
        return record, None

    # ---- create ----------------------------------------------------------
    def begin(self, launch: dict, caller) -> tuple[int, dict] | None:
        """Decide a create from its launch part, before any bundle byte is
        taken: an answer ``(status, body)``, or None to take the bundle.
        The grant is verified before anything else, a cached answer
        included (P9). Blocking."""
        operation_id = launch.get("operation_id")
        if not isinstance(operation_id, str) or not _OP_RE.fullmatch(operation_id):
            return 400, {"refusal": BAD_REQUEST, "error": "operation_id must be 32 lowercase hex"}
        try:
            grant = session_grant.verify(launch.get("grant"),
                                         host_machine_pub=self.host_for(launch.get("grant")),
                                         check_expiry=True, now=int(self.clock()))
        except session_grant.GrantRefused as exc:
            # Every refusal, for the operator: its code and reason (an
            # expired one names the window and this host's time,
            # auto-9dgsv), never the grant (auto-1r48d).
            logger.warning("hostsvc create refused: %s: %s", exc.code, exc.detail)
            return 403, {"refusal": exc.code, "error": exc.detail}
        if self.is_revoked(grant):
            return 403, {"refusal": GRANT_REVOKED, "error": "this grant was revoked on this host"}
        try:
            # The caller's own grant (auto-yhsbs.6, Q9, T7). The caller's
            # membership was decided at its org hello, and only there.
            session_grant.check_caller(grant, persona=getattr(caller, "persona", None))
        except session_grant.GrantRefused as exc:
            logger.warning("hostsvc create refused: %s: %s", exc.code, exc.detail)
            return 403, {"refusal": exc.code, "error": exc.detail}
        if caller is None or caller.machine_pub != grant["dashboard_machine_pub"]:
            # The grant names the dashboard its relays go to: the creator.
            return 403, {"refusal": NOT_OWNER, "error": "the grant names another dashboard"}
        if caller.org != grant.get("org"):
            return 403, {"refusal": WRONG_ORG,
                         "error": "the grant is for another organization than the caller's"}
        # Every folder the create names is of the grant's organization
        # (security review, auto-xdfmq; as folder_routes refuses another
        # organization's folder): its image is attached and mounted for this
        # session (vmlife._folder_drives).
        from tools.network.shared_folders import paths as folder_paths

        for folder in launch.get("folders") or []:
            if folder.get("org") != grant["org"]:
                return 403, {"refusal": WRONG_ORG,
                             "error": "a folder of another organization than the grant's"}
            try:
                folder_paths.folder_root(folder["org"], folder.get("folder_id"))
            except ValueError as exc:
                return 400, {"refusal": BAD_REQUEST, "error": str(exc)}
        answered = self._answered(grant["grant_id"], operation_id)
        if answered is not None:
            body = answered["body"]
            if answered["status"] == 202:
                # The session the first answer started (P9), in the shape
                # the dashboard's own repeated create has.
                body = {**body, "repeated": True}
            return answered["status"], body
        key = (grant["grant_id"], operation_id)
        with self._lock:
            upload = self._inflight.get(key)
        if upload is not None:
            if launch.get("repeat") is True:
                # Asked again by operation while its bundle still arrives: the
                # answer is that upload's (auto-q3p11).
                return JOIN, upload
            return 409, {"refusal": OPERATION_IN_FLIGHT,
                         "error": "this operation's bundle is still arriving"}
        if launch.get("repeat") is True:
            # Asked by operation only, and this host never had it: nothing is
            # allocated; the caller sends the bundle (auto-rmwim).
            return 409, {"refusal": OPERATION_UNKNOWN,
                         "error": "this host has no record of that operation"}
        name = grant["session"]
        refusal = None
        if launch.get("session") not in (None, name):
            refusal = 400, {"refusal": SESSION_MISMATCH, "error": "the grant names another session"}
        try:
            existing = self.session(name)
        except RecordUnreadable as exc:
            logger.warning("hostsvc: %s", exc)
            return 500, {"refusal": RECORD_UNREADABLE, "error": str(exc)}
        # A stopped session's kept record does not hold its name. A create
        # whose grant has resume_of resumes it (graph://c3bb7668-cbf task 2):
        # only the session's own STOPPED record, under the grant it names,
        # on its kept disk.
        live = existing is not None and not existing.get("stopped")
        resumes = None
        if refusal is None and grant.get("resume_of") is not None and existing is not None:
            # The prior record is the caller's own, checked as every request
            # to an existing session is (authorize: its stored grant, its
            # creator's machine, persona and organization; §6.5).
            _record, refused = self.authorize(name, caller)
            if refused is not None:
                refusal = refused.status_code, json.loads(refused.body)
        if refusal is None and grant.get("resume_of") is not None:
            if existing is None or not existing.get("stopped") \
                    or existing["grant"]["grant_id"] != grant["resume_of"] \
                    or existing["grant"]["disk"]["session_disk_id"] \
                    != grant["disk"]["session_disk_id"]:
                refusal = 409, {"refusal": NOT_RESUMABLE,
                                "error": f"{name} has no stopped session here under that grant "
                                         "and disk to resume"}
            elif self.is_revoked(existing["grant"]):
                # A resume is a use of the grant it resumes: a revoked one is
                # refused, as create refuses it (auto-vpom7, §10.4).
                refusal = 403, {"refusal": GRANT_REVOKED,
                                "error": "the grant this resumes was revoked on this host"}
            else:
                resumes = existing
        if refusal is None and live and existing["grant"]["grant_id"] != grant["grant_id"]:
            refusal = 409, {"refusal": "session-exists",
                            "error": f"{name} runs here under another grant"}
        if refusal is None and not self.golden(grant):
            refusal = 409, {"refusal": IMAGE_UNAVAILABLE,
                            "error": f"no golden disk for {grant['image']}"}
        # A second create under the same grant while its VM starts or runs is
        # that VM (P9); every other create is a new VM and is admitted by the
        # capacity rule (§6.3, §10.2), a create after a kill included.
        same_vm = live and existing["grant"]["grant_id"] == grant["grant_id"] \
            and existing.get("phase", "started") in ("preparing", "started")
        if refusal is None and not same_vm:
            # A launch the operator pinned to this host is admitted when it
            # physically fits (capacity's named rule, ruling 2026-11-30).
            full = self.capacity.check(grant["workspace"], named=launch.get("named") is True)
            if full is not None:
                refusal = (409 if full["refusal"] == "host-at-capacity" else 500), full
        if refusal is not None:
            self._remember(grant["grant_id"], operation_id, *refusal)
            return refusal
        if not same_vm:
            # ALLOCATED (§5.1, §10.1): the host knows the session from the
            # moment it accepts the grant, before the bundle arrives, so a
            # reconcile during the upload finds it (I9). The token lets only
            # this create abandon it.
            launch["allocation"] = secrets.token_hex(8)
            self.save_session(name, {"grant": grant, "caller": caller.machine_pub,
                                     "phase": "allocated", "allocation": launch["allocation"],
                                     "created_at": self.clock(),
                                     # A resume that does not start puts this back.
                                     **({"resumes": resumes} if resumes else {})})
        with self._lock:
            self._inflight[key] = _Upload(name)
        return None

    def upload_done(self, launch: dict) -> None:
        """The create's upload ended (finished, refused or abandoned): a
        repeat waiting on it reads the remembered answer."""
        key = (launch["grant"]["grant_id"], launch["operation_id"])
        with self._lock:
            upload = self._inflight.pop(key, None)
        if upload is not None:
            upload.done.set()

    def abort_uploads(self, name: str) -> int:
        """Abort every create whose bundle is still arriving for session
        *name* (a kill: auto-q3p11); returns how many."""
        with self._lock:
            uploads = [u for u in self._inflight.values() if u.session == name]
        for upload in uploads:
            upload.aborted.set()
        return len(uploads)

    def abandon(self, launch: dict) -> None:
        """A create whose bundle never arrived whole: its allocation, if it
        is still this create's, is forgotten (nothing started under it)."""
        name = (launch.get("grant") or {}).get("session")
        try:
            record = self.session(name) if isinstance(name, str) else None
        except RecordUnreadable as exc:
            logger.error("hostsvc: not abandoning %s: %s", name, exc)
            return
        if record is not None and record.get("phase") == "allocated" \
                and not record.get("stopped") \
                and launch.get("allocation") and record.get("allocation") == launch["allocation"]:
            # A session killed during its upload keeps its STOPPED record.
            self._forget(name)

    def bundle_upload(self, launch: dict) -> str:
        """Where the bundle of an accepted create is written as it arrives:
        one file per request, so two requests never write the same file
        (auto-q3p11: two uploads of one operation interleaved in one)."""
        name = launch["grant"]["session"]
        path = self._path("bundle", f"{name}.{launch['operation_id']}.{secrets.token_hex(6)}.part")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with self._lock:
            upload = self._inflight.get((launch["grant"]["grant_id"], launch["operation_id"]))
            if upload is not None:
                upload.path = path
        return path

    def received(self, name: str) -> int | None:
        """The bytes of *name*'s bundle this host has received so far, while
        it arrives (auto-d5d6g): what the uploading dashboard shows, measured
        where it lands, not where it was handed to the network."""
        with self._lock:
            paths = [u.path for u in self._inflight.values() if u.session == name and u.path]
        for path in paths:
            try:
                return os.path.getsize(path)
            except OSError:
                continue
        return None

    def finish(self, launch: dict, caller, upload: str, sha256: str) -> tuple[int, dict]:
        """Complete a create whose bundle was written to *upload* (with its
        *sha256* taken as it arrived). Blocking."""
        grant = launch["grant"]
        operation_id = launch["operation_id"]
        with self._lock:
            answered = self._answered(grant["grant_id"], operation_id)
            if answered is not None:       # the same operation finished meanwhile
                _unlink(upload)
                return answered["status"], answered["body"]
            status, body = self._finish(launch, caller, upload, sha256)
            self._remember(grant["grant_id"], operation_id, status, body)
            return status, body

    def _finish(self, launch: dict, caller, upload: str, sha256: str) -> tuple[int, dict]:
        grant = launch["grant"]
        name = grant["session"]
        if sha256 != launch.get("bundle_sha256") or _file_sha256(upload) != sha256:
            # The stream's hash, and the stored file's own: the file is what
            # the guest gets (auto-q3p11).
            _unlink(upload)
            self.abandon(launch)
            return 400, {"refusal": BUNDLE_MISMATCH, "error": "the bundle is not the one named"}
        existing = self.session(name) or {}
        if existing.get("stopped"):
            # Stopped while this bundle arrived: no VM for it (auto-q3p11:
            # SJC-4 built one for a killed session and overwrote its STOPPED
            # record).
            _unlink(upload)
            return 409, {"refusal": SESSION_STOPPED,
                         "error": f"{name} was stopped while its bundle arrived"}
        bundle_path = self._path("bundle", f"{name}.tar")
        os.replace(upload, bundle_path)
        record = {"grant": grant, "caller": caller.machine_pub, "bundle": bundle_path,
                  "bundle_sha256": sha256, "created_at": existing.get("created_at", self.clock()),
                  "phase": "preparing",
                  **({"resumes": existing["resumes"]} if existing.get("resumes") else {})}
        if existing.get("phase", "started") == "started" and not existing.get("stopped"):
            # The VM this grant started: its start-sequence marks stay.
            record = {**existing, **record, "phase": "started"}
        self.save_session(name, record)
        try:
            vm = self.life.start(
                session=name, golden=self.golden(grant), vcpu=grant["size"]["vcpu"],
                mem_mib=grant["size"]["mem_mib"], session_gib=grant["disk"]["session_gib"],
                session_disk_id=grant["disk"]["session_disk_id"],
                scratch_gib=grant["disk"]["scratch_gib"], folders=launch.get("folders"),
                platform=(launch.get("platform") or {}).get("mount"),
                resume=grant.get("resume_of") is not None)
        except HostError as exc:
            if record["phase"] == "preparing":
                # Nothing runs under this grant: no record of a session (P7:
                # the refusal is typed and goes back to the dashboard).
                self._forget(name)
            status = 409 if exc.code in (IMAGE_UNAVAILABLE, "session-disk-in-use",
                                         SESSION_DISK_LOST) else 500
            return status, {"refusal": exc.code, "error": exc.detail}
        if record["phase"] == "preparing":
            started = {k: v for k, v in record.items() if k != "resumes"}
            self.save_session(name, {**started, "phase": "started"})
        logger.info("hostsvc create %s grant=%s vm=%s", name, grant["grant_id"], vm.get("vmid"))
        # "repeated" is the dashboard's own create's word for "this is the
        # session an earlier create started" (server.api_session_create).
        return 202, {"session": name, "vm_state": vm_state(vm), "vmid": vm.get("vmid"),
                     **({"repeated": True} if vm.get("already_running") else {})}

    def _forget(self, name: str) -> None:
        """Nothing runs under this create: its record goes, or, for a resume,
        the STOPPED record it resumed is back (so the resume can be asked
        again)."""
        try:
            resumed = (self.session(name) or {}).get("resumes")
        except RecordUnreadable:
            resumed = None
        _unlink(self._path("bundle", f"{name}.tar"))
        if resumed:
            self.save_session(name, resumed)
        else:
            _unlink(self._path("session", f"{name}.json"))

    # ---- kill, vm ----------------------------------------------------------
    def kill(self, name: str, *, reason: str = "stopped", guests=None) -> tuple[int, dict]:
        """Stop the VM, keeping its session disk. The record stays, STOPPED
        (resume needs it), and a repeated kill returns the same answer: the
        shape of the dashboard's own kill when it has stopped a session
        (``{status: "killed", id}``), with the VM's state and kept disk.
        *reason* is what ``/vm`` reports for the stop.

        The guest is asked to shut down first (Contract V's shutdown: the
        harness stopped, the disks synced), through *guests*
        (``guest_link.GuestLinks``); the teardown follows once Firecracker
        has exited, or at once when the guest does not answer or the grace
        period passes (the forced stop)."""
        aborted = self.abort_uploads(name)
        if aborted:
            logger.info("hostsvc kill %s: aborted %d bundle upload(s) in flight", name, aborted)
        record = self.session(name)
        if record is not None and record.get("stopped"):
            return 200, record["stopped"]
        if record is not None:
            # Stopping, from here until the stop is recorded: the supervisor
            # does not take this VM's exit for a failure (auto-b3fke follow-up:
            # SJC-3 2026-11-30 19:47, a forced stop of an unresponsive guest
            # was recorded vm-exited, and the restart never relaunched).
            record = {**record, "stopping": reason}
            self.save_session(name, record)
        worktrees = None
        if guests is not None and self.life.running(name):
            worktrees = self._worktrees_at_stop(name, record or {}, guests)
            self._shutdown_guest(name, guests)
        try:
            out = self.life.stop(name)
        except HostError as exc:
            if exc.code == "no-such-session":
                out = {"session": name, "stopped": True}     # nothing was running
            else:
                if record is not None:
                    record.pop("stopping", None)
                    self.save_session(name, record)
                return 500, {"refusal": exc.code, "error": exc.detail}
        answer = {"status": "killed", "id": name, "vm_state": "STOPPED",
                  **({"kept": out["kept"]} if out.get("kept") else {})}
        if record is not None:
            _unlink(record.get("bundle") or "")
            record.pop("stopping", None)
            stopped = {**answer, **({"worktrees": worktrees} if worktrees is not None else {})}
            self.save_session(name, {**record, "bundle": None, "stopped": stopped,
                                     "stopped_reason": reason})
        return 200, answer

    def reclaim_plan(self, caller, tier: str) -> tuple[int, dict]:
        """``GET /api/machine/reclaim?tier=`` (auto-gpenb): what reclaiming
        *tier* on this host would take, as *caller* sees it: the shared items
        beyond the safe tier (collect.py's plan; the safe tier collects on its
        own), whether the caller may reclaim them (the host's owner in the
        caller's organization), and the caller's own stopped sessions holding
        a disk, each with its worktree status at the stop."""
        from tools.fleet.hostsvc import collect

        if tier not in collect.TIERS[1:]:
            return 400, {"error": f"tier is one of {', '.join(collect.TIERS[1:])}"}
        tiers = collect.TIERS[1:collect.TIERS.index(tier) + 1]
        shared = []
        if self.collectors is not None:
            shared = [{k: v for k, v in item.items() if k != "action"}
                      for item in self.collectors.plan(tiers, getattr(caller, "org", None) or "-")]
        sessions = []
        for name, record in self.records():
            if not record.get("stopped") or not record["stopped"].get("kept"):
                continue
            mine, refused = self.authorize(name, caller, quiet=True)
            if refused is not None:
                continue
            kept = record["stopped"]["kept"]
            used = self.life.run(["zfs", "get", "-Hp", "-o", "value", "used", kept], check=False)
            sessions.append({"session": name, "workspace": record["grant"].get("workspace"),
                             "disk": kept, "bytes": int(used.stdout.strip() or 0)
                             if used.returncode == 0 else None,
                             "worktrees": record["stopped"].get("worktrees")})
        org = getattr(caller, "org", None)
        runs = self.collectors.status()["runs"] if self.collectors is not None else []
        last = next((r for r in reversed(runs) if r.get("trigger") == "reclaim"
                     and r.get("org") == org), None)
        return 200, {"tier": tier, "owner": self._owns(caller), "shared": shared,
                     "sessions": sessions,
                     "reclaim": {"running": org in self._reclaiming, "last": last}}

    def reclaim(self, caller, tier: str) -> tuple[int, dict]:
        """``POST /api/machine/reclaim {tier}``: collect the shared items of
        *tier* and those below it; the host's owner only (session disks are
        each member's own: :meth:`discard`)."""
        from tools.fleet.hostsvc import collect

        if tier not in collect.TIERS[1:]:
            return 400, {"error": f"tier is one of {', '.join(collect.TIERS[1:])}"}
        if not self._owns(caller):
            logger.warning("hostsvc reclaim refused: %s is not this host's owner in %s",
                           getattr(caller, "persona", None), getattr(caller, "org", None))
            return 403, {"refusal": NOT_HOST_OWNER,
                         "error": "only the operator who added this host reclaims its shared space"}
        if self.collectors is None:
            return 503, {"error": "this host has no collectors"}
        org = caller.org
        with self._lock:
            if org in self._reclaiming:
                return 409, {"refusal": RECLAIM_RUNNING, "error": "a reclaim is running"}
            self._reclaiming.add(org)
        tiers = collect.TIERS[:collect.TIERS.index(tier) + 1]

        def run():
            # Destroying hundreds of GiB outlasts any one call: the answer is
            # 202, and GET /api/machine/reclaim reports it running, then its
            # record (collect.json).
            try:
                self.collectors.run(tiers, trigger="reclaim", org=org)
            except Exception:
                logger.warning("hostsvc reclaim failed", exc_info=True)
            finally:
                with self._lock:
                    self._reclaiming.discard(org)

        threading.Thread(target=run, name=f"reclaim-{org[:12]}", daemon=True).start()
        return 202, {"started": True, "tiers": list(tiers)}

    def _owns(self, caller) -> bool:
        if caller is None or self.host_owner is None or not getattr(caller, "persona", None):
            return False
        try:
            return self.host_owner(caller.org) == caller.persona
        except Exception:
            logger.warning("hostsvc: the host's owner could not be read", exc_info=True)
            return False

    def discard(self, name: str, caller) -> tuple[int, dict]:
        """``POST /api/session/{s}/discard`` (auto-gpenb): destroy a STOPPED
        session's kept disk and forget its record, so it can never resume.
        Only the caller who may act on the session (:meth:`authorize`: its
        stored grant, creator's machine, persona and organization), so a
        member reclaims only their own sessions' disks; never a running one
        or one whose resume is arriving."""
        from tools.fleet.hostsvc.vmlife import DISK_ROOT

        record, refused = self.authorize(name, caller)
        if refused is not None:
            return refused.status_code, json.loads(refused.body)
        if not record.get("stopped") or self.life.running(name):
            return 409, {"refusal": SESSION_NOT_STOPPED, "error": f"{name} is not stopped"}
        with self._lock:
            arriving = any(u.session == name for u in self._inflight.values())
        if arriving:
            return 409, {"refusal": OPERATION_IN_FLIGHT, "error": f"a resume of {name} is arriving"}
        kept = record["stopped"].get("kept")
        freed = 0
        if kept:
            if not kept.startswith(DISK_ROOT + "/") or kept.count("/") != DISK_ROOT.count("/") + 1:
                return 500, {"refusal": RECORD_UNREADABLE, "error": f"{name}'s kept disk is {kept!r}"}
            used = self.life.run(["zfs", "get", "-Hp", "-o", "value", "used", kept], check=False)
            if used.returncode == 0:
                freed = int(used.stdout.strip() or 0)
                r = self.life.run(["zfs", "destroy", "-r", kept], check=False)
                if r.returncode != 0:
                    return 500, {"refusal": "discard-failed", "error": (r.stderr or "").strip()}
        _unlink(self._path("session", f"{name}.json"))
        logger.info("hostsvc discard %s: its kept disk %s destroyed (%d bytes)", name, kept, freed)
        return 200, {"discarded": name, "disk": kept, "freed": freed}

    def _worktrees_at_stop(self, name: str, record: dict, guests) -> list[dict] | None:
        """Each writable clone's worktree status as the guest reports it
        before it shuts down (auto-gpenb): what a reclaim's preview shows of a
        stopped disk (unlanded commits, uncommitted changes) without booting
        it. None when the guest does not answer; then the preview says
        unknown."""
        import tarfile

        from tools.fleet.hostsvc.start_sequence import launch_doc

        try:
            repos = launch_doc(record.get("bundle") or "").get("repos") or []
        except (OSError, ValueError, KeyError, tarfile.TarError):
            return None
        out = []
        for entry in repos:
            if not isinstance(entry, dict) or not entry.get("session_branch"):
                continue
            branch = str(entry["ref"]).removeprefix("refs/heads/")
            refs = {"path": entry["mount"], "base": f"refs/remotes/origin/{branch}",
                    "branch": entry["session_branch"]}       # as runtime_api's git_refs
            try:
                status = guests.request(name, "worktree.status", refs, timeout=WORKTREE_AT_STOP_S)
            except (GuestRefused, OSError) as exc:
                logger.info("hostsvc kill %s: no worktree status before the stop (%s)", name, exc)
                return None
            out.append({"repo": PurePosixPath(str(entry.get("path") or "")).stem,
                        "ahead": status.get("ahead"), "pending": status.get("pending"),
                        "dirty": status.get("dirty"), "dirty_files": status.get("dirty_files"),
                        "at": self.clock()})
        return out

    def revoke(self, caller, *, grant_ids=None, persona_pub=None, reason=None) -> None:
        """``POST /api/host/grants/revoke`` (§10.2, §6.5: "a dashboard revokes
        its own grants"; the host knows a grant's owner only through its
        session records). The grants of the caller's sessions here
        (:meth:`authorize`: its machine, persona and organization) that are
        one of *grant_ids*, or name *persona_pub*, join this host's revoked
        grants (host-local, never synced, kept across restarts; create and the
        relay check them on every call). The route then stops every session
        under a revoked grant (:func:`stop_revoked`).

        A named grant id with no session here yet is revoked too, under the
        caller's own issuer key (its machine, persona and organization), so a
        later create naming it is refused; keyed by issuer, a caller can block
        only grants it issued (coordinator ruling on auto-vpom7 (b))."""
        wanted = set(grant_ids or ())
        grants = []
        for name in self.sessions():
            record, refused = self.authorize(name, caller, quiet=True)
            if refused is not None:
                continue                   # not this caller's (machine, persona, org)
            grant = record["grant"]
            if grant["grant_id"] in wanted or grant["persona_pub"] == persona_pub:
                grants.append(grant)
        if caller is not None:
            found = {g["grant_id"] for g in grants}
            grants += [{"grant_id": grant_id, "dashboard_machine_pub": caller.machine_pub,
                        "persona_pub": caller.persona, "org": caller.org}
                       for grant_id in sorted(wanted - found)]
        # Recorded before any VM is stopped, so the relay refuses at once.
        self._revoke_grants(grants, reason)

    def _revoked_path(self) -> str:
        return os.path.join(self.state_dir, REVOKED_FILE)

    def _revoked_grants(self) -> dict:
        """This host's revoked grants, {grant_id: {reason, issuer}}: read from
        its state directory once, then kept in memory (rewritten on revoke)."""
        if self._revoked is None:
            try:
                with open(self._revoked_path()) as fh:
                    self._revoked = json.load(fh)
            except FileNotFoundError:
                self._revoked = {}
        return self._revoked

    def is_revoked(self, grant: dict) -> bool:
        """Whether *grant* was revoked on this host by its own issuer (create
        and the relay check it on every call)."""
        return _revoked_key(grant) in self._revoked_grants()

    def _revoke_grants(self, grants: list, reason) -> None:
        """Add *grants* to this host's revoked grants, each with its issuer, in
        memory and in a file in the state directory (host-local, never synced),
        so they survive a restart."""
        with self._lock:
            held = self._revoked_grants()
            for grant in grants:
                # Keyed by issuer and grant id: grant ids are chosen by their
                # dashboard, so one dashboard's revocation never replaces
                # another's under the same id (security re-review). A grant
                # is revoked once: a repeat leaves the first record as it is.
                held.setdefault(_revoked_key(grant), {"reason": reason, "grant_id": grant["grant_id"],
                                                      "issuer": _issuer(grant)})
            # Written whole beside it and renamed into place: a write cut off
            # midway never leaves a truncated store that fails every lookup.
            self._write_json(self._revoked_path(), held)

    def _shutdown_guest(self, name: str, guests) -> bool:
        """Ask the guest to shut down and wait for its VM to end, all within
        one deadline, SHUTDOWN_GRACE_S from now; False when the guest did not
        answer or the VM did not end by then (the caller forces the stop)."""
        asked = self.clock()
        deadline = asked + SHUTDOWN_GRACE_S
        try:
            guests.request(name, "shutdown", {"grace_s": SHUTDOWN_GRACE_S}, timeout=SHUTDOWN_GRACE_S)
        except (GuestRefused, OSError) as exc:
            logger.info("hostsvc kill %s: guest did not shut down (%s); forced stop", name, exc)
            return False
        while self.life.running(name):
            if self.clock() >= deadline:
                logger.info("hostsvc kill %s: VM still running %ss after the shutdown request; forced stop",
                            name, SHUTDOWN_GRACE_S)
                return False
            self.sleep(0.2)
        logger.info("hostsvc kill %s: the guest shut down (harness stopped, disks synced) in %.1fs",
                    name, self.clock() - asked)
        return True

    def vm(self, name: str, control=None, silent_since: float | None = None) -> dict:
        """``{vm_state, reason, boot_id, guest_pub, setup, folders}`` (contract S):
        from the session's record, the skeleton's record and, once the guest
        has said hello, its control connection (*control*,
        ``guest_link.Control``; never opened here). *silent_since*: when an
        unresponsive guest was last heard (``GuestLinks.silent_since``)."""
        record = self.session(name) or {}
        # No guest to answer heartbeats yet (or any more): not unresponsive.
        none = {"boot_id": None, "guest_pub": None, "setup": None, "archive_ready": False,
                "responsive": True, "since": None, "folders": {}}
        if record.get("stopped"):
            return {"vm_state": "STOPPED", "reason": record.get("stopped_reason") or "stopped",
                    **none}
        if record.get("phase") in ("allocated", "preparing"):
            # §5.1: grant accepted, the bundle arriving (ALLOCATED); the
            # disks, tap and jail being made (PREPARING).
            received = self.received(name) if record["phase"] == "allocated" else None
            return {"vm_state": record["phase"].upper(), "reason": None, **none,
                    **({"received_bytes": received} if received is not None else {})}
        found = next((v for v in self.life.status() if v.get("session") == name), None)
        if found is None:
            return {"vm_state": "STOPPED", "reason": "no VM", **none}
        state = vm_state(found, control)
        events = control.events if control is not None else {}
        failed = record.get("failed")
        setup = None
        if "setup.exited" in events:
            setup = {"phase": "exited", "exit_code": events["setup.exited"].get("code"),
                     "log_tail": events["setup.exited"].get("log_tail")}
        reason = None
        if control is not None and "harness.exited" in events and state != "RUNNING":
            reason = f"harness exited with {events['harness.exited'].get('code')}"
        if silent_since is not None:
            reason = unresponsive_reason(silent_since)
        if failed:
            # The start sequence failed (start_sequence): persisted, so a
            # dashboard that reconnects reads it here.
            state, reason = "FAILED", f"{failed['phase']}: {failed['reason']}"
        hello = events.get("hello") or {}
        return {"vm_state": state, "reason": reason, "boot_id": hello.get("boot_id"),
                "guest_pub": hello.get("guest_pub"), "setup": setup,
                # auto-gpenb: an archive boot (no harness) is ready to export
                # once this boot applied its bundle.
                "archive_ready": bool(hello.get("boot_id"))
                                 and record.get("archive_boot_id") == hello.get("boot_id"),
                # auto-2uxol.7: whether the guest answers its heartbeats, and
                # since when (epoch seconds) it has not.
                "responsive": silent_since is None,
                "since": None if silent_since is None else round(wall_clock(silent_since), 3),
                # auto-rwlxn: the image each folder drive was attached with at
                # start or resume (a placeholder drive holds none).
                "folders": {f["folder_id"]: {"generation": f["generation"],
                                             "manifest_sha256": f["manifest_sha256"]}
                            for f in found.get("folders", []) if f["image"]}}


def wall_clock(monotonic_at: float) -> float:
    """The epoch time of a ``time.monotonic()`` instant."""
    return time.time() - (time.monotonic() - monotonic_at)


def unresponsive_reason(silent_since: float) -> str:
    """§7 "Guest stops answering": the reason /vm and vm.state carry, with
    the wall-clock time the guest was last heard (*silent_since* is
    ``time.monotonic()``)."""
    at = wall_clock(silent_since)
    return ("guest-unresponsive: no heartbeat since "
            + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)))


def vm_state(vm: dict, control=None) -> str:
    """The §5.1 state: a VM whose unit is gone is FAILED; one that is up is
    BOOTING until the guest's hello (GUEST_READY), and RUNNING while its
    harness has started and not exited since."""
    if not (vm.get("already_running") or vm.get("running", True)):
        return "FAILED"
    if control is None:
        return "BOOTING"
    if "harness.started" in control.events and control.later("harness.started", "harness.exited"):
        return "RUNNING"
    return "GUEST_READY"


# ---- routes ----------------------------------------------------------------

def _caller(request: Request):
    return request.scope.get(remote_api.SCOPE_KEY)


def _unlink(path: str) -> None:
    try:
        if path:
            os.unlink(path)
    except FileNotFoundError:
        pass


class CreateBody(MultipartStream):
    """The create's multipart body (note v11 §10.1), parsed as it streams
    (multipart.MultipartStream): the ``launch`` part first, held whole (it
    is the create JSON); then the ``bundle`` part, passed to ``sink`` as it
    arrives, never held. Parsing pauses after the launch part until the
    caller sets ``sink``, so a create can be answered (a refused grant, a
    repeated operation) before any bundle byte is taken."""

    def __init__(self, content_type: str):
        super().__init__(content_type, "create")
        self.launch: dict | None = None
        self.sink = None
        self.sha = hashlib.sha256()
        self._launch_raw = bytearray()

    def start_part(self, name, filename, headers) -> None:
        first_launch = name == "launch" and self.launch is None
        then_bundle = name == "bundle" and self.launch is not None
        if not (first_launch or then_bundle):
            raise ValueError("create is one launch part, then one bundle part")

    def paused(self) -> bool:
        return self.name == "bundle" and self.sink is None

    def take(self, data: bytes) -> None:
        if self.name == "launch":
            self._launch_raw += data
        else:
            self.sha.update(data)
            self.sink(data)

    def end_part(self) -> None:
        if self.name == "launch":
            doc = json.loads(bytes(self._launch_raw))
            if not isinstance(doc, dict):
                raise ValueError("the launch part is a JSON object")
            self.launch = doc

    def at_end(self) -> None:
        if self.launch is not None and self.sink is None and self.launch.get("repeat") is True:
            return      # a repeat asks by operation only: no bundle (auto-rmwim)
        if self.launch is None or self.sink is None:
            raise ValueError("create needs a launch part and a bundle part")


def build(life, *, host_machine_pub, connector, state_dir: str = STATE_DIR,
          guest_bundle: str | None = None, forward=None, measures=None,
          host_key_for=None, guest_output: str | None = None, software=None,
          collectors=None) -> Starlette:
    """The host service's whole session app, wired: the routes, the guest
    links (*connector*: ``guest_link.VsockConnector(life)`` on a host), the
    event hub, the start sequence on each guest's hello, and the session
    relay (*forward*: the call to a member's dashboard, ``relay.no_channel``
    unless given), and admission (``capacity.Capacity`` over *measures*:
    the live ``capacity.Measures`` unless given). When the app is served, its
    lifespan reopens every running session's relay and guest watch
    (:func:`reopen_sessions`), samples the host for the capacity rule, and
    runs *collectors* (collect.Collectors) at start and on their schedule."""
    from tools.fleet.hostsvc import events as host_events
    from tools.fleet.hostsvc import guest_link, relay as host_relay, runtime_api, start_sequence
    from tools.fleet.hostsvc import supervise

    from tools.fleet.hostsvc import capacity as host_capacity

    capacity = host_capacity.Capacity(
        measures or host_capacity.Measures(life.run, cgroup_parent=life.cgroup_parent),
        state_dir=os.path.join(state_dir, "capacity"))
    from tools.fleet.hostsvc import software as host_software

    service = SessionService(life, host_machine_pub=host_machine_pub, state_dir=state_dir,
                             capacity=capacity, host_key_for=host_key_for,
                             software=software or host_software.HostSoftware())
    hub = host_events.EventHub(service)
    handlers: list = []

    def on_event(session, name, body):
        hub.guest_event(session, name, body)
        for handler in handlers:
            handler.on_event(session, name, body)

    guests = guest_link.GuestLinks(connector, on_event=on_event)
    relay = host_relay.Relay(service, connector, forward=forward or host_relay.no_channel)
    flow = runtime_api.TranscriptFlow()
    supervisor = supervise.Supervisor(service, guests, hub, relay, flow=flow)
    handlers += [start_sequence.StartSequence(
        service, guests, hub, **({"guest_bundle": guest_bundle} if guest_bundle else {})),
        supervisor]
    from tools.fleet.hostsvc import folder_routes

    # Bound to the fleet runtime once it runs (serve_organizations).
    folders = folder_routes.HostFolders(life, guests)
    service.collectors = collectors
    app = make_app(service, guests, hub, relay, supervisor, flow, guest_output=guest_output,
                   folders=folders, collectors=collectors)
    app.state.service, app.state.guests, app.state.hub = service, guests, hub
    app.state.folders = folders
    app.state.relay, app.state.supervisor = relay, supervisor
    #: The host's organization serving (org_serving.HostOrgServing), set by
    #: the host service once it is built (it is built from this app).
    app.state.serving = None
    return app


async def _collect_forever(collectors) -> None:
    """The safe collectors (collect.py) while the app is served: once at
    start, so after every software update that replaced this service, then
    every COLLECT_INTERVAL_S."""
    import asyncio

    from tools.fleet.hostsvc import collect

    trigger = "start"
    while True:
        try:
            await asyncio.to_thread(collectors.run, ("safe",), trigger=trigger)
        except Exception:
            logger.warning("hostsvc: safe collection failed", exc_info=True)
        trigger = "schedule"
        await asyncio.sleep(collect.COLLECT_INTERVAL_S)


async def _supervise_forever(supervisor) -> None:
    """The supervisor's ticks (supervise.Supervisor.tick) while the app is
    served."""
    import asyncio

    from tools.fleet.hostsvc import supervise

    while True:
        try:
            await asyncio.to_thread(supervisor.tick)
        except Exception:
            logger.warning("hostsvc supervision tick failed", exc_info=True)
        await asyncio.sleep(supervise.TICK_S)


async def _sample_forever(service) -> None:
    """The capacity rule's samples (capacity.Capacity.sample) while the app
    is served, at the resource monitor's RAM cadence."""
    import asyncio

    from tools.dashboard import cgroup_sample

    while True:
        try:
            await asyncio.to_thread(service.capacity.sample, service.running_vms())
        except Exception:
            logger.warning("hostsvc capacity sample failed", exc_info=True)
        await asyncio.sleep(cgroup_sample.default_cpu_interval())


async def reopen_sessions(app) -> list[str]:
    """After a host-service restart (P10: an update must not kill running
    sessions), reopen the relay listener and the guest watch of every
    session its record says is running: recorded, not stopped, and with a
    VM the skeleton reports up. The start sequence does not run again for
    the same boot (started_boot_id). Returns the sessions reopened."""
    import asyncio

    service, guests, relay = app.state.service, app.state.guests, app.state.relay
    # A session whose grant was revoked is stopped, not reopened: its stop
    # failed, or the service did not live to make it (auto-vpom7).
    await asyncio.to_thread(stop_revoked, service, guests=guests, relay=relay,
                            hub=getattr(app.state, "hub", None))
    running = {v["session"] for v in service.life.status() if v.get("running")}
    reopened = []
    for name in service.sessions():
        try:
            record = service.session(name)
        except RecordUnreadable as exc:
            logger.warning("hostsvc: not reopening %s: %s", name, exc)
            continue
        if record is None or record.get("stopped") or name not in running \
                or service.is_revoked(record["grant"]):
            continue                    # a revoked one whose stop failed again stays shut
        guests.watch(name)
        await relay.open(name)
        reopened.append(name)
    return reopened


def stop_session(service: SessionService, name: str, record: dict, *, guests=None,
                 relay=None, hub=None, reason: str = "stopped",
                 shutdown: bool = True) -> tuple[int, dict]:
    """The host's one whole stop of a session's VM, for every caller: the kill
    route, the supervisor when the harness exits (supervise.harness_exited)
    and a removed organization's close-out (org_serving.close_out). The VM
    stopped through SessionService.kill (with *shutdown*, the guest asked to
    shut down first; the supervisor's harness has already exited), then its
    guest watch forgotten, its relay closed and STOPPED published to
    *record*'s creator. A stop that failed leaves a VM that may still run: its
    watch and relay stay. Blocking; callable from any thread (the relay is
    closed on its own loop)."""
    status, body = service.kill(name, reason=reason, guests=guests if shutdown else None)
    if status == 200:
        if guests is not None:
            guests.forget(name)
        if relay is not None:
            relay.close_soon(name)
        if hub is not None:
            hub.vm_state(name, "STOPPED", reason=reason, owner=record["caller"])
    return status, body


def stop_revoked(service: SessionService, *, guests=None, relay=None, hub=None) -> None:
    """Stop every session under a revoked grant that is not stopped yet,
    through the one whole stop (:func:`stop_session`, reason grant-revoked,
    keeping its session disk). Run by the revoke route and when the host
    service starts (reopen_sessions): a stop that failed, or one the service
    did not live to make, is made then (auto-vpom7). Blocking."""
    for name in service.sessions():
        try:
            record = service.session(name)
        except RecordUnreadable as exc:
            logger.warning("hostsvc: %s", exc)     # as reopen_sessions skips one
            continue
        if record is None or record.get("stopped") or not service.is_revoked(record["grant"]):
            continue
        stop_session(service, name, record, guests=guests, relay=relay, hub=hub,
                     reason=GRANT_REVOKED)


def make_app(service: SessionService, guests=None, hub=None, relay=None,
             supervisor=None, flow=None, guest_output: str | None = None,
             folders=None, collectors=None) -> Starlette:
    """The host service's session app: create, kill and vm (C1); with
    *guests* (``guest_link.GuestLinks``), the runtime routes that call the
    guest agent (C2, C3: ``runtime_api``); with *hub* (``events.EventHub``,
    the guests' ``on_event``), ``GET /api/events`` (C3)."""
    import asyncio

    from tools.fleet.hostsvc import events as host_events
    from tools.fleet.hostsvc import runtime_api

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, max_body=None)
    async def create(request: Request):
        caller = _caller(request)
        try:
            body = CreateBody(request.headers.get("content-type", ""))
        except ValueError as exc:
            return _refuse(BAD_REQUEST, 400, str(exc))
        upload, out, mine = None, None, None
        began, received = time.monotonic(), 0
        try:
            async for chunk in request.stream():
                received += len(chunk)
                if mine is not None and mine.aborted.is_set():
                    raise _Aborted()
                await asyncio.to_thread(body.feed, chunk)
                if body.launch is not None and body.sink is None:
                    answer = await asyncio.to_thread(service.begin, body.launch, caller)
                    if answer is not None and answer[0] == JOIN:
                        # A repeat while this operation's bundle still arrives
                        # on another request: its answer (auto-q3p11).
                        await asyncio.to_thread(answer[1].done.wait)
                        answer = await asyncio.to_thread(service.begin, body.launch, caller)
                    if answer is not None:
                        if answer[0] == 202:
                            # A repeat of a create that started its VM: the
                            # watch and relay it may not have reached (P9, L9).
                            await started(answer[1]["session"])
                        # Nothing more of the body is read: the channel drops it.
                        return JSONResponse(answer[1], status_code=answer[0])
                    key = (body.launch["grant"]["grant_id"], body.launch["operation_id"])
                    mine = service._inflight.get(key)
                    upload = service.bundle_upload(body.launch)
                    out = open(upload, "wb")
                    body.sink = out.write
                    await asyncio.to_thread(body.feed, b"")
                if body.finished:
                    break
            if not body.finished:
                raise ValueError("the body ended before its closing delimiter")
        except BaseException as exc:
            # A broken body, or the caller gone mid-upload (cancelled): the
            # partial bundle and this create's allocation go.
            if out is not None:
                out.close()
                _unlink(upload)
            if body.launch is not None and mine is not None:
                logger.warning("hostsvc create %s abandoned: %s after %.1f MiB in %.1fs",
                               body.launch.get("grant", {}).get("session"),
                               type(exc).__name__, received / 2**20, time.monotonic() - began)
                await asyncio.to_thread(service.abandon, body.launch)
                service.upload_done(body.launch)
            if isinstance(exc, _Aborted):
                return _refuse(SESSION_STOPPED, 409, "the session was stopped while its "
                               "bundle arrived")
            if isinstance(exc, (ValueError, UnicodeDecodeError)):
                return _refuse(BAD_REQUEST, 400, str(exc))
            raise
        out.close()
        took = time.monotonic() - began
        logger.info("hostsvc create %s: bundle %.1f MiB in %.1fs (%.2f MiB/s)",
                    body.launch.get("grant", {}).get("session"), received / 2**20, took,
                    received / 2**20 / took if took > 0 else 0.0)
        try:
            status, reply = await asyncio.to_thread(service.finish, body.launch, caller, upload,
                                                    body.sha.hexdigest())
        finally:
            service.upload_done(body.launch)
        if status == 202:
            if hub is not None and not reply.get("repeated"):
                hub.vm_state(reply["session"], reply["vm_state"])
            await started(reply["session"])
        return JSONResponse(reply, status_code=status)

    async def started(name: str) -> None:
        """A session whose VM runs here: its guest watched (hello, events,
        the start sequence) and its relay listening. Both idempotent."""
        if guests is not None:
            guests.watch(name)
        if relay is not None:
            await relay.open(name)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def kill(request: Request):
        name = request.path_params["session"]
        record, refused = await asyncio.to_thread(service.authorize, name, _caller(request))
        if refused is not None:
            return refused
        status, body = await asyncio.to_thread(stop_session, service, name, record,
                                               guests=guests, relay=relay, hub=hub)
        return JSONResponse(body, status_code=status)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True)
    async def reclaim(request: Request):
        caller = _caller(request)
        if request.method == "GET":
            status, body = await asyncio.to_thread(service.reclaim_plan, caller,
                                                   request.query_params.get("tier") or "standard")
            return JSONResponse(body, status_code=status)
        try:
            body = await request.json()
        except ValueError:
            body = None
        tier = body.get("tier") if isinstance(body, dict) else None
        status, answer = await asyncio.to_thread(service.reclaim, caller, tier)
        return JSONResponse(answer, status_code=status)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True)
    async def discard(request: Request):
        status, body = await asyncio.to_thread(service.discard, request.path_params["session"],
                                               _caller(request))
        return JSONResponse(body, status_code=status)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def vm(request: Request):
        name = request.path_params["session"]
        _record, refused = await asyncio.to_thread(service.authorize, name, _caller(request))
        if refused is not None:
            return refused
        control = guests.peek(name) if guests is not None else None
        silent = guests.silent_since(name) if guests is not None else None
        return JSONResponse(await asyncio.to_thread(service.vm, name, control, silent))

    runtime = [] if guests is None else runtime_api.routes(
        service, runtime_api.Runtime(service, guests, flow,
                                     **({"guest_output": guest_output} if guest_output else {})))
    if hub is not None:
        runtime += host_events.routes(hub)
    if folders is not None:
        from tools.fleet.hostsvc import folder_routes

        runtime += folder_routes.routes(service, folders, HOST_CALLERS, WRONG_ORG)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        if relay is not None and guests is not None:
            await reopen_sessions(app)
        if service is not None and getattr(service, "life", None) is not None:
            # A build whose driver died with the container this one replaced
            # (auto-pu3b6): no process will ever finish it.
            from tools.fleet.hostsvc import golden_build
            try:
                await asyncio.to_thread(golden_build.reap_orphans, service.life,
                                        say=lambda m: logger.warning("hostsvc: %s", m))
            except Exception:
                logger.warning("hostsvc: reaping orphaned builds raised", exc_info=True)
        loop = asyncio.get_running_loop()
        tasks = [loop.create_task(_sample_forever(service))]
        if supervisor is not None:
            tasks.append(loop.create_task(_supervise_forever(supervisor)))
        if collectors is not None:
            tasks.append(loop.create_task(_collect_forever(collectors)))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True)
    async def revoke(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        # Contract H (graph://11b8d0f1-4b0 §10.2): "{grant_ids} or
        # {persona_pub}, reason": one selector, never both or neither;
        # grant_ids a list of strings, persona_pub a string; reason given.
        grant_ids = body.get("grant_ids") if isinstance(body, dict) else None
        persona_pub = body.get("persona_pub") if isinstance(body, dict) else None
        if not isinstance(body, dict) or (grant_ids is None) == (persona_pub is None) or (
                grant_ids is not None and not (
                    isinstance(grant_ids, list) and all(isinstance(g, str) for g in grant_ids))) or (
                persona_pub is not None and not isinstance(persona_pub, str)) or (
                not isinstance(body.get("reason"), str)):
            return _refuse(REVOKE_MALFORMED, 400,
                           "{grant_ids: [string]} or {persona_pub: string}, and reason: string")
        await asyncio.to_thread(
            service.revoke, _caller(request), grant_ids=body.get("grant_ids"),
            persona_pub=body.get("persona_pub"), reason=body.get("reason"))
        await asyncio.to_thread(stop_revoked, service, guests=guests, relay=relay, hub=hub)
        return JSONResponse({})

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True)
    async def machine_usage(request: Request):
        caller = _caller(request)
        org = caller.org if caller is not None and caller.kind == remote_api.ORG else None
        return JSONResponse(await asyncio.to_thread(service.usage, org))

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True)
    async def machine_status(request: Request):
        workspace = request.query_params.get("workspace") or None
        caller = _caller(request)
        org = caller.org if caller is not None and caller.kind == remote_api.ORG else None
        return JSONResponse(await asyncio.to_thread(service.status, workspace, org))

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True)
    async def host_ledger(request: Request):
        """``/api/host/ledger`` (auto-lndht), for the dashboard that removes
        this host from the calling organization: ``GET`` ``{heads}``, this
        host's ledger heads there; ``POST`` ``{events}``, one batch of the
        removal (a revoke of this host's claim and part of its ancestry),
        kept and appended by the host's organization serving
        (HostOrgServing.receive_ledger): ``{removed, added?}``, 400 refused
        when it is not such a delivery or does not verify."""
        from tools.fleet.hostsvc.org_serving import LedgerPullRefused

        caller = _caller(request)
        serving = request.app.state.serving
        try:
            if request.method == "GET":
                return JSONResponse({"heads": await serving.ledger_heads(caller.org)})
            try:
                body = await request.json()
            except ValueError:
                body = None
            events = body.get("events") if isinstance(body, dict) else None
            if not isinstance(events, list) or not all(isinstance(e, str) for e in events):
                return JSONResponse({"error": "events must be a list of event wire strings",
                                     "refusal": "bad-request"}, status_code=400)
            return JSONResponse(await serving.receive_ledger(caller.org, events))
        except LookupError as exc:
            return JSONResponse({"error": str(exc), "refusal": "unknown-organization"},
                                status_code=404)
        except LedgerPullRefused as exc:
            return JSONResponse({"error": str(exc), "refusal": "ledger-refused"}, status_code=400)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True)
    async def software_update(request: Request):
        """``POST /api/software/update`` (auto-6ldbb): start an update of this
        host to the tip of its channel and return; the body is ignored, the
        branch is host.json's. 202 ``{unit}``, or ``{queued: true}`` while an
        update runs (it runs once more); 500 when systemd-run refused."""
        started = await asyncio.to_thread(service.software.start)
        if not started["ok"]:
            return JSONResponse({"error": started["detail"], "unit": started["unit"],
                                 "refusal": "update-not-started"}, status_code=500)
        if started.get("queued"):
            return JSONResponse({"queued": True}, status_code=202)
        return JSONResponse({"unit": started["unit"]}, status_code=202)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True)
    async def machine_resources(request: Request):
        caller = _caller(request)
        org = caller.org if caller is not None and caller.kind == remote_api.ORG else None

        def heartbeat(name):
            control = guests.peek(name) if guests is not None else None
            return control.events.get("heartbeat") if control is not None else None

        return JSONResponse(await asyncio.to_thread(service.resources, org, heartbeat))

    return Starlette(lifespan=lifespan, routes=[
        Route("/api/machine/status", machine_status, methods=["GET"]),
        Route("/api/machine/resources", machine_resources, methods=["GET"]),
        Route("/api/machine/usage", machine_usage, methods=["GET"]),
        Route("/api/machine/reclaim", reclaim, methods=["GET", "POST"]),
        Route("/api/software/update", software_update, methods=["POST"]),
        Route("/api/host/ledger", host_ledger, methods=["GET", "POST"]),
        Route("/api/session/create", create, methods=["POST"]),
        Route("/api/terminal/{session}/kill", kill, methods=["POST"]),
        Route("/api/session/{session}/discard", discard, methods=["POST"]),
        Route("/api/session/{session}/vm", vm, methods=["GET"]),
        Route("/api/host/grants/revoke", revoke, methods=["POST"]),
        *runtime,
    ])
