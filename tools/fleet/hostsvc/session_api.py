"""The host service's session routes (bead auto-is2mz, C1's host side;
design graph://11b8d0f1-4b0 §3.4, §10.1, §10.4, register §11 P3 P7 P9).

The host service answers the dashboard's own session routes at the same
paths (R-API). The member's dashboard reaches them over session-control/1 as
the remote API's ``api`` op, so each route is ``@remote("fleet")`` and the
caller is the machine the handshake proved (``remote_api.SCOPE_KEY``).
This module is the route layer only: VM start and stop are the skeleton's
``Lifecycle`` (lane 1), used as they are.

* ``POST /api/session/create``: a multipart body (note v11 §10.1), part
  ``launch`` the create JSON with the grant and ``bundle_sha256``, part
  ``bundle`` the launch tar. The grant must verify for this host and be in
  date (``session_grant.verify``, ``check_expiry``). Idempotent (P9): a
  repeated operation id returns its first answer, and a second create under
  the same grant returns the VM that grant started.
* ``POST /api/terminal/{s}/kill``: stops the VM, keeping its session disk.
* ``GET /api/session/{s}/vm``: the VM's state.

Every request to an existing session is checked against the grant it was
created under (P3): the stored grant must still verify for this host, and
the caller must be the machine that created the session. Expiry is not
checked after create (§3.4: a running VM keeps working).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from email.parser import BytesParser
from email.policy import default as email_policy

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import remote_api
from tools.fleet.hostsvc.vmlife import HostError
from tools.network import session_grant

logger = logging.getLogger(__name__)

STATE_DIR = "/var/lib/autonomy-hostsvc/sessions"
#: The largest create body taken (the measured base bundle is 143 MiB).
MAX_CREATE_BYTES = 1024 * 1024 * 1024
#: How long a repeated operation id returns its first answer (§3.1).
OP_TTL_S = 24 * 3600

BAD_REQUEST = "create-malformed"
BUNDLE_MISMATCH = "bundle-sha256-mismatch"
NO_SUCH_SESSION = "no-such-session"
NOT_OWNER = "not-owner"
SESSION_MISMATCH = "grant-session-mismatch"
IMAGE_UNAVAILABLE = "image-unavailable"
TOO_LARGE = "create-too-large"

_SESSION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_OP_RE = re.compile(r"^[0-9a-f]{32}$")


def golden_for_image(image: str) -> str | None:
    """The golden disk a grant's ``image`` (the workspace's image reference)
    maps to on this host: its last path component, untagged. None for a
    reference that names none."""
    name = (image or "").rsplit("/", 1)[-1].split(":", 1)[0].split("@", 1)[0]
    return name or None


def _refuse(code: str, status: int, detail: str = "") -> JSONResponse:
    return JSONResponse({"error": detail or code, "refusal": code}, status_code=status)


class SessionService:
    """The session routes' state: one record per session (its grant, its
    creator, its bundle) and the operation ids already answered, kept as
    files under *state_dir* so a host-service restart keeps them."""

    def __init__(self, life, *, host_machine_pub: str, state_dir: str = STATE_DIR,
                 golden_for=golden_for_image, clock=time.time):
        self.life = life
        self.host_machine_pub = host_machine_pub
        self.state_dir = state_dir
        self.golden_for = golden_for
        self.clock = clock
        self._lock = threading.Lock()

    # ---- records ---------------------------------------------------------
    def _path(self, *parts) -> str:
        return os.path.join(self.state_dir, *parts)

    def _write_json(self, path: str, doc: dict) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w") as f:
            json.dump(doc, f, sort_keys=True)
        os.replace(tmp, path)

    def _read_json(self, path: str) -> dict | None:
        try:
            with open(path) as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def session(self, name: str) -> dict | None:
        return self._read_json(self._path("session", f"{name}.json")) \
            if _SESSION_RE.fullmatch(name or "") else None

    def save_session(self, name: str, record: dict) -> None:
        self._write_json(self._path("session", f"{name}.json"), record)

    def _answered(self, operation_id: str) -> dict | None:
        doc = self._read_json(self._path("ops", f"{operation_id}.json"))
        if doc is None or self.clock() - doc.get("at", 0) > OP_TTL_S:
            return None
        return doc

    # ---- the grant on every request (P3) ---------------------------------
    def authorize(self, name: str, caller) -> tuple[dict | None, JSONResponse | None]:
        """The session's record, when *caller* may act on it: the stored
        grant still verifies for this host and the caller created it."""
        record = self.session(name)
        if record is None:
            return None, _refuse(NO_SUCH_SESSION, 404, name or "no session named")
        try:
            session_grant.verify(record["grant"], host_machine_pub=self.host_machine_pub,
                                 check_expiry=False)
        except session_grant.GrantRefused as exc:
            return None, _refuse(exc.code, 403, exc.detail)
        if caller is None or caller.machine_pub != record["caller"]:
            return None, _refuse(NOT_OWNER, 403, "only the dashboard that created this session")
        return record, None

    # ---- create ----------------------------------------------------------
    def create(self, launch: dict, bundle: bytes, caller) -> tuple[int, dict]:
        """``(status, body)`` for a parsed create. Blocking."""
        operation_id = launch.get("operation_id")
        if not isinstance(operation_id, str) or not _OP_RE.fullmatch(operation_id):
            return 400, {"refusal": BAD_REQUEST, "error": "operation_id must be 32 lowercase hex"}
        with self._lock:
            answered = self._answered(operation_id)
            if answered is not None:
                return answered["status"], answered["body"]
            status, body = self._create(launch, bundle, caller)
            # Refusals that a retry could not change are remembered too, so
            # a repeat is answered the same; a start failure is not, so a
            # retry may try again.
            if body.get("refusal") != "start-failed":
                self._write_json(self._path("ops", f"{operation_id}.json"),
                                 {"status": status, "body": body, "at": self.clock()})
            return status, body

    def _create(self, launch: dict, bundle: bytes, caller) -> tuple[int, dict]:
        try:
            grant = session_grant.verify(launch.get("grant"), host_machine_pub=self.host_machine_pub,
                                         check_expiry=True, now=int(self.clock()))
        except session_grant.GrantRefused as exc:
            return 403, {"refusal": exc.code, "error": exc.detail}
        name = grant["session"]
        if launch.get("session") not in (None, name):
            return 400, {"refusal": SESSION_MISMATCH, "error": "the grant names another session"}
        if hashlib.sha256(bundle).hexdigest() != launch.get("bundle_sha256"):
            return 400, {"refusal": BUNDLE_MISMATCH, "error": "the bundle is not the one named"}
        existing = self.session(name)
        if existing is not None and existing["grant"]["grant_id"] != grant["grant_id"]:
            return 409, {"refusal": "session-exists",
                         "error": f"{name} runs here under another grant"}
        golden = self.golden_for(grant["image"])
        if not golden:
            return 409, {"refusal": IMAGE_UNAVAILABLE, "error": f"no golden disk for {grant['image']}"}
        bundle_path = self._path("bundle", f"{name}.tar")
        os.makedirs(os.path.dirname(bundle_path), exist_ok=True)
        with open(f"{bundle_path}.tmp", "wb") as f:
            f.write(bundle)
        os.replace(f"{bundle_path}.tmp", bundle_path)
        self._write_json(self._path("session", f"{name}.json"), {
            "grant": grant, "caller": caller.machine_pub, "bundle": bundle_path,
            "bundle_sha256": launch["bundle_sha256"], "created_at": self.clock()})
        try:
            vm = self.life.start(
                session=name, golden=golden, vcpu=grant["size"]["vcpu"],
                mem_mib=grant["size"]["mem_mib"], session_gib=grant["disk"]["session_gib"],
                session_disk_id=grant["disk"]["session_disk_id"],
                scratch_gib=grant["disk"]["scratch_gib"])
        except HostError as exc:
            if existing is None:
                # Nothing runs under this grant: no record of a session (P7:
                # the refusal is typed and goes back to the dashboard).
                self._forget(name)
            status = 409 if exc.code in (IMAGE_UNAVAILABLE, "session-disk-in-use") else 500
            return status, {"refusal": exc.code, "error": exc.detail}
        logger.info("hostsvc create %s grant=%s vm=%s", name, grant["grant_id"], vm.get("vmid"))
        return 202, {"session": name, "vm_state": vm_state(vm), "vmid": vm.get("vmid"),
                     **({"already_running": True} if vm.get("already_running") else {})}

    def _forget(self, name: str) -> None:
        for path in (self._path("session", f"{name}.json"), self._path("bundle", f"{name}.tar")):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass

    # ---- kill, vm ----------------------------------------------------------
    def kill(self, name: str) -> tuple[int, dict]:
        try:
            out = self.life.stop(name)
        except HostError as exc:
            if exc.code == "no-such-session":
                # Nothing runs (already stopped): stop is done.
                out = {"session": name, "stopped": True}
            else:
                return 500, {"refusal": exc.code, "error": exc.detail}
        self._forget(name)
        return 200, {"ok": True, "session": name, "vm_state": "STOPPED",
                     **({"kept": out["kept"]} if out.get("kept") else {})}

    def vm(self, name: str, control=None) -> dict:
        """``{vm_state, reason, boot_id, setup}``: from the skeleton's record
        and, once the guest has said hello, its control connection
        (*control*, ``guest_link.Control``; never opened here)."""
        found = next((v for v in self.life.status() if v.get("session") == name), None)
        if found is None:
            return {"vm_state": "STOPPED", "reason": "no VM", "boot_id": None, "setup": None}
        state = vm_state(found, control)
        events = control.events if control is not None else {}
        setup = None
        if "setup.exited" in events:
            setup = {"phase": "exited", "exit_code": events["setup.exited"].get("code"),
                     "log_tail": events["setup.exited"].get("log_tail")}
        reason = None
        if control is not None and "harness.exited" in events and state != "RUNNING":
            reason = f"harness exited with {events['harness.exited'].get('code')}"
        return {"vm_state": state, "reason": reason,
                "boot_id": (events.get("hello") or {}).get("boot_id"), "setup": setup}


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


def _parse_create(content_type: str, raw: bytes) -> tuple[dict, bytes]:
    if "multipart/form-data" not in content_type:
        raise ValueError("create is a multipart body")
    message = BytesParser(policy=email_policy).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode() + raw)
    if not message.is_multipart():
        raise ValueError("create is a multipart body")
    parts = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name in ("launch", "bundle") and name not in parts:
            parts[name] = part.get_payload(decode=True) or b""
    if set(parts) != {"launch", "bundle"}:
        raise ValueError("create needs a launch part and a bundle part")
    launch = json.loads(parts["launch"])
    if not isinstance(launch, dict):
        raise ValueError("the launch part is a JSON object")
    return launch, parts["bundle"]


def build(life, *, host_machine_pub: str, connector, state_dir: str = STATE_DIR,
          guest_bundle: str | None = None) -> Starlette:
    """The host service's whole session app, wired: the routes, the guest
    links (*connector*: ``guest_link.VsockConnector(life)`` on a host), the
    event hub, and the start sequence on each guest's hello."""
    from tools.fleet.hostsvc import events as host_events
    from tools.fleet.hostsvc import guest_link, start_sequence

    service = SessionService(life, host_machine_pub=host_machine_pub, state_dir=state_dir)
    hub = host_events.EventHub(service)
    starts: list = []

    def on_event(session, name, body):
        hub.guest_event(session, name, body)
        for seq in starts:
            seq.on_event(session, name, body)

    guests = guest_link.GuestLinks(connector, on_event=on_event)
    starts.append(start_sequence.StartSequence(
        service, guests, hub, **({"guest_bundle": guest_bundle} if guest_bundle else {})))
    app = make_app(service, guests, hub)
    app.state.service, app.state.guests, app.state.hub = service, guests, hub
    return app


def make_app(service: SessionService, guests=None, hub=None) -> Starlette:
    """The host service's session app: create, kill and vm (C1); with
    *guests* (``guest_link.GuestLinks``), the runtime routes that call the
    guest agent (C2, C3: ``runtime_api``); with *hub* (``events.EventHub``,
    the guests' ``on_event``), ``GET /api/events`` (C3)."""
    import asyncio

    from tools.fleet.hostsvc import events as host_events
    from tools.fleet.hostsvc import runtime_api

    @remote_api.remote("fleet", max_body=None)
    async def create(request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_CREATE_BYTES:
                return _refuse(TOO_LARGE, 413, f"over {MAX_CREATE_BYTES} bytes")
        try:
            launch, bundle = _parse_create(request.headers.get("content-type", ""), bytes(raw))
        except (ValueError, UnicodeDecodeError) as exc:
            return _refuse(BAD_REQUEST, 400, str(exc))
        status, body = await asyncio.to_thread(service.create, launch, bundle, _caller(request))
        if status == 202:
            name = body["session"]
            if hub is not None and not body.get("already_running"):
                hub.vm_state(name, body["vm_state"])
            if guests is not None:
                guests.watch(name)
        return JSONResponse(body, status_code=status)

    @remote_api.remote("fleet", session_field="session")
    async def kill(request: Request):
        name = request.path_params["session"]
        record, refused = await asyncio.to_thread(service.authorize, name, _caller(request))
        if refused is not None:
            return refused
        status, body = await asyncio.to_thread(service.kill, name)
        if guests is not None:
            guests.forget(name)
        if hub is not None and status == 200:
            hub.vm_state(name, "STOPPED", reason="stopped", owner=record["caller"])
        return JSONResponse(body, status_code=status)

    @remote_api.remote("fleet", session_field="session")
    async def vm(request: Request):
        name = request.path_params["session"]
        _record, refused = await asyncio.to_thread(service.authorize, name, _caller(request))
        if refused is not None:
            return refused
        control = guests.peek(name) if guests is not None else None
        return JSONResponse(await asyncio.to_thread(service.vm, name, control))

    runtime = [] if guests is None else runtime_api.routes(
        service, runtime_api.Runtime(service, guests))
    if hub is not None:
        runtime += host_events.routes(hub)
    return Starlette(routes=[
        Route("/api/session/create", create, methods=["POST"]),
        Route("/api/terminal/{session}/kill", kill, methods=["POST"]),
        Route("/api/session/{session}/vm", vm, methods=["GET"]),
        *runtime,
    ])
