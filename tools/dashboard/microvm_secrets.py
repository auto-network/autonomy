"""Secrets into a microvm session, sealed to its guest's boot key
(graph://11b8d0f1-4b0 §2 rows 11-12, §10.1 secrets, §11 P4; auto-81ddf, D4).

A container session's secrets are written into its private ramfs by an
nsenter helper (agents.secret_ramfs). A microvm session's are sealed here,
on the member's dashboard, to the X25519 key its guest generated at boot,
and handed to its host's ``POST /api/session/{s}/secrets`` as
``{records: [{name, sealed_b64, uid, mode}]}``; only the guest, in its
ramfs ``/run/secrets``, can open them. The host carries ciphertext.

* At launch: when the guest reports ready, the launch's sign-ins (the
  account the launch chose, opened as :func:`open_launch_signins` does for
  a container) and the workspace's ``credential:`` env values (as
  ``env.<NAME>``, the carried form the harness argv prefix reads) are
  opened, sealed and delivered.
* Mid-session: a vault release (vault_release_delivery) is sealed and
  delivered the same way; its expiry is a ``{name, destroy: true}`` record.

The guest's key is read from ``GET /api/session/{s}/vm`` at seal time: one
source, nothing to go stale here (v9). A ``guest-key-changed`` refusal (the
VM rebooted between the read and the write) re-reads it once and reseals.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging

logger = logging.getLogger(__name__)

#: The sealing purpose label; the guest opens under the same one (v5 §10.3).
PURPOSE = "autonomy.session-vm.secret.v1"
GUEST_KEY_CHANGED = "guest-key-changed"
#: How long a thread waits for a delivery on the dashboard's loop.
SYNC_TIMEOUT_S = 60.0


class SecretDeliveryError(RuntimeError):
    """A secret could not be delivered into a microvm session."""

    def __init__(self, message: str, refusal: str | None = None):
        super().__init__(message)
        self.refusal = refusal


def _host(name: str) -> str:
    from tools.dashboard import tmux_route

    host = tmux_route.runtime_host(name)
    if host is None:
        raise SecretDeliveryError(f"{name} is not a microvm session on another machine",
                                  "not-microvm")
    return host


async def _guest_pub(host: str, name: str) -> str:
    from tools.dashboard import remote_api

    status, data, record = await remote_api.call_json(
        (remote_api.FLEET, host), "GET", f"/api/session/{name}/vm")
    if status != 200 or not isinstance(data, dict):
        raise SecretDeliveryError(
            f"the guest key of {name} could not be read",
            record.get("refusal") if status is None else f"vm-{status}")
    pub = data.get("guest_pub")
    if not isinstance(pub, str) or len(pub) != 64:
        raise SecretDeliveryError(f"{name}'s guest has reported no key yet", "no-guest-key")
    return pub


def seal_records(guest_pub: str, files: dict, *, uid: int, mode: int = 0o600) -> list[dict]:
    """One ``{name, sealed_b64, uid, mode}`` record per file, each sealed to
    *guest_pub* under :data:`PURPOSE`."""
    from tools.network.idkit import sealing

    return [{"name": name,
             "sealed_b64": base64.b64encode(sealing.seal(bytes(data), guest_pub, PURPOSE)).decode(),
             "uid": int(uid), "mode": int(mode)}
            for name, data in files.items()]


def _refusal(status, data, record) -> str | None:
    if status is None:
        return record.get("refusal") or "unreachable"
    if isinstance(data, dict):
        return data.get("refusal") or data.get("error")
    return None


async def _post(host: str, name: str, records: list[dict]):
    from tools.dashboard import remote_api

    return await remote_api.call_json(
        (remote_api.FLEET, host), "POST", f"/api/session/{name}/secrets",
        {"records": records})


async def deliver(name: str, files: dict, *, uid: int | None = None,
                  mode: int = 0o600) -> list[str]:
    """Seal *files* (``{filename: bytes}``) to *name*'s guest and deliver
    them through its host; returns the names written."""
    from agents.secret_ramfs import SESSION_SECRET_UID

    if not files:
        return []
    host = await asyncio.to_thread(_host, name)
    uid = SESSION_SECRET_UID if uid is None else uid
    for attempt in (1, 2):
        pub = await _guest_pub(host, name)
        status, data, record = await _post(host, name, seal_records(pub, files, uid=uid,
                                                                   mode=mode))
        if status is not None and 200 <= status < 300:
            return sorted(files)
        refusal = _refusal(status, data, record)
        if refusal == GUEST_KEY_CHANGED and attempt == 1:
            continue        # the VM rebooted: its new key, once
        raise SecretDeliveryError(
            f"secrets {', '.join(sorted(files))} were not delivered into {name}: {refusal}",
            refusal)
    raise AssertionError("unreachable")


async def destroy(name: str, filenames) -> None:
    """Remove *filenames* from *name*'s ``/run/secrets`` (a release's expiry)."""
    host = await asyncio.to_thread(_host, name)
    records = [{"name": f, "destroy": True} for f in filenames]
    status, data, record = await _post(host, name, records)
    if status is None or status >= 300:
        refusal = _refusal(status, data, record)
        raise SecretDeliveryError(f"secrets were not removed from {name}: {refusal}", refusal)


def deliver_sync(name: str, files: dict, *, uid: int | None = None) -> list[str]:
    """:func:`deliver` from a worker thread, on the dashboard's loop."""
    from tools.dashboard import tmux_send

    try:
        return tmux_send.run_on_loop(deliver(name, files, uid=uid), SYNC_TIMEOUT_S)
    except RuntimeError as exc:
        if isinstance(exc, SecretDeliveryError):
            raise
        raise SecretDeliveryError(str(exc), "no-loop") from exc


def destroy_sync(name: str, filenames) -> None:
    from tools.dashboard import tmux_send

    try:
        tmux_send.run_on_loop(destroy(name, list(filenames)), SYNC_TIMEOUT_S)
    except RuntimeError as exc:
        if isinstance(exc, SecretDeliveryError):
            raise
        raise SecretDeliveryError(str(exc), "no-loop") from exc


# ── at launch ──────────────────────────────────────────────────────────────


def launch_secrets(row: dict) -> tuple[dict, list[str]]:
    """The secrets a microvm launch delivers, opened on this machine as a
    container launch opens them: ``({filename: bytes}, [names not opened])``.

    * The sign-ins of the account the launch chose (``account_selection``).
    * ``env.<NAME>`` for exactly the names the launch preparation recorded
      (``account_selection["credential_env"]``, the same list the guest's
      harness waits for), each opened from the workspace's ``credential:``
      binding for that name. Nothing is resolved a second time to decide
      the set, so what is delivered and what is waited for cannot diverge;
      a name that does not open is returned, never silently dropped.

    A sign-in that does not open raises."""
    from agents import session_launcher as launcher
    from agents.env_sources import parse_workspace_env_source
    from agents.workspace_settings import get_workspace
    from tools.dashboard import session_presence

    files: dict = {}
    missing: list[str] = []
    harness = row.get("harness") or "claude"
    try:
        selection = json.loads(row.get("account_selection") or "{}")
    except ValueError:
        selection = {}
    selection = selection if isinstance(selection, dict) else {}
    account_id = selection.get("account_id")
    if account_id:
        opened = launcher.open_launch_signins(harness, account_id)
        if isinstance(opened, str):
            raise SecretDeliveryError(opened, "signin-unavailable")
        files.update(opened)
    names = [n for n in (selection.get("credential_env") or []) if isinstance(n, str)]
    if not names:
        return files, missing
    try:
        workspace = get_workspace(row["project"], org=session_presence.session_org(row))
    except KeyError:
        return files, names
    env = getattr(workspace, "env", None) or {}
    for env_name in names:
        source = env.get(env_name)
        parsed = parse_workspace_env_source(source) if isinstance(source, str) else None
        value = None
        if parsed is not None and parsed.kind == "credential" and parsed.valid:
            value = launcher._resolve_credential(
                parsed.locator, group_id=getattr(workspace, "audience", None))
        if value is None:
            missing.append(env_name)
            continue
        files[f"{launcher.ENV_FILE_PREFIX}{env_name}"] = value.encode()
    return files, missing


async def deliver_launch_secrets(name: str) -> list[str]:
    """Open *name*'s launch secrets and deliver them sealed; called when its
    guest reports ready (microvm_lifecycle)."""
    from tools.dashboard.dao import dashboard_db

    row = await asyncio.to_thread(dashboard_db.get_session, name)
    if row is None:
        return []
    files, missing = await asyncio.to_thread(launch_secrets, row)
    if missing:
        # The harness reports each as "was not delivered" and runs without it.
        logger.error("microvm launch %s: credential env %s could not be opened; "
                     "not delivered", name, ", ".join(missing))
    return await deliver(name, files)
