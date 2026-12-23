"""Narrow connector -> warm dashboard key custody (graph://6b2ede9a-854).

TCP authenticates bearer possession, NOT peer PID. Recorded PID/start identity
only bounds the credential's lifetime. No vault delegate crosses this seam.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import socketserver
import threading

from tools.graph import settings_ops

_log = logging.getLogger("dashboard.connector_key_resolution")

SET_ID = "autonomy.machine.serving-connector"
# Revision 2: the payload no longer repeats the key (org_uuid).
from tools.graph.schemas.network_identity import (  # noqa: E402
    MACHINE_SERVING_CONNECTOR_REVISION as SCHEMA_REVISION,
)
PROTOCOL_VERSION = 1
MAX_MESSAGE = 16384
TIMEOUT = 5
_listener = None
_listener_lock = threading.Lock()


def process_start(pid: int) -> str | None:
    """Kernel birth identity, including boot ID; a reused PID is not a holder."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if stat[0] == "Z":
            return None
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip() + ":" + stat[19]
    except (OSError, IndexError, ValueError):
        return None


def record(credential_id: str):
    row = settings_ops.read_set_key(SET_ID, credential_id, org="machine")
    return row if row and isinstance(row.get("payload"), dict) else None


def _write(credential_id, payload):
    with settings_ops.identity_write_context():
        # Rows written at revision 1 (before the repeated key was dropped)
        # are rewritten to the current revision first, so a write never
        # leaves one row per revision under the same key.
        try:
            settings_ops.migrate_setting_revisions(SET_ID, SCHEMA_REVISION, org="machine")
        except Exception:
            logger.warning("serving-connector: revision upgrade skipped", exc_info=True)
        settings_ops.upsert_by_key(SET_ID, SCHEMA_REVISION, credential_id, payload, org="machine")


def _live(payload):
    return (payload.get("protocol_version") == PROTOCOL_VERSION
            and isinstance(payload.get("pid"), int)
            and payload.get("process_start") is not None
            and process_start(payload["pid"]) == payload["process_start"])


def _authorized_grant(request):
    """Authenticate the connector request and return its owned live grant."""
    from tools.dashboard.link_serving import check_grant

    credential_id = request.get("credential_id")
    auth = request.get("auth")
    if (not isinstance(credential_id, str) or not isinstance(auth, str)
            or request.get("protocol_version") != PROTOCOL_VERSION):
        raise PermissionError("connector authentication refused")
    row = record(credential_id)
    payload = row["payload"] if row else {}
    digest = hashlib.sha256(auth.encode()).hexdigest()
    # The row was read by credential_id, which IS its key; nothing in the
    # payload repeats it.
    if (not hmac.compare_digest(digest, payload.get("token_hash", ""))
            or not _live(payload)):
        raise PermissionError("connector authentication refused")
    token = request.get("token")
    org = payload["organization"]
    # The grant id the relay handed over at the open (O-C); absent for a
    # link minted before it, whose rows are keyed by the token.
    grant_id = request.get("grant") or token
    if not isinstance(grant_id, str):
        raise PermissionError("link unavailable")
    grant = check_grant(token, org=org, grant_id=grant_id)
    if not grant:
        raise PermissionError("link unavailable")
    return token, org, grant, grant_id


def resolve(request):
    """Resolve one mandatory public-link key for an authenticated connector."""
    from tools.dashboard.link_channel_key import CHANNEL_KEY_TARGET_TYPES, channel_key_for
    from tools.dashboard.link_serving import check_grant

    token, org, grant, grant_id = _authorized_grant(request)
    if grant["target_type"] not in CHANNEL_KEY_TARGET_TYPES:
        raise PermissionError("link unavailable")
    if not grant.get("channel_pub"):
        raise PermissionError("link has no channel key")
    key = channel_key_for(grant_id, org)
    if key.public_hex != grant["channel_pub"]:
        raise PermissionError(
            "the vaulted channel key does not match the grant's channel_pub")
    if check_grant(token, org=org, grant_id=grant_id) != grant:
        raise PermissionError("the grant changed between the two reads")
    return {"ok": True, "seed": key.private_hex}


def resolve_channel(request):
    """Classify Fleet enrollment explicitly; all other channels require keys."""
    token, org, grant, _grant_id = _authorized_grant(request)
    if grant["target_type"] == "fleet:join":
        return {"ok": True, "protocol": "fleet-enrollment"}
    if grant["target_type"] == "org:join":
        from tools.dashboard import claim_service

        if not claim_service.may_answer(org, grant.get("invite_ref")):
            return {"ok": False, "not_served": True, "error": "link key resolution refused"}
    keyed = resolve(request)
    return {**keyed, "protocol": "public-link"}


def _read_message(stream):
    line = stream.readline(MAX_MESSAGE + 1)
    if len(line) > MAX_MESSAGE or not line.endswith(b"\n"):
        raise ValueError("invalid resolver message")
    value = json.loads(line)
    if not isinstance(value, dict):
        raise ValueError("invalid resolver message")
    return value


def respond(request) -> dict:
    """One resolver request -> one reply. A refusal is generic on the socket
    (the connector must never learn which check failed) but NAMED in the
    dashboard log: the exception's own words plus the token prefix and org,
    never the request, the credential or key material. Before this the
    reason was computed and discarded here, and a link that the worker's
    keys, delegate and membership all said was fine still closed every
    viewer with 1000 and nothing anywhere said why (dynbench, 2026-09-15).
    """
    token = request.get("token") if isinstance(request, dict) else None
    prefix = token[:8] if isinstance(token, str) else "?"
    try:
        return resolve_channel(request)
    except Exception as exc:  # noqa: BLE001 — every refusal is one reply
        _log.warning(
            "link key resolution refused for link %s...: %s: %s",
            prefix, type(exc).__name__, exc,
        )
        return {"ok": False, "error": "link key resolution refused"}


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(TIMEOUT)
        try:
            request = _read_message(self.rfile)
        except Exception:
            _log.warning("link key resolution refused: malformed request")
            response = {"ok": False, "error": "link key resolution refused"}
        else:
            response = respond(request)
        self.wfile.write(json.dumps(response).encode() + b"\n")


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True


def listener_port():
    global _listener
    with _listener_lock:
        if _listener is None:
            _listener = _Server(("127.0.0.1", 0), _Handler)
            threading.Thread(target=_listener.serve_forever, daemon=True,
                             name="connector-key-resolution").start()
        return _listener.server_address[1]


def register(pid, credential_id, org, boot_commit):
    """Persist hash only; caller sends returned bootstrap down the child pipe."""
    start = process_start(pid)
    if start is None:
        raise RuntimeError("connector exited before credential handoff")
    auth = secrets.token_hex(32)
    _write(credential_id, {
        "token_hash": hashlib.sha256(auth.encode()).hexdigest(),
        "organization": org,
        "pid": pid, "process_start": start, "boot_commit": boot_commit or "unknown",
        "protocol_version": PROTOCOL_VERSION, "resolver_port": listener_port(),
    })
    return {"credential_id": credential_id, "auth": auth, "protocol_version": PROTOCOL_VERSION}


def adopt(credential_id, org, pid):
    row = record(credential_id)
    payload = dict(row["payload"]) if row else {}
    if payload.get("pid") != pid or payload.get("organization") != org or not _live(payload):
        return False
    payload["resolver_port"] = listener_port()
    _write(credential_id, payload)
    return True


def retire(pid):
    """Remove only this process's record, never a replacement's credential."""
    with settings_ops.identity_write_context():
        for member in settings_ops.read_owned_set(SET_ID, org="machine").members:
            if member.payload.get("pid") == pid:
                settings_ops.remove_setting(member.id, org="machine")


def read_bootstrap(fd):
    with os.fdopen(fd, "rb") as stream:
        return _read_message(stream)


def client(bootstrap):
    """Resolve an explicit channel protocol fresh per OPEN, without a cache."""
    def fetch(token, grant=None):
        from tools.network.idkit import KeyPair
        row = record(bootstrap["credential_id"])
        if row is None:
            raise PermissionError("connector credential unavailable")
        port = row["payload"]["resolver_port"]
        request = {**bootstrap, "token": token, "grant": grant or token}
        with socket.create_connection(("127.0.0.1", port), timeout=TIMEOUT) as sock:
            sock.sendall(json.dumps(request).encode() + b"\n")
            with sock.makefile("rb") as stream:
                response = _read_message(stream)
        if response.get("not_served") is True:
            from tools.network.relaykit.close_codes import ChannelNotServed

            # These words reach the stranger's browser: nothing about who is
            # a member or with which rights.
            raise ChannelNotServed("this computer can't answer right now")
        if response.get("ok") is not True:
            raise PermissionError("link key resolution refused")
        if response.get("protocol") == "fleet-enrollment":
            return {"protocol": "fleet-enrollment"}
        if response.get("protocol") != "public-link":
            raise PermissionError("link key resolution refused")
        return {
            "protocol": "public-link",
            "key": KeyPair.from_private_hex(response["seed"]),
        }

    async def fetch_async(token, grant=None):
        return await asyncio.to_thread(fetch, token, grant)
    return fetch_async
