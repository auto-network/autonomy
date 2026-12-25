"""Destroy delivered credentials at their TTL, and close the ledger.

A vault release delivers a credential into the requesting container's OWN
private ramfs (``agents.secret_ramfs.deliver_secret_file``) with a lifetime
the requester chose (``ttl_seconds``). This module enforces that lifetime:
when an audit row is past its deadline it removes THAT ONE file from THAT ONE
container, addressed by the exact ``(session, container_path)`` the durable
audit row recorded — via ``destroy_secret_file``'s nsenter unlink.

Why this cannot repeat the four-incident shared-root class (Aug 23–30): it
never enumerates a directory and never infers what to delete from liveness.
The old design kept every session's secret in ONE shared host ramfs that any
dashboard could scan and reclaim on its own machine-local tmux guess, so a
sibling dashboard destroyed every live session's secrets. Here, destruction
is per-file, driven by this node's own ledger, and reaches only the exact
path this node delivered. A file for a container that has already exited is
gone with the kernel-freed mount — absence is success.

``session_exists`` is injected for the orphan-close bookkeeping only (an audit row
whose session vanished before its deadline); it never drives destruction.
``None`` means liveness was unanswerable this tick — those bookkeeping
closes simply wait; deadline destruction is unaffected because it needs no
liveness at all.
"""

from __future__ import annotations

import logging
import posixpath
import time
from typing import Callable

from tools.dashboard.dao import vault_audit

logger = logging.getLogger(__name__)

#: How often the live sweep runs. A credential is destroyed by its TTL
#: deadline plus at most one interval.
SWEEP_INTERVAL_S = 30

#: Prefix of the RETIRED shared delivery root. A legacy row's ``host_path``
#: under it is a real on-disk file and gets a best-effort unlink; the
#: ``container-ns:`` locators the current design records are not host paths.
_LEGACY_HOST_PREFIX = "/run/autonomy-secrets/"
#: Locator prefix of a release held by the browser capability for a session
#: (vault_release_delivery.deliver_to_capability). Unlike a container's
#: private mount, the holder does not die with the session, so a session that
#: is gone or ended destroys it here too.
CAPABILITY_HOST_PREFIX = "capability:browser:"


def _destroy_delivered(rec: dict) -> None:
    """Destroy the credential an audit row delivered, by its exact address.

    Current row: nsenter-unlink the recorded file inside its container
    (no-op if the container is gone). Legacy shared-root row: unlink the
    real host path it recorded. Best-effort — a destruction failure leaves
    the audit row outstanding for the next tick rather than lying that it closed.
    """
    from agents import secret_ramfs
    from agents.secret_ramfs import ProvisionError

    host_path = rec.get("host_path") or ""
    if host_path.startswith(CAPABILITY_HOST_PREFIX):
        # Held by a dashboard capability, not in a container: unlink it
        # from the capability's holder in the key cache.
        from tools.dashboard.plugins.browser import grants
        grants.forget(rec["session"], posixpath.basename(host_path.rsplit(":", 1)[-1]))
        return
    if host_path.startswith(_LEGACY_HOST_PREFIX):
        from pathlib import Path
        try:
            Path(host_path).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.exception("vault sweep: could not unlink legacy %s", host_path)
        return
    filename = posixpath.basename(rec.get("container_path") or "")
    if not filename:
        return
    from tools.dashboard import tmux_route
    if tmux_route.runtime_host(rec["session"]) is not None:
        # In a microvm session's VM: its host removes it (auto-81ddf).
        from tools.dashboard import microvm_secrets
        try:
            microvm_secrets.destroy_sync(rec["session"], [filename])
        except microvm_secrets.SecretDeliveryError as exc:
            raise ProvisionError(str(exc)) from exc
        return
    secret_ramfs.destroy_secret_file(rec["session"], filename)


#: What one pass does at most. The process waits for a pass when it ends, and
#: who is alive is asked anew for each: so a pass is short, and says when more
#: is left (``more``).
PASS_CLOSES = 5000
PASS_DESTROYS = 50
#: Who is alive is believed so long where a grant is taken away.
LIVENESS_HOLDS_S = 5.0

#: Places where destroying failed in this process: tried again after all others,
#: so that they never keep a pass from reaching those.
_failed: set[tuple] = set()


def _destroy_all(records: list[dict], most: int | None = None) -> tuple[list[str], int, bool]:
    """Destroy what *records* delivered: ``(ids that may be closed, files
    destroyed, whether some are left for the next pass)``. Many releases may
    have put the same file at the same place; it is destroyed once."""
    by_place: dict[tuple, list[dict]] = {}
    for rec in records:
        by_place.setdefault((rec["session"], rec.get("host_path"), rec.get("container_path")), []).append(rec)
    done: list[str] = []
    destroyed = 0
    for at, (place, same) in enumerate(sorted(by_place.items(), key=lambda one: one[0] in _failed)):
        if most is not None and at >= most:
            return done, destroyed, True
        try:
            _destroy_delivered(same[0])
        except Exception:
            _failed.add(place)
            logger.exception(
                "vault sweep: could not destroy delivered credential of session=%s "
                "(%d release(s), %s first) — left outstanding for retry",
                same[0]["session"], len(same), same[0]["id"])
            continue
        _failed.discard(place)
        destroyed += 1
        done += [rec["id"] for rec in same]
    return done, destroyed, False


def _close(ids: list[str], reason: str, stamp: int) -> int:
    closed = vault_audit.close(ids, reason=reason, now=stamp) if ids else 0
    if closed:
        logger.info("vault sweep: closed %d release(s) (reason=%s), %s first", closed, reason, ids[0])
    return closed


def _outlives_its_session(rec: dict) -> bool:
    """A file that isn't in the container's own mount, so that it is still
    there when the container is gone."""
    return (rec.get("host_path") or "").startswith((CAPABILITY_HOST_PREFIX, _LEGACY_HOST_PREFIX))


def sweep(
    *,
    session_exists: "Callable[[str], bool] | None",
    now: int | None = None,
    overdue_reason: str = "expired",
) -> dict:
    """One pass over the outstanding audit rows.

    * past its TTL deadline, before all bookkeeping: destroy the exact
      delivered file, then close the row *overdue_reason*. A session that is gone took its mount
      with it; there is nothing left to destroy;
    * SESSION gone before the deadline: close it ``orphaned`` — pure
      bookkeeping, except for what outlives its session.

    ``session_exists=None`` leaves the orphan-close bookkeeping for a later
    tick (an ambiguous liveness answer never drives a transition); deadline
    destruction still runs, since it needs no liveness.
    Returns ``{destroyed, closed}``, and ``more`` when a next pass should
    follow at once, with a new answer to who is alive.
    """
    began = time.monotonic()
    stamp = int(time.time() * 1000) if now is None else int(now)
    alive: dict[str, bool] = {}

    def gone(rec: dict) -> bool:
        if session_exists is None:
            return False
        session = rec["session"]
        if session not in alive:
            alive[session] = bool(session_exists(session))
        return not alive[session]

    rows = vault_audit.outstanding()
    overdue = [rec for rec in rows if rec["expires_at"] is not None and stamp >= rec["expires_at"]]
    past = {rec["id"] for rec in overdue}
    orphans = [rec for rec in rows if rec["id"] not in past and gone(rec)]

    # The grants of gone sessions, before anything that can take long: a row is
    # known by its id, whoever is alive by now, but a grant only by its session's
    # name, which may soon be in use again. They are unlinked in no time.
    held = [rec for rec in orphans if (rec.get("host_path") or "").startswith(CAPABILITY_HOST_PREFIX)]
    kept = {rec["id"] for rec in held}
    if time.monotonic() - began <= LIVENESS_HOLDS_S:
        done, destroyed, more = _destroy_all(held, PASS_DESTROYS)
    else:
        done, destroyed, more = [], 0, bool(held)
    closed = _close(done, "orphaned", stamp)

    ids = [rec["id"] for rec in overdue if gone(rec) and not _outlives_its_session(rec)]
    nothing_left = set(ids)
    done, count, left = _destroy_all([rec for rec in overdue if rec["id"] not in nothing_left], PASS_DESTROYS)
    ids = done + ids
    closed += _close(ids[:PASS_CLOSES], overdue_reason, stamp)
    more = more or left or len(ids) > PASS_CLOSES

    room = max(0, PASS_CLOSES - len(ids))
    ids = [rec["id"] for rec in orphans if rec["id"] not in kept]
    closed += _close(ids[:room], "orphaned", stamp)
    # Without anything done a pass right after this one would do no more.
    more = closed > 0 and (more or len(ids) > room)
    return {"destroyed": destroyed + count, "closed": closed, **({"more": True} if more else {})}


def on_session_end(session: str, *, now: int | None = None) -> dict:
    """The launcher's timely session-end hook: close the session's
    outstanding audit rows as ``session_end``. The delivered files died with the
    container's private mount, so there is nothing to destroy here — only the
    ledger to close, plus what outlives its session: that is destroyed BEFORE
    this returns, for a restart may deliver again right after. Idempotent and
    race-safe with the sweep."""
    stamp = int(time.time() * 1000) if now is None else int(now)
    rows = vault_audit.outstanding(session)
    outliving = [rec for rec in rows if _outlives_its_session(rec)]
    kept = {rec["id"] for rec in outliving}
    done, _destroyed, _left = _destroy_all(outliving)
    return {"closed": _close(done + [rec["id"] for rec in rows if rec["id"] not in kept], "session_end", stamp)}


def reconcile_on_startup(
    *,
    session_exists: "Callable[[str], bool] | None",
    now: int | None = None,
) -> dict:
    """The passes after a (re)start, until one leaves nothing — same as
    :func:`sweep`, with overdue audit rows closed as ``reconciled`` so the
    audit distinguishes a downtime catch-up from a live-tick close. The start
    does NOT wait for them: with 30,000 rows of a session that had ended, a
    new worker once couldn't finish starting for hours (2026-12-25)."""
    result = sweep(
        session_exists=session_exists,
        now=now,
        overdue_reason="reconciled",
    )
    logger.info(
        "vault release reconciliation: %d destroyed, %d release(s) closed%s",
        result["destroyed"], result["closed"], ", more to do" if result.get("more") else "",
    )
    return result
