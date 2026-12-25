"""The vault audit table: one row per delivered vault secret (auto-pw9bs.5,
auto-huzz3; named the audit table by auto-njfhs).

Every ``delivered``-mode release writes its row HERE, BEFORE the delivery
layer materialises anything, so the only crash state is a row with no file,
never a file with no row (design ``graph://0c206bd8-1c6`` §4.2). A row says
which secret went to which session, where the copy was placed, its deadline,
and -- once destroyed -- when and why (``shredded_at`` / ``shred_reason``).
It never holds the plaintext, the sealed key, or the ciphertext: those live
in the session's private ramfs and nowhere else.

The rows are **machine-homed Settings** (``autonomy.vault.audit`` in the
machine store), per the mission ruling ``d-no-bespoke-stores``.

The sweeper (:mod:`tools.dashboard.vault_release_sweeper`) reads the
outstanding rows to destroy copies at their deadline and to reconcile across
a dashboard restart. Destruction is recorded in place rather than by
deleting the row, so the audit of a delivery outlives the secret.
"""

from __future__ import annotations

import logging
import time

from tools.graph import settings_ops
from tools.graph.schemas.vault_audit import (
    VAULT_AUDIT_REVISION,
    VAULT_AUDIT_SET_ID,
    SHRED_REASONS,
    VaultAuditV1,
)

__all__ = [
    "SHRED_REASONS",
    "VaultAuditStoreError",
    "record_release",
    "get",
    "outstanding",
    "outstanding_sessions",
    "close",
    "mark_shredded",
]

logger = logging.getLogger(__name__)

_ORG = "machine"

#: So many rows are closed in one transaction, with a pause before the next:
#: this store has other writers, and the pages are served beside it.
CLOSE_AT_ONCE = 500
CLOSE_PAUSE_S = 0.05


class VaultAuditStoreError(RuntimeError):
    """The vault audit table could not be read or written."""


def _record(release_id: str, payload: dict) -> dict:
    return {"shredded_at": None, "shred_reason": None,
            "expires_at": None,       # absent = session lifetime
            **payload, "id": release_id}


def record_release(
    *,
    id: str,
    session: str,
    setting_name: str,
    release_mode: str,
    expires_at: int | None,
    container_path: str,
    host_path: str,
    delivered_at: int | None = None,
    now: int | None = None,
) -> dict:
    """Commit a release record. THIS RUNS BEFORE THE DELIVERY LAYER RETURNS.

    The ordering is the invariant the whole store exists for: the caller
    must commit the record here and only then materialise the ramfs file, so
    a crash between the two leaves a record with no file — a state the
    sweeper cleans — and never a file with no record, which nothing would
    ever find. A caller that materialises first and records second has
    silently defeated the store; the delivery bead's contract is
    record-then-deliver, asserted there.

    ``host_path`` is where the SWEEPER unlinks — the file's location on the
    host, inside the per-session ramfs subdirectory
    (``agents.secret_ramfs.DELIVERY_MOUNT/<session>/...``). ``container_path``
    is the same file as the session sees it, carried for the audit only.
    Neither is the secret; both are paths.
    """
    if release_mode != "delivered":
        # Only 'delivered' mode materialises a file that needs sweeping;
        # 'mediated' and 'client_operation' leave no host artifact, so a
        # record here would describe a file that never exists. Refuse
        # rather than record a shred target the sweeper can never satisfy.
        raise ValueError(
            f"only 'delivered' releases are recorded here, not {release_mode!r}"
        )
    for name, value in (
        ("id", id), ("session", session), ("setting_name", setting_name),
        ("container_path", container_path), ("host_path", host_path),
    ):
        if not isinstance(value, str) or not value:
            raise ValueError(f"{name} must be a non-empty string")
    if expires_at is not None and (
        not isinstance(expires_at, int) or isinstance(expires_at, bool)
    ):
        raise ValueError("expires_at must be an int (unix ms) or None "
                         "(session lifetime)")
    stamp = int(time.time() * 1000) if now is None else int(now)
    delivered = stamp if delivered_at is None else int(delivered_at)
    payload = {
        "session": session,
        "setting_name": setting_name,
        "release_mode": release_mode,
        "delivered_at": delivered,
        "container_path": container_path,
        "host_path": host_path,
    }
    if expires_at is not None:
        payload["expires_at"] = int(expires_at)
    VaultAuditV1.validate(payload)
    try:
        settings_ops.upsert_by_key(VAULT_AUDIT_SET_ID, VAULT_AUDIT_REVISION, id, payload, org=_ORG, if_absent=True)
    except settings_ops.SettingExists as exc:
        raise VaultAuditStoreError(f"release id {id!r} already recorded") from exc
    except Exception as exc:
        raise VaultAuditStoreError(f"could not write vault audit row: {exc}") from exc
    return _record(id, payload)


def get(release_id: str) -> dict | None:
    """One release, found by its key however many there are."""
    try:
        members = settings_ops.read_set(
            VAULT_AUDIT_SET_ID, org=_ORG, peers=[],
            target_revision=VAULT_AUDIT_REVISION, key_equals=release_id).members
    except Exception as exc:
        raise VaultAuditStoreError(f"could not read vault audit rows: {exc}") from exc
    return next((_record(m.key, m.payload) for m in members if isinstance(m.payload, dict)), None)


def outstanding(session: str | None = None) -> list[dict]:
    """Every release not yet shredded, or those of *session* — the sweeper's
    and reconciliation's work-list. Deadline rows first (oldest deadline
    leading); session-lifetime rows (no deadline) after them. The database
    picks them: closed rows stay for good, and there are far more of those."""
    try:
        found = settings_ops.rows_lacking(
            VAULT_AUDIT_SET_ID, VAULT_AUDIT_REVISION, "shredded_at", org=_ORG,
            where=None if session is None else {"session": session})
    except Exception as exc:
        raise VaultAuditStoreError(f"could not read vault audit rows: {exc}") from exc
    rows = [_record(key, payload) for key, payload in found]
    rows.sort(key=lambda rec: (
        rec["expires_at"] is None, rec["expires_at"] or 0, rec["id"],
    ))
    return rows


def outstanding_sessions() -> set[str]:
    """The distinct sessions with any outstanding release — used to decide
    which per-session ramfs subdirectories are still live."""
    return {rec["session"] for rec in outstanding()}


def close(release_ids: "list[str]", *, reason: str, now: int | None = None) -> int:
    """Record that these releases' files were destroyed; how many this call
    closed. One that is closed already keeps its FIRST reason and timestamp,
    because the first destruction is the true one and a re-sweep must not
    rewrite history: also when two workers do it side by side."""
    if reason not in SHRED_REASONS:
        raise ValueError(
            f"shred reason {reason!r} not in {sorted(SHRED_REASONS)}"
        )
    stamp = int(time.time() * 1000) if now is None else int(now)
    closed = 0
    for at in range(0, len(release_ids), CLOSE_AT_ONCE):
        if at:
            time.sleep(CLOSE_PAUSE_S)
        try:
            closed += len(settings_ops.fill_where_lacking(
                VAULT_AUDIT_SET_ID, VAULT_AUDIT_REVISION, release_ids[at:at + CLOSE_AT_ONCE],
                {"shredded_at": stamp, "shred_reason": reason}, lacking="shredded_at", org=_ORG))
        except Exception as exc:
            raise VaultAuditStoreError(f"could not write vault audit row: {exc}") from exc
    return closed


def mark_shredded(release_id: str, *, reason: str, now: int | None = None) -> bool:
    """:func:`close` for one release. True iff this call performed the transition."""
    return close([release_id], reason=reason, now=now) == 1
