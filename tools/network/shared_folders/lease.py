"""The lease on a shared folder (graph://0fba493b-78d v8, component 2).

The lease is the value of one Setting per folder,
``autonomy.org.shared-folder-lease`` keyed by folder id:
``{session, machine, persona, expires}``. Two states:

- **Free**: no value, or the value has expired.
- **Held**: the value names a live session.

Only the host of the holder's machine writes it: it claims for a live
session on that session's request, renews it once a minute while the
session lives (``expires`` = 300 s after the last renewal), and removes it
on release. A session that dies is simply not renewed, and the value
expires.

A claim is not final until it has survived one sync round: the host reads
the value back after :data:`CLAIM_WAIT_S`, and if another machine's
claim won (newest write wins in the sync loop), it backs off. A host that
later finds the value no longer naming its holder discards the holder's
uncommitted changes (the caller does that; this module only answers).

The host identifies its holder by ``(session, machine)``; ``persona`` is
for display.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

from tools.graph.schemas.shared_folder_lease import LEASE_REVISION, LEASE_SET_ID
#: ``expires`` is this long after the last renewal (operator decision, v7).
#: The value lives with the system's other time gates.
from tools.network.clock import SHARED_FOLDER_LEASE_TTL_S as LEASE_TTL_S
#: The host renews its live holders' leases this often (operator decision, v7).
RENEW_INTERVAL_S = 60
#: One sync round (fleet sync polls every 10 s) plus margin: how long a
#: claim must stand before the host treats it as won.
CLAIM_WAIT_S = 12


@dataclass(frozen=True)
class Lease:
    session: str
    machine: str
    persona: str
    expires: int

    def held(self, now: float) -> bool:
        return self.expires > now

    def names(self, session: str, machine: str) -> bool:
        return self.session == session and self.machine == machine

    def as_payload(self) -> dict:
        return {"session": self.session, "machine": self.machine,
                "persona": self.persona, "expires": self.expires}


class LeaseHeld(Exception):
    """Another session holds the lease."""

    def __init__(self, holder: Lease):
        super().__init__(f"held by {holder.session}")
        self.holder = holder


def _ops():
    from tools.graph import ops
    return ops


class LeaseStore:
    """Reads and writes one organization's lease rows.

    The settings calls are injectable so tests need no database; by default
    they are :mod:`tools.graph.ops`.
    """

    def __init__(self, org: str, *,
                 read_key: Callable[..., Any] | None = None,
                 upsert: Callable[..., Any] | None = None,
                 remove: Callable[..., Any] | None = None,
                 clock: Callable[[], float] = time.time):
        self.org = org
        self._read_key = read_key
        self._upsert = upsert
        self._remove = remove
        self.clock = clock

    # ── reading ─────────────────────────────────────────────────────────

    def _row(self, folder_id: str) -> dict | None:
        read_key = self._read_key or _ops().read_set_key
        return read_key(LEASE_SET_ID, folder_id, org=self.org, peers=[])

    def read(self, folder_id: str) -> Lease | None:
        """The stored value, expired or not; None when there is none."""
        payload = (self._row(folder_id) or {}).get("payload")
        if not isinstance(payload, dict):
            return None
        try:
            return Lease(str(payload["session"]), str(payload["machine"]),
                         str(payload["persona"]), int(payload["expires"]))
        except (KeyError, TypeError, ValueError):
            return None

    def holder(self, folder_id: str) -> Lease | None:
        """The holder while the lease is Held; None while it is Free."""
        lease = self.read(folder_id)
        return lease if lease is not None and lease.held(self.clock()) else None

    # ── writing (the holder's host only) ────────────────────────────────

    def _write(self, folder_id: str, lease: Lease) -> Lease:
        upsert = self._upsert or _ops().upsert_by_key
        upsert(LEASE_SET_ID, LEASE_REVISION, folder_id, lease.as_payload(), org=self.org)
        return lease

    def claim(self, folder_id: str, *, session: str, machine: str, persona: str) -> Lease:
        """Free → Held for *session*; a claim by the current holder renews.
        Raises :class:`LeaseHeld` when another session holds it."""
        current = self.holder(folder_id)
        if current is not None and not current.names(session, machine):
            raise LeaseHeld(current)
        return self._write(folder_id, Lease(
            session, machine, persona, int(self.clock()) + LEASE_TTL_S))

    def renew(self, folder_id: str, *, session: str, machine: str) -> Lease | None:
        """Held → Held: rewrite ``expires``. None, writing nothing, when the
        value no longer names this holder (another claim won, or it expired
        and someone else took it): the caller discards the working copy."""
        # An expired value that still names this holder is renewed too:
        # nobody else claimed the free lease, so re-taking it is a claim.
        current = self.read(folder_id)
        if current is None or not current.names(session, machine):
            return None
        return self._write(folder_id, Lease(
            session, machine, current.persona, int(self.clock()) + LEASE_TTL_S))

    def release(self, folder_id: str, *, session: str, machine: str) -> bool:
        """Held → Free: remove the value if it still names this holder.
        Returns whether a row was removed."""
        row = self._row(folder_id)
        payload = (row or {}).get("payload")
        if not isinstance(payload, dict) or payload.get("session") != session \
                or payload.get("machine") != machine:
            return False
        remove = self._remove or _ops().remove_setting
        remove(row["id"], org=self.org)
        return True
