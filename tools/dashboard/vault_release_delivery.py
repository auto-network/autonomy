"""Receipt-only delivery of an opened Setting into one session's PRIVATE ramfs.

The vault-open executor necessarily holds plaintext briefly while it performs
the settled server-side AES-GCM-SIV open.  This module is the only next hop:
it records a value-free release ledger entry first, then writes the value —
in its final shape, raw bytes — into the requesting session container's OWN
mount-namespace ramfs at ``/run/secrets/<credential-name>`` through one
nsenter helper over stdin (:func:`agents.secret_ramfs.deliver_secret_file`).

No shared host directory exists (the 2026-08-30 finding: a shared root gave
every sibling dashboard's sweeper the power to destroy every session's
delivery, four incidents running).  The private mount is invisible outside
the container, heals an orphaned legacy bind by mounting over it, and dies
with the container — so delivery to a long-running session needs no sweeper
protection at all.  General session output, temporary directories, and
swappable tmpfs are refused inside the helper, fail closed.
"""

from __future__ import annotations

import re
import time

from agents.secret_ramfs import (
    SESSION_SECRET_DST,
    SESSION_SECRET_UID,
    ProvisionError,
    deliver_secret_file,
)
from tools.dashboard import microvm_secrets, tmux_route
from tools.dashboard.dao import vault_audit
from tools.graph.vault_release import delivered_value


_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class VaultDeliveryError(RuntimeError):
    """A plaintext release could not be confined to the session's ramfs."""


def _validated_component(label: str, value: object) -> str:
    if not isinstance(value, str) or not _SAFE_COMPONENT.fullmatch(value):
        raise VaultDeliveryError(f"unsafe {label} for vault delivery")
    return value


def deliver_payload(
    row: dict,
    payload: dict,
    *,
    now: float | None = None,
) -> dict:
    """Write the released VALUE — in its final shape — into the requester's
    private in-container ramfs and return a receipt.

    The consumer receives the raw credential bytes at a stable path named
    after the credential itself (``/run/secrets/<credential-name>``, 0600) —
    a file ssh, a CLI, or the workspace's own code uses directly. No
    envelope: a one-field schema delivers that field's raw value, any other
    its document as JSON (:func:`delivered_value`). The file has
    SESSION LIFETIME — the kernel frees the private mount when the container
    exits; the request TTL bounds only the approval-to-delivery window.

    The durable ledger commits before the helper runs.  A crash can thus
    leave a value-free record with no file, which reconciliation closes as
    bookkeeping; it can never leave an untracked plaintext file.  A helper
    failure marks the record ``delivery_failed``.
    """
    release_id = _validated_component("release id", row.get("id"))
    session = _validated_component("session", row.get("session"))
    request = row.get("request") or {}
    setting = request.get("setting") or {}
    setting_name = request.get("target")
    if not isinstance(setting_name, str) or not setting_name:
        set_id = setting.get("set_id")
        key = setting.get("key")
        if not isinstance(set_id, str) or not isinstance(key, str):
            raise VaultDeliveryError("vault release has no frozen Setting target")
        setting_name = f"{set_id}/{key}"
    try:
        value = delivered_value(setting.get("set_id") or setting_name.rsplit("/", 1)[0],
                                payload)
    except ValueError as exc:
        raise VaultDeliveryError(str(exc)) from None
    # The delivered filename is the credential's own name — the suffix the
    # requester asked for, without the server-derived org prefix — so the
    # path is stable across sessions and machines and needs no lookup.
    routed_key = setting.get("key")
    if not isinstance(routed_key, str) or not routed_key:
        routed_key = setting_name.rsplit("/", 1)[-1]
    credential_name = _validated_component(
        "credential name", routed_key.rsplit(":", 1)[-1],
    )

    # The request-provided TTL is the credential's LIFETIME in the session's
    # ramfs, enforced from DELIVERY (the approval takes as long as the human
    # takes — no wall-clock rejection of a slow-approved release). TTL 0 (the
    # default) means the FULL CONTAINER LIFESPAN: no deadline, the file dies
    # with the container's private mount when it stops. A positive value
    # destroys that one file that many seconds after delivery.
    ttl_seconds = request.get("ttl_seconds", 0)
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)) \
            or ttl_seconds < 0:
        raise VaultDeliveryError("vault release ttl_seconds must be >= 0")
    stamp_s = time.time() if now is None else float(now)
    container_path = f"{SESSION_SECRET_DST}/{credential_name}"
    delivered_at_ms = int(stamp_s * 1000)
    expires_at_ms = (
        None if ttl_seconds == 0
        else delivered_at_ms + int(float(ttl_seconds) * 1000)
    )

    # host_path is an audit LOCATOR in the container-namespace frame: there is
    # no host path — the file lives only inside the container's private mount.
    vault_audit.record_release(
        id=release_id,
        session=session,
        setting_name=setting_name,
        release_mode="delivered",
        expires_at=expires_at_ms,
        container_path=container_path,
        host_path=f"container-ns:{session}:{container_path}",
        delivered_at=delivered_at_ms,
    )

    encoded: bytearray | None = None
    try:
        # Encoding occurs only after the durable record. The mutable buffer
        # is wiped as soon as the helper returns; the plaintext transits the
        # helper's stdin only — never argv, env, or any host file.
        encoded = bytearray(value.encode("utf-8"))
        if tmux_route.runtime_host(session) is not None:
            # A microvm session: sealed to its guest's key, written by its
            # host into the VM's ramfs (microvm_secrets, auto-81ddf).
            microvm_secrets.deliver_sync(session, {credential_name: bytes(encoded)})
        else:
            deliver_secret_file(session, credential_name, bytes(encoded))
    except (ProvisionError, OSError, microvm_secrets.SecretDeliveryError,
            tmux_route.PlacementUnknown) as exc:
        vault_audit.mark_shredded(
            release_id, reason="delivery_failed", now=delivered_at_ms,
        )
        raise VaultDeliveryError(
            f"delivery into session {session!r} failed: {exc}"
        ) from exc
    finally:
        if encoded is not None:
            encoded[:] = b"\x00" * len(encoded)

    return {
        "release_id": release_id,
        "delivery": "session-ramfs",
        "path": container_path,
        "ttl_seconds": int(ttl_seconds),
    }


def deliver_to_capability(row: dict, payload: dict, capability: str, *,
                          now: float | None = None) -> dict:
    """Hand the released VALUE to a dashboard capability's per-session holder
    instead of the session, and return a receipt.

    Used for the browser capability's sealed sign-in store (operator ruling
    2026-10-04): the session asks, the operator approves, and the capability
    holds the value for that session in the dashboard's ramfs key cache. The
    session never receives it, and it is deleted when the session ends. The
    value-free ledger entry commits first, as for a session delivery.
    """
    if capability != "browser":
        raise VaultDeliveryError(f"no capability holder named {capability!r}")
    if not isinstance(payload, dict):
        raise VaultDeliveryError("a vault Setting payload must be an object")
    value = payload.get("value")
    if not isinstance(value, str) or not value:
        raise VaultDeliveryError("this Setting's payload does not carry a single non-empty 'value'")
    release_id = _validated_component("release id", row.get("id"))
    session = _validated_component("session", row.get("session"))
    request = row.get("request") or {}
    setting = request.get("setting") or {}
    routed_key = setting.get("key")
    if not isinstance(routed_key, str) or not routed_key:
        raise VaultDeliveryError("vault release has no frozen Setting target")
    from tools.dashboard.plugins.browser import grants

    credential_name = routed_key.rsplit(":", 1)[-1]
    if not grants.NAME.fullmatch(credential_name):
        raise VaultDeliveryError("unsafe credential name for vault delivery")
    setting_name = request.get("target") or f"{setting.get('set_id')}/{routed_key}"
    delivered_at_ms = int((time.time() if now is None else float(now)) * 1000)
    locator = f"capability:{capability}"
    vault_audit.record_release(
        id=release_id,
        session=session,
        setting_name=setting_name,
        release_mode="delivered",
        expires_at=None,
        container_path=locator,
        host_path=f"{locator}:{session}:{credential_name}",
        delivered_at=delivered_at_ms,
    )
    try:
        grants.deliver(session, credential_name, value)
    except OSError as exc:
        vault_audit.mark_shredded(release_id, reason="delivery_failed", now=delivered_at_ms)
        raise VaultDeliveryError(f"capability delivery for {session!r} failed: {exc}") from exc
    return {"release_id": release_id, "delivery": "capability", "path": locator,
            "ttl_seconds": 0}
