"""Roster-driven personal-database synchronization inside the Dashboard.

The service is deliberately in-process: one scheduler owns the direct
listener and outbound peer sessions, while each SQLite operation uses a short
fresh connection on a worker thread. No file watcher, daemon, or long-lived
database transaction participates.

Each receiver acknowledges the serving database's local transaction row id
only after it verifies the terminal stream summary. A reconnect can replay the
last incomplete page safely, while an ordinary poll requests only transactions
inserted after the last completed stream.
"""

from __future__ import annotations

import asyncio
from tools.network import sqlite_defaults
import contextlib
import hashlib
import json
import os
import random
import re
import logging
import struct
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import (
    TYPE_CHECKING, Any, Awaitable, Callable, Iterable, Mapping, Sequence,
)

from tools.network import fleet_sync_telemetry
from tools.network.fleet_candidate_order import order_candidates
from tools.network.fleet_roster import RosterEntry, resolve
from tools.network.fleet_sync_channel import (
    FleetAuthenticator,
    FleetDirectServer,
    fleet_direct_connect,
)
from tools.network.fleet_sync_connection import (
    FleetSyncConnection,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from tools.network.fleet_org_channel import OrgFleetAuthenticator
from tools.network.fleet_sync.catalog import (
    AuthoredMutation,
    MAX_TRANSACTION_OPERATIONS,
    MutationCatalog,
    WatermarkError,
    attach_active_production_catalog,
    MAX_TRANSACTION_FRAME_BYTES,
)
from tools.network.fleet_sync.codec import (
    decode_mutation_frame,
    encode_mutation_frame,
)
from tools.network.fleet_sync.host_coverage import parse_host_sets
from tools.network.fleet_sync.projection import Projection, follower_accepts, host_set_ids
from tools.network.idkit import KeyPair, canonical_json
from tools.network.idkit import DelegationCert
from tools.network.relaykit.channel import MAX_MESSAGE_SIZE
from tools.network.relaykit.direct import new_session_id

logger = logging.getLogger(__name__)

#: (kind, scope) -> monotonic seconds of the last telemetry-failure log.
_TELEMETRY_FAILURE_LOGGED: dict = {}
_TELEMETRY_FAILURE_INTERVAL_S = 300.0


def _log_telemetry_failure(kind: str, scope, exc: BaseException) -> None:
    """Report a telemetry write that failed, at most once per five minutes.

    Recording must never fail a transfer — that part of the old
    ``contextlib.suppress`` was right. Failing INVISIBLY was not: a
    subtractive schema change made every write on home invalid for five
    hours (2026-09-09 18:40Z onward), and because both call sites swallowed
    the exception the only symptom was a chart that stopped moving while
    sync stayed healthy. There was not one line to grep for.

    Rate-limited because the failure mode is total and persistent: an
    unthrottled log would be the outage's second symptom.
    """
    key = (kind, str(scope))
    now = time.monotonic()
    last = _TELEMETRY_FAILURE_LOGGED.get(key)
    if last is not None and (now - last) < _TELEMETRY_FAILURE_INTERVAL_S:
        return
    _TELEMETRY_FAILURE_LOGGED[key] = now
    logger.warning(
        "fleet sync telemetry (%s) scope %r is NOT being recorded: %s: %s. "
        "Transfers are unaffected; the record is not.",
        kind, scope, type(exc).__name__, exc,
    )

#: The one wire version. Every machine in a fleet runs the same code, so
#: there is exactly one version and no negotiation: a peer that declares
#: another is refused with a typed error and the scope pauses until both
#: sides match (graph://6ad52a52-f75 principle 3).
from tools.network.fleet_sync.sweep_receive import FLEET_SYNC_PROTOCOL_VERSION
_REQUEST_FIELDS = frozenset({
    "v", "op", "roster_epoch", "resume", "compat",
})
_REQUEST_OPTIONAL_FIELDS = frozenset({"scope", "bootstrap", "watermarks", "personas"})
from tools.network.fleet_sync.sweep_receive import (
    SWEEP_BEGIN_KIND,
    SWEEP_END_KIND,
)
from tools.network.fleet_sync.write_floors import (
    WriteFloorError,
    MACHINE_WRITE_FLOOR_KIND,
    PERSONA_WRITE_FLOOR_KIND,
)

_REFUSAL_FIELDS = frozenset({"v", "kind", "digest"})
_DONE_FIELDS = frozenset(
    {
        "v", "kind", "roster_epoch", "message_count", "digest",
        "through_transaction_ref", "through_breadcrumb",
    }
)
_DONE_MAGIC = b"FSD1"
_REFUSAL_MAGIC = b"FSR1"
#: The control record a follow reply (org:follow admission) opens with, so the
#: follower can refuse any reply that is not projected (design §10.2). A
#: bootstrap sweep carries the marker on its existing ``sweep.begin``; a delta
#: reply, which otherwise opens straight with its first transaction header,
#: opens with this record instead.
PULL_BEGIN_KIND = "pull.begin"
#: A persona write floor this far BEHIND the newest position this store
#: holds, while the seal declines, is a fault worth a WARNING: a roster
#: machine's position stopped moving here while others kept writing, so this
#: member cannot claim anything the persona wrote since (auto-mmwgu). A
#: difference of positions, never an age: a quiet scope's floor ages with
#: the clock and is correct.
PERSONA_FLOOR_BEHIND_S = 600
#: An unchanged decline reason repeats at WARNING at most this often.
SEAL_DECLINE_REPEAT_S = 600
#: The typed refusal a follow pull receives when its watermark predates the
#: catalog's retention window: no delta rows follow it, and the follower
#: answers by starting a full sweep (design §10.2).
PULL_TOO_OLD_KIND = "pull-too-old"
#: The typed refusal a follow pull receives from a member that holds no
#: covered persona write floor for the organization: it cannot claim the org
#: frontier and serves nothing; the relay's failover moves the follower on
#: (graph://6ad52a52-f75 principle 5, pieces 4 and 6; bead auto-8cpnm).
FOLLOW_NO_FRONTIER_KIND = "follow-no-frontier"
_TRANSACTION_MAGIC = b"FSTX"
_OPERATION_MAGIC = b"FSO1"
_HEADER_LIMIT = 4096
_SETTINGS_HINT_LIMIT = 256
#: So many transactions to come: the sender says how many rows it has in all.
MUCH_TO_SEND = 100
#: A running sweep says at most this often that settings have landed: everybody
#: who hears it reads all of theirs again.
SWEEP_SETTINGS_HINT_S = 10.0
#: A resume trail carries the last few verified stream positions plus an
#: exponentially thinned history, so its length is logarithmic in stream age.
MAX_RESUME_BREADCRUMBS = 64


@dataclass(frozen=True, slots=True)
class MaterializedSettingsAddress:
    """One payload-free Settings address durably received through sync."""

    set_id: str
    schema_revision: int
    key: str


_settings_materialization_hook: Callable[..., object] | None = None


def set_settings_materialization_hook(hook: Callable[..., object] | None) -> None:
    """Install the process-local, best-effort post-materialization observer.
    A connector's process passes it on to the dashboard
    (tools.dashboard.settings_arrival).

    The hook is a wake hint, never synchronization authority.  It receives at
    most 256 payload-free Settings addresses and a ``gap`` flag after a delta
    transaction commits; a ``gap`` alone after a bootstrap sweep's rows commit
    and after a drain lands rows that were parked on arrival.  Hook failure can never
    fail or roll back Fleet synchronization.
    """
    global _settings_materialization_hook
    if hook is not None and not callable(hook):
        raise TypeError("settings materialization hook must be callable")
    _settings_materialization_hook = hook


def _emit_settings_materialized(
    items: Iterable[AuthoredMutation] = (), *, gap: bool = False,
) -> None:
    hook = _settings_materialization_hook
    if hook is None:
        return
    addresses: set[MaterializedSettingsAddress] = set()
    overflow = bool(gap)
    try:
        for item in items:
            mutation = item.mutation
            if mutation.table != "settings":
                continue
            address = mutation.address
            if len(address) < 3:
                overflow = True
                continue
            set_id, revision, key = address[:3]
            if (
                not isinstance(set_id, str)
                or isinstance(revision, bool)
                or not isinstance(revision, int)
                or not isinstance(key, str)
            ):
                overflow = True
                continue
            addresses.add(MaterializedSettingsAddress(set_id, revision, key))
            if len(addresses) > _SETTINGS_HINT_LIMIT:
                addresses.clear()
                overflow = True
                break
        hook(addresses=tuple(sorted(
            addresses, key=lambda row: (row.set_id, row.schema_revision, row.key)
        )), gap=overflow)
    except Exception:
        logger.warning("post-materialization Settings hint failed", exc_info=True)


class FleetSyncProtocolError(ValueError):
    """A peer sent malformed, inconsistent, or unsupported sync data."""


class FleetSyncScopeRefused(FleetSyncProtocolError):
    """A peer asked for something its connection was not admitted for. The
    reason is in the log once where it is refused
    (``FleetSyncScheduler._admitted_scope``), so no caller logs it again."""


class FleetSyncPeerUnreachable(FleetSyncProtocolError):
    """No candidate address for this peer accepted a connection.

    Distinct from every other failure because it is a property of the PEER,
    not of the scope: trying the remaining scopes would repeat the same
    failed dial once per scope. Every other failure belongs to its scope
    alone and must not decide the fate of the others.
    """


@dataclass
class OpenedPeerChannel:
    """What :func:`open_peer_channel` reached: the channel (None when every
    direct candidate failed or there was none), the address that carried it
    (``relay:<slot>`` for the relay), the last direct error, and every
    direct candidate's failure."""

    channel: Any
    address: str | None
    last_error: Exception | None
    failures: list[tuple[str, str]]


async def open_peer_channel(
    machine_pub: str,
    addresses: Sequence[str],
    *,
    authenticator,
    timeout: float,
    org_channel: "OrgFleetAuthenticator | None" = None,
    relay_slot: "tuple[str, str] | None" = None,
    relay_connector=None,
    relay_operation_id: "str | None" = None,
) -> OpenedPeerChannel:
    """Open one fleet channel to *machine_pub*: through the relay slot when
    one is given, else the first of *addresses* that connects.

    The ONE place a fleet peer channel is opened for a pull, so a scope pull
    and a shared-folder object fetch reach a peer the same way. A relay
    connect failure raises; direct failures are collected and returned with
    no channel, for the caller to decide (the scope pull falls back to the
    relay; see ``FleetSyncScheduler._relay_fallback``).
    """
    channel = None
    connected_address: str | None = None
    last_error: Exception | None = None
    candidate_failures: list[tuple[str, str]] = []
    if relay_slot is not None:
        # The carrier's channel is the same ViewerChannel shape
        # fleet_direct_connect returns, so nothing below this changes.
        from tools.network.fleet_relay_carrier import fleet_relay_connect

        persona_pub, slot_machine = relay_slot
        channel = await fleet_relay_connect(
            relay_connector, persona_pub, slot_machine,
            authenticator=authenticator,
            expected_machine_pub=machine_pub,
            claimed_machine_pub=authenticator.machine_pub,
            # The controller's id, so the relay's one-pair-per-
            # operation arbitration guards the operation the
            # controller actually opened.
            operation_id=relay_operation_id,
            timeout=timeout,
        )
        connected_address = f"relay:{slot_machine[:12]}"
    for address in addresses if relay_slot is None else ():
        try:
            channel = await fleet_direct_connect(
                address,
                authenticator=authenticator,
                expected_machine_pub=machine_pub,
                session=new_session_id(),
                timeout=timeout,
            )
            connected_address = address
            break
        except Exception as exc:
            last_error = exc
            candidate_failures.append(
                (address, f"{type(exc).__name__}: {exc}"[:160])
            )
            if org_channel is not None:
                # The org hello did not complete: rotate this node's
                # own candidate root for the next attempt and report
                # it (OrgAdmissionBundleBound.tla Rotate).
                org_channel.note_refusal(machine_pub, exc)
    return OpenedPeerChannel(channel, connected_address, last_error,
                             candidate_failures)


class FleetSyncSchemaMismatch(FleetSyncProtocolError):
    """The peer's replicated schema differs; synchronization is paused.

    Not a fault: one fleet machine upgraded before the other.  The refusal
    is typed so status surfaces show a pause, and the ordinary poll/backoff
    loop resumes automatically once the lagging machine's own software
    applies the same migration locally.
    """


class FleetSyncStreamSilence(FleetSyncProtocolError):
    """The peer's stream went silent past the decided liveness bound.

    This is the application-level liveness policy (auto-fzy8s), scoped to
    the one class the transport cannot see: a serve wedged while its event
    loop stays alive and keeps answering websocket pongs. Dead and frozen
    peers are already handled beneath it — the direct channel's pinned
    ping/pong breaks the socket and unblocks the receive in
    ``ping_interval + ping_timeout + close_timeout`` (measured 50.0s), so
    the inter-frame bound sits just above that. The exception type is the
    telemetry error code, so a wedged peer is named on the money line
    instead of sitting invisibly at ``online=1`` with zero deltas.
    """


class FleetSyncFirstFrameSilence(FleetSyncStreamSilence):
    """No first frame within the pull's bootstrap allowance.

    The one legitimately long silence in the protocol: a bootstrap serve can
    take a while to produce its first frame while it reads the frontier and
    assembles the first page. The allowance is sized for that phase; every
    later gap is a single bounded DB query or file read and gets the much
    tighter inter-frame bound.
    """


@dataclass(frozen=True)
class FleetSyncRuntimeConfig:
    """Runtime material the unlocked fleet-identity boundary must supply.

    ``peer_addresses`` maps active machine public keys to direct RelayKit
    WebSocket candidates. The peer never supplies a local database path.
    """

    #: The personal identity: machine key, root, roster, peers and database.
    #: A dashboard always has one. With personal_root_pub None the scheduler
    #: is ORG-ONLY (a host service: "no personal root, no member credential,
    #: no roster entry", graph://d8214670-eb6 Q3): no personal scope, every
    #: personal hello refused, each organization scope written under its own
    #: scope_writer_key and pulled through its org channel. An org-only
    #: config names none of the other four and sets scope_writer_key and
    #: direct_listener=False.
    machine_key: KeyPair | None = None
    personal_root_pub: str | None = None
    roster_entries: Callable[[], Iterable[RosterEntry]] | None = None
    peer_addresses: Callable[[], Mapping[str, Sequence[str]]] | None = None
    personal_db_path: Path | None = None
    roster_machine_pub: str | None = None
    delegation_cert: DelegationCert | None = None
    require_delegation: bool = False
    #: This computer's OWN machine key (the one ``roster_machine_pub`` names and
    #: an organization store is activated under). When set, every scope but
    #: "personal" seals its machine write floor with THIS key, which is the
    #: store's origin, so the floor is signer==origin and carries no certificate.
    own_machine_key: KeyPair | None = None
    listen_host: str = "127.0.0.1"
    listen_port: int = 0
    #: ``scope -> KeyPair`` this machine writes into an organization scope's
    #: store under: the store's writer identity (its activation origin) and
    #: its machine write floor's signer. None, or a None answer: machine_key,
    #: one identity for every store, as dashboards run. The host service
    #: gives each organization its own serving key, so no key is shared
    #: between its organizations (graph://d8214670-eb6 T2, R-UNLINK).
    scope_writer_key: "Callable[[str], KeyPair | None] | None" = None
    #: False: this machine refuses every sync pull (sweep and delta) and still
    #: answers fountain.* asks as a holder. The host service sets it: a member
    #: that pulls a host's store adopts the positions of rows the host may
    #: not hold and then never receives them (auto-80b38; auto-xaegu:
    #: organization sync never pulls from a host; graph://d8214670-eb6 Q7).
    serves_org_pulls: bool = True
    #: False: no direct listener is started; peers reach this machine only
    #: through its connectors' fleet-directed-stream/1 offers. The host
    #: service sets it: it binds no listener or port (auto-yhsbs.3).
    direct_listener: bool = True
    poll_interval: float = 10.0
    connect_timeout: float = 3.0
    #: async (peer_machine_pub, scope, operation_id) -> outcome mapping, or
    #: None. Set ONLY on the puller (the dashboard). When every direct address
    #: fails, the pull is delegated through this rather than dialled here:
    #: `fleet_relay_connect` needs `connector.fleet_streams`, which lives in
    #: the CONNECTOR process, and the process that pulls is not the process
    #: that holds the adapter (measured on sjc-2 2026-09-10 — the dashboard
    #: logs "fleet sync pull", the connector logs "PULL REQUEST from").
    #:
    #: Delegation rather than relocation keeps ONE controller: the puller
    #: still decides which peer and mints the operation id, and the connector
    #: is told, never choosing. Its own `peer_addresses` stays empty.
    relay_pull: "Callable[..., Awaitable[Mapping]] | None" = None
    #: ``{machine_pub: relay locator}`` for peers whose verified reachability
    #: descriptor names a serving slot (auto-e38g4), or None. Consulted for one
    #: decision only: whether a peer with NO direct address is still worth
    #: attempting. Without it such a peer was recorded discovery_unavailable
    #: and never tried -- which is precisely the peer a relay exists for.
    #: It never reorders or displaces a direct address; direct stays first.
    peer_relay_locators: "Callable[[], Mapping[str, Mapping]] | None" = None
    min_backoff: float = 0.25
    max_backoff: float = 5.0
    #: How often a followed organization is asked: one a person chose, and
    #: Autonomy's own feed, which every installation follows. Each pause is
    #: spread by a quarter either way so that installations don't ask
    #: together. After a pull that failed the pause starts at ``follow_retry``
    #: and doubles up to an hour.
    follow_interval: float = 300.0
    platform_follow_interval: float = 3600.0
    follow_retry: float = 60.0
    telemetry_recorder: Callable[..., object] | None = None
    #: Returns the locally stored resume breadcrumb trail for one
    #: (peer, scope) — each breadcrumb names one verified transaction
    #: (origin, transaction id, timestamp), newest first — never row
    #: numbers.
    resume_cursor: Callable[
        [str, str], Sequence[tuple[str, str, int]]
    ] | None = None
    #: Organization databases synchronized beside the personal one, as
    #: scope slug -> database path. The personal scope is implicit and
    #: always first. Databases share the graph schema; each keeps its own
    #: catalog, journal, peer state, and breadcrumb trails.
    sync_scopes: Callable[[], Mapping[str, Path]] | None = None
    #: Called with the scope slug after a round in which a persona write floor
    #: of that org scope was sealed here or adopted from a peer: the moment
    #: the member's advertised frontier can have moved (O-C). The dashboard
    #: wakes the org's connector, which sends the advert. Best effort.
    frontier_changed: Callable[[str], None] | None = None
    #: Peers pulled per round (stalest-first ranking fills the slots; zero
    #: or negative means every eligible peer). ONE by default (auto-mfgko):
    #: with per-origin watermarks every server can supply every origin's
    #: writes, so a second concurrent pull in the same round mostly carries
    #: the same new transactions -- measured 1.65x receipts/minimum at 3
    #: per round versus 1.00x at 1 per round (N=5, 2026-09-07). Rounds are
    #: 1-10 s apart and starvation-free, so every peer is still reached.
    max_concurrent_pulls: int = 1
    #: Stream liveness policy (auto-fzy8s). The first frame of a pull may
    #: lag for an entire server-side bootstrap sweep, so it gets its own
    #: allowance: 900s covers a ~15GB database, an
    #: order of magnitude above today's production size. Every later gap
    #: is structurally one DB query or one <=4MB file read; 60s is
    #: generous under load and sits just above the transport keepalive's
    #: measured 50s recovery, so a dead transport still surfaces as the
    #: more diagnostic ConnectionClosed rather than a silence timeout.
    pull_first_frame_allowance_s: float = 900.0
    pull_stream_silence_limit_s: float = 60.0
    #: Org channels (auto-coea3, graph://c2baad48-0a3): scope slug -> this
    #: machine's OrgFleetAuthenticator for that organization (its persona
    #: certificate, its membership proof, its adopted checkpoints). With
    #: one, the scope can be pulled from and served to a co-member's machine
    #: through the org hello; without one the scope still syncs inside the
    #: personal fleet exactly as before. Resolved fresh per round.
    org_channels: Callable[
        [], Mapping[str, "OrgFleetAuthenticator"]
    ] | None = None
    #: ``is_host(genesis_id, persona_pub) -> bool``: whether the persona an
    #: org hello admitted holds the host role in that organization's fold at
    #: the time of the request (auto-yhsbs.4; org_authority.is_host). A host
    #: admission is served Projection.HOST: the ledger and nothing else.
    #: None: no admission is a host, every org peer is served FULL as before.
    is_host: Callable[[str, str], bool] | None = None
    #: What this process holds toward each org channel, for the persona
    #: seal's decline line: scope slug -> {certificate, key_held, channel}
    #: (tools.dashboard.org_sync_channels.report). Read, never inferred:
    #: the line names the part that is missing. None = no report wired.
    org_channel_report: Callable[[], Mapping[str, Mapping]] | None = None
    #: Co-member machines outside the personal roster, as scope slug ->
    #: {machine_pub: direct address candidates}. Discovery fills this
    #: (auto-mldvv); the harness injects it. A machine that is also in the
    #: personal roster is pulled on the personal path and skipped here.
    org_peer_addresses: Callable[
        [], Mapping[str, Mapping[str, Sequence[str]]]
    ] | None = None
    #: The org's LIVE serving slots at its relay, as scope slug ->
    #: [{persona_pub, machine}], read through this machine's own connector
    #: for that org. The org-scope counterpart of the personal path's relay
    #: locators: a co-member's machine that publishes no direct address is
    #: still pulled, through the relay, exactly as a rostered peer is.
    #: First contact needs nothing else -- the relay already knows who serves
    #: the organization. None: no relay source consulted.
    org_relay_slots: Callable[
        [], Mapping[str, Sequence[Mapping[str, str]]]
    ] | None = None
    #: This machine's dialable direct addresses (fleet_direct_config
    #: advertise_addrs). With org channels, the scheduler publishes them
    #: as this machine's row in autonomy.org.fleet-reachability#1 of every
    #: org scope it has a channel for -- only when the set changes, never
    #: as a heartbeat (auto-mldvv) -- and reads co-members' rows from the
    #: same set as their addresses. None: publish nothing.
    advertised_addresses: Callable[[], Sequence[str]] | None = None
    #: Called with a peer's machine key when a pull of it failed at the
    #: transport (no candidate connected, stream write floor). The dashboard wires
    #: the reachability cache's note_failed so that peer is looked up again
    #: before the next full interval (auto-8dw0w); None: nothing.
    on_peer_failure: Callable[[str], None] | None = None
    #: Follower dial (design of record graph://5f2f5a49-00d §10.4). An async
    #: callable ``(row: dict) -> ViewerChannel`` opening the org:follow channel
    #: for one follow row (its rendezvous, link_pub and org_uuid). None uses
    #: the built-in dialer that parses the rendezvous URL and calls
    #: ``ViewerChannel.connect``; the harness injects one that reaches the test
    #: registry over the open link path.
    follow_connect: Callable[[Mapping], "Awaitable[object]"] | None = None
    #: Called with (slug, status: dict) after every follow-scope attempt so the
    #: status surface (``graph follow status``) can report the last pull, the
    #: last refusal and when the follower will retry. None: nothing recorded.
    follow_status_recorder: Callable[[str, Mapping], None] | None = None


#: How long a source that cannot cover this store's pinned bootstrap
#: frontier waits before it is pulled again (auto-hv2u5). Its own frontier can
#: grow as it syncs, so it is retried rather than dropped.
BOOTSTRAP_WAIT_RETRY_S = 300.0


def _rw_uri(path) -> str:
    """A SQLite URI that opens *path* read-write and never creates it."""
    from urllib.parse import quote

    return f"file:{quote(str(path), safe='/')}?mode=rw"


def _store_carries_capture(path: Path) -> bool:
    """True when *path* exists and its fleet-sync capture triggers are
    installed -- the fact ``_store_for``'s activation cache stands for."""
    import sqlite3

    if not Path(path).exists():
        return False
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return False
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' "
            "AND name LIKE 'fleet_sync_%'"
        ).fetchone()
        return bool(row and row[0])
    except sqlite3.Error:
        return False
    finally:
        conn.close()


#: File stems in data/orgs/ that are never an organization scope. "personal"
#: and "machine" are the operator's local stores, which live beside the
#: directory; the rest are artefacts of a path resolver that creates what it
#: is asked to resolve.
_NON_SCOPE_STEMS: frozenset[str] = frozenset({"personal", "machine", "None", "none", ""})
#: Stub files already reported by discover_org_sync_scopes (once each).
_STUBS_LOGGED: set[Path] = set()
#: An organization slug: lowercase alphanumeric with dashes. Deliberately
#: refuses a bare uuid, which is how the same org appeared twice.
def discover_org_sync_scopes() -> dict[str, Path]:
    """Organization databases present on this machine, by slug.

    Resolved fresh on every round so an organization created mid-run joins
    synchronization without a restart. The personal database is excluded —
    it is the implicit first scope.
    """
    from tools.graph.db import _org_db_path

    orgs_dir = Path(_org_db_path("personal")).parent / "orgs"
    if not orgs_dir.is_dir():
        return {}
    scopes: dict[str, Path] = {}
    from tools.graph import org_ops
    from tools.graph.db import is_org_slug

    for candidate in sorted(orgs_dir.glob("*.db")):
        slug = candidate.stem
        # ONE DEFINITION OF "IS THIS AN ORG", shared with db.is_org_slug.
        # This site used to carry its own `_SLUG_RE`, which requires a leading
        # LETTER and therefore rejected a uuid beginning with a digit while
        # admitting one beginning with a-f: home's stray `2d4b90cb-….db` was
        # excluded by luck of a leading '2', and an organization's own org_uuid
        # `c7d1f3a2-…` would have been surfaced as an organization to
        # synchronize. 6 of 16 possible first characters. Measured 2026-09-10.
        if slug in _NON_SCOPE_STEMS or ":" in slug or not is_org_slug(slug):
            # A file in this directory is only a scope if its name is a real
            # organization slug. Path resolution can MINT a database at a
            # computed path (GraphDB defaults to create=True), so a bad path
            # leaves a stray file here rather than raising -- observed as
            # 'None.db' from a str(None) path and as a uuid-named file beside
            # the slug-named one. Surfacing those as scopes made the sync
            # engine try to pull organizations that do not exist.
            continue
        if not org_ops.is_org_file(candidate):
            # A stub (no orgs row) is not a scope (auto-iyv7w): pulling it
            # kept writing an empty ledger no inventory lists. Said once.
            if candidate not in _STUBS_LOGGED:
                _STUBS_LOGGED.add(candidate)
                logger.warning(
                    "fleet sync: %s has no orgs row; it is a stub, not an "
                    "organization, and is not synced", candidate)
            continue
        scopes[slug] = candidate
    return scopes


def forget_kicked_org_scopes(*, disarm=None) -> list:
    """Forget every organization this machine holds that the fleet org roster
    has kicked, matched on (slug, org id) (auto-5pafd).

    A Forget on one machine writes the kick; each other machine of the fleet
    runs the same Forget at its next round: the backup kept beside the store,
    the org's bookkeeping removed, every leftover reported in the log. An org
    under the same slug with a different org id is not touched. A Forget that
    refuses (a genuine cross-DB reference) is logged and the org kept: the
    operator resolves it. *disarm(slug)* drops the org's sync channel first
    (org_sync_channels.disarm in the dashboard). Returns the reports.

    Nothing is forgotten while an organization comes in here: one that is
    joined again counts as left until its joining is through."""
    from tools.graph import org_ops

    if not org_ops.COMING_IN.acquire(blocking=False):
        return []                                        # the next round sees to it
    try:
        return _forget_kicked(disarm)
    finally:
        org_ops.COMING_IN.release()


def _forget_kicked(disarm) -> list:
    from tools.graph import org_ops
    from tools.network import fleet_org_roster

    kicked = fleet_org_roster.kicked_orgs()
    if not kicked:
        return []
    reports = []
    _remove_kicked_stubs({slug for slug, _org_id in kicked})
    for ref in org_ops.list_orgs():
        if (ref.slug, ref.id) not in kicked or ref.type == "followed":
            continue        # one they follow since is here because of that
        if disarm is not None:
            disarm(ref.slug)
        try:
            report = org_ops.remove_org(ref.slug, kick=False)
        except org_ops.OrgReferencedError as refused:
            logger.warning(
                "fleet org roster: %s was forgotten on another machine, but not here: %s (%s)",
                ref.slug, refused,
                "; ".join(f"{r.org}/{r.set_id} key={r.key}" for r in refused.references))
            continue
        logger.info(
            "fleet org roster: forgot %s (forgotten on another machine): backup %s; leftovers: %s",
            ref.slug, report.backup,
            "; ".join(f"{r.store}/{r.set_id} key={r.key} "
                      f"{'removed' if r.removed else (r.note or 'left')}"
                      for r in report.leftovers) or "none")
        reports.append(report)
    return reports


def _remove_kicked_stubs(kicked_slugs: set[str]) -> list[Path]:
    """Remove the stub file (no orgs row) of every kicked org slug
    (auto-iyv7w). A stub carries no org id, so forget_kicked_org_scopes'
    (slug, org id) match never reaches it, and the kick could never clear it.
    It holds no organization, mostly only an empty ledger; what else it holds
    is put aside first, and the log says so. A file that IS an organization is never touched here:
    it is the (slug, org id) path's."""
    from tools.graph import org_ops
    from tools.graph.db import _org_db_path

    orgs_dir = Path(_org_db_path("personal")).parent / "orgs"
    removed = []
    for slug in sorted(kicked_slugs):
        path = orgs_dir / f"{slug}.db"
        if slug in _NON_SCOPE_STEMS or not path.exists() or org_ops.is_org_file(path):
            continue
        if org_ops.clear_stub(path):
            logger.info("fleet org roster: %s was a stub of the kicked organization %s", path, slug)
            removed.append(path)
    return removed


def materialize_org_scopes_from_roster() -> list[str]:
    """Create the local ``orgs/<slug>.db`` stub for every org in the SYNCED
    org roster that this machine does not yet have, so ``discover_org_sync_scopes``
    finds it and the org-DB sync fills it.

    This is the receiver-side bootstrap that closes the org chicken-and-egg: a
    fresh fleet member learns its orgs from the ``autonomy.fleet.org-roster``
    record (carried by the personal-scope sync), not from whichever DB files
    happen to exist locally. The stub is created with the roster's recorded
    ``org_id`` so it is the SAME org as home's, not merely the same slug.
    Idempotent: an org whose DB already exists is left untouched, and one
    malformed entry never aborts the rest. Returns the slugs newly created.
    """
    from tools.graph.db import GraphDB, _org_db_path
    from tools.network import fleet_org_roster

    try:
        roster = fleet_org_roster.current_orgs()
    except Exception:
        return []
    if not roster:
        return []
    orgs_dir = Path(_org_db_path("personal")).parent / "orgs"
    created: list[str] = []
    for slug, entry in sorted(roster.items()):
        if not slug or slug == "personal" or ":" in slug:
            continue
        path = orgs_dir / f"{slug}.db"
        if path.exists():
            continue
        try:
            GraphDB.create_org_db(
                slug, type_="shared", org_id=entry.org_id, path=path,
            ).close()
            created.append(slug)
        except FileExistsError:
            # Raced with another round or a concurrent create — the file is
            # there now, which is all we needed.
            continue
        except Exception:
            # A single bad entry (unwritable path, bad id) must not stop the
            # rest of the fleet's orgs from bootstrapping.
            continue
    return created


def _enabled_follow_rows() -> list[tuple[str, dict]]:
    """The enabled ``autonomy.org.follow#1`` rows as ``(slug, payload)``.

    Read from the personal store (the set's home); every failure is an empty
    list, never a raise, so the follow machinery never destabilizes a round."""
    try:
        from tools.graph import settings_ops
        from tools.graph.schemas.org_follow import (
            ORG_FOLLOW_REVISION, ORG_FOLLOW_SET_ID,
        )
    except Exception:
        return []
    try:
        members = settings_ops.read_set(
            ORG_FOLLOW_SET_ID, org=None, peers=[],
            target_revision=ORG_FOLLOW_REVISION,
        )
    except Exception:
        return []
    rows: list[tuple[str, dict]] = []
    for member in members:
        payload = member.payload if isinstance(member.payload, dict) else {}
        if not payload.get("enabled"):
            continue
        slug = member.key
        if not slug or not isinstance(slug, str):
            continue
        rows.append((slug, payload))
    return rows


#: Follow seeding runs every round; a refusal or a supersession is said once
#: per process per (kind, slug, ids), not every 12 s.
_FOLLOW_LOGGED: set[tuple] = set()


def _log_follow_once(key: tuple, emit, message: str, *args) -> None:
    if key in _FOLLOW_LOGGED:
        return
    _FOLLOW_LOGGED.add(key)
    emit(message, *args)


def _member_org_uuid(slug: str) -> str | None:
    """The registry org_uuid of the organization this node is a member of
    under *slug*, from its network binding row; None when no binding is
    held (a member store's orgs.id is not that uuid)."""
    from tools.graph import settings_ops
    from tools.graph.schemas.network_identity import NETWORK_BINDING_SET_ID

    try:
        members = settings_ops.read_owned_set(NETWORK_BINDING_SET_ID, org=slug).members
    except Exception:
        return None
    for member in sorted(members, key=lambda m: m.key):
        payload = member.payload if isinstance(member.payload, dict) else {}
        value = payload.get("org_uuid")
        if isinstance(value, str) and value:
            return value
    return None


def materialize_follow_scopes() -> list[str]:
    """Create the local read-only mirror ``orgs/<slug>.db`` for every enabled
    followed organization this machine does not yet have, so
    :func:`discover_org_sync_scopes` finds it and ``_sync_follow_scope`` fills
    it (design of record graph://5f2f5a49-00d §10.4).

    The stub is created with ``type_="followed"`` and the followed org's
    ``org_uuid`` so the mirror IS that organization (the existing peer read
    path serves it as a public-surface peer). Idempotent: an existing mirror is
    left untouched; a mirror whose ``orgs.id`` disagrees with the follow row's
    ``org_uuid`` is a slug collision (D7) and is refused with a report naming
    BOTH ids, never silently reused. Returns the slugs newly created.
    """
    from tools.graph.db import GraphDB, _org_db_path

    rows = _enabled_follow_rows()
    if not rows:
        return []
    orgs_dir = Path(_org_db_path("personal")).parent / "orgs"
    created: list[str] = []
    for slug, payload in rows:
        org_uuid = payload.get("org_uuid")
        if not org_uuid or not isinstance(org_uuid, str):
            continue
        path = orgs_dir / f"{slug}.db"
        if path.exists():
            # Slug collision guard (D7): a mirror already on disk must be the
            # SAME organization this follow names. A local org (or a mirror of
            # a different org) sharing the slug is refused, loudly, naming both
            # ids — never reused as if it were the followed org.
            import sqlite3 as _sqlite3

            existing_id = existing_type = None
            try:
                conn = _sqlite3.connect(
                    f"file:{path}?mode=ro", uri=True, timeout=2.0
                )
                try:
                    r = conn.execute("SELECT id, type FROM orgs LIMIT 1").fetchone()
                    existing_id, existing_type = (r[0], r[1]) if r else (None, None)
                finally:
                    conn.close()
            except Exception:
                existing_id = existing_type = None
            if existing_id is not None and existing_type != "followed":
                # A MEMBER store under this slug (type shared/personal): this
                # node holds the organization itself, and membership
                # supersedes the follow (join-after-follow, design of record
                # graph://5f2f5a49-00d D7). A member store's orgs.id is a
                # locally minted id, not the registry org_uuid the follow row
                # names, so the two never compare equal: Home, a member of
                # autonomy with the bootstrap follow row seeded, was refused
                # every round for two days (4,630 lines, 2026-09-27..29). The
                # registry binding, when this node holds one, is the only id
                # comparable with the follow's; a binding naming ANOTHER org
                # is the real slug collision.
                bound = _member_org_uuid(slug)
                if bound is not None and bound != org_uuid:
                    _log_follow_once(
                        ("collision", slug, bound, org_uuid), logger.error,
                        "follow: refusing to mirror org %r — this node is a member of "
                        "an organization under that slug whose registry org_uuid is %s, "
                        "but the follow names org_uuid %s. Resolve the slug collision "
                        "before following (design of record graph://5f2f5a49-00d D7).",
                        slug, bound, org_uuid,
                    )
                    continue
                _log_follow_once(
                    ("superseded", slug, org_uuid), logger.info,
                    "follow: %r is an organization this node is a member of (%s); "
                    "the enabled follow row for org_uuid %s is superseded by membership "
                    "and not mirrored", slug, path, org_uuid,
                )
                continue
            if existing_id is not None and str(existing_id) != org_uuid:
                _log_follow_once(
                    ("collision", slug, str(existing_id), org_uuid), logger.error,
                    "follow: refusing to mirror org %r — a database at %s "
                    "already exists with orgs.id %s, but the follow names "
                    "org_uuid %s. Resolve the slug collision before following "
                    "(design of record graph://5f2f5a49-00d D7).",
                    slug, path, existing_id, org_uuid,
                )
                continue
            if existing_id is None:
                # A stub with no orgs row: a path resolver minted the file
                # before this seeding ran (first run reads the org's settings
                # through GraphDB, which creates what it is asked to open).
                # Left alone it stays an untyped member scope forever and the
                # follow path never sees it. Adopt it as the mirror.
                try:
                    GraphDB.adopt_org_db(
                        slug, type_="followed", org_id=org_uuid, path=path,
                    ).close()
                    logger.warning(
                        "follow: adopted the untyped stub at %s as the "
                        "followed mirror of %r (%s)", path, slug, org_uuid,
                    )
                    created.append(slug)
                except Exception:
                    logger.warning(
                        "follow: could not adopt the stub at %s for %r",
                        path, slug, exc_info=True,
                    )
            continue
        try:
            GraphDB.create_org_db(
                slug, type_="followed", org_id=org_uuid, path=path,
            ).close()
            created.append(slug)
        except FileExistsError:
            continue
        except Exception:
            logger.warning(
                "follow: could not create mirror for %r", slug, exc_info=True,
            )
            continue
    return created


#: With a random source, selection draws from the stalest pool of this many
#: times the limit (at least 3), so fairness holds while lockstep breaks.
RANK_POOL_FACTOR = 3


def last_contact_weights(
    last_success_ns: Mapping[str, int],
    last_attempt_ns: Mapping[str, int],
) -> dict[str, int]:
    """Per peer, when this machine last spoke to it: the later of its newest
    recorded success and its newest sync attempt (a pull started, success
    or failure). The staleness rank_peers orders on; *last_success_ns* is
    read, never changed, and keeps meaning success for its other readers.

    Ranking on success alone let a peer that always fails stay among the
    stalest forever, so with one pull per round three unservable peers took
    every round and no healthy peer was pulled for minutes (auto-o7dh8, SJC-4
    2026-11-22: 31 of 41 pulls). An attempt, failed or not, moves the peer to
    the back exactly as a success does. Successes are durable (peer state);
    attempts are in memory, so after a restart a failing peer costs one try.
    """
    out = {str(k): int(v or 0) for k, v in last_success_ns.items()}
    for key, ns in last_attempt_ns.items():
        if int(ns or 0) > out.get(key, 0):
            out[key] = int(ns)
    return out


def rank_peers(
    candidates: Sequence[str],
    last_contact_ns: Mapping[str, int],
    *,
    limit: int,
    rng=None,
) -> list[str]:
    """Stalest-first bounded peer selection for one sync round.

    *last_contact_ns* is when this machine last spoke to each peer: the
    scheduler passes last_contact_weights, the newer of the peer's last
    recorded success and its last sync attempt, so a peer just tried ranks
    last whether or not the pull succeeded. A peer never
    tried and never synced ranks ahead of every other, so a machine
    returning from a long absence -- or never yet synced -- fills the first
    slot on its first eligible round. Starvation-free because every selected
    peer's weight advances: an unselected peer's staleness only grows,
    monotonically raising its rank until selected.

    Without ``rng`` ties break on the key and rounds are deterministic
    (tests). With ``rng`` (production: each scheduler's own Random) the
    pick is uniform among the RANK_POOL_FACTOR x limit stalest candidates.
    The deterministic tie-break made every machine of a fresh fleet rank
    the SAME peer first and rotate in lockstep: one hot server per round
    (19 pullers on one machine at N=20, 2026-09-07) and no gossip fan-out,
    so a write needed ~N rounds to spread instead of ~log N. Pull gossip
    on a complete graph converges in about log2(N) + ln(N) rounds only when
    each machine picks independently at random.
    """
    if rng is None:
        ordered = sorted(
            candidates,
            key=lambda pub: (last_contact_ns.get(pub) or 0, pub),
        )
        if limit <= 0:
            return ordered
        return ordered[:limit]
    ordered = sorted(
        candidates,
        key=lambda pub: (last_contact_ns.get(pub) or 0, rng.random()),
    )
    if limit <= 0:
        return ordered
    # Measured 2026-09-07 (N=50, poll 1 s, one pull per round, this box):
    # whole-roster uniform random 16.8 s settle vs 15.6 s for this pool.
    # Selection width is not a settle lever; the pool stays narrow for
    # the fairness it gives a returning peer.
    pool = ordered[:max(RANK_POOL_FACTOR * limit, 3)]
    if len(pool) <= limit:
        return pool
    return rng.sample(pool, limit)


def roster_epoch(entries: Iterable[RosterEntry], root_pub: str) -> str:
    active = sorted(resolve(entries, anchor_root_pub=root_pub))
    return hashlib.sha256(
        b"autonomy.network.fleet-sync.roster-epoch.v1\n"
        + canonical_json(active)
    ).hexdigest()


def _json_loose(raw: bytes) -> dict:
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FleetSyncProtocolError(
            "fleet stream control frame is not JSON"
        ) from exc
    if not isinstance(value, dict):
        raise FleetSyncProtocolError(
            "fleet stream control frame must be an object"
        )
    return value


def _json_object(raw: bytes, fields: frozenset[str], what: str) -> dict:
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise FleetSyncProtocolError(f"{what} is not valid JSON") from exc
    if not isinstance(value, dict) or set(value) != fields:
        raise FleetSyncProtocolError(
            f"{what} must carry exactly {sorted(fields)}"
        )
    if value["v"] != FLEET_SYNC_PROTOCOL_VERSION:
        raise FleetSyncProtocolError(
            f"unsupported {what} version: {value['v']!r}"
        )
    return value


def encode_breadcrumb(breadcrumb: tuple[str, str, int]) -> dict:
    origin, transaction, timestamp = breadcrumb
    return {"origin": origin, "transaction": transaction, "timestamp": timestamp}


def decode_breadcrumb(value: object, what: str) -> tuple[str, str, int]:
    if not isinstance(value, dict) or set(value) != {
        "origin", "transaction", "timestamp"
    }:
        raise FleetSyncProtocolError(f"{what} has wrong fields")
    origin = value["origin"]
    transaction = value["transaction"]
    timestamp = value["timestamp"]
    if (
        not isinstance(origin, str)
        or len(origin) != 64
        or any(ch not in "0123456789abcdef" for ch in origin)
    ):
        raise FleetSyncProtocolError(f"{what} origin is malformed")
    if not isinstance(transaction, str) or not transaction:
        raise FleetSyncProtocolError(f"{what} transaction is malformed")
    if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
        raise FleetSyncProtocolError(f"{what} timestamp is malformed")
    return origin, transaction, timestamp


def _require_hex64(value: object, what: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise FleetSyncProtocolError(f"{what} is malformed")
    return value


def encode_schema_refusal(
    *, digest: str, version: int = FLEET_SYNC_PROTOCOL_VERSION,
    built_at: str | None = None,
) -> bytes:
    body = {
        "v": version,
        "kind": "schema-refused",
        "digest": _require_hex64(digest, "schema refusal digest"),
    }
    # built_at is the serving side's build timestamp — informational, so the
    # puller can tell the operator WHICH build the incompatible peer runs, not
    # just that a hash differs. Optional: an older peer omits it and the digest
    # comparison (the authoritative compatibility key) is unchanged.
    if built_at is not None:
        body["built_at"] = str(built_at)
    return _REFUSAL_MAGIC + canonical_json(body)


def decode_schema_refusal(raw: bytes) -> tuple[str, str | None]:
    """Return ``(digest, built_at)`` — built_at is None from an older peer."""
    if not raw.startswith(_REFUSAL_MAGIC):
        raise FleetSyncProtocolError("fleet sync refusal has wrong magic")
    try:
        value = json.loads(raw[len(_REFUSAL_MAGIC):])
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise FleetSyncProtocolError("fleet sync refusal is not valid JSON") from exc
    if (
        not isinstance(value, dict)
        or not _REFUSAL_FIELDS <= set(value)
        or not set(value) <= (_REFUSAL_FIELDS | {"built_at"})
        or value["v"] != FLEET_SYNC_PROTOCOL_VERSION
        or value["kind"] != "schema-refused"
    ):
        raise FleetSyncProtocolError("fleet sync refusal is malformed")
    built_at = value.get("built_at")
    if built_at is not None and not isinstance(built_at, str):
        raise FleetSyncProtocolError("fleet sync refusal built_at is malformed")
    return _require_hex64(value["digest"], "fleet sync refusal digest"), built_at


def encode_follow_too_old_refusal(
    *, scope: str, version: int = FLEET_SYNC_PROTOCOL_VERSION,
) -> bytes:
    """A typed too-old refusal for a follow pull whose watermark predates the
    catalog's retention window. It opens (and is) the whole reply: no delta
    rows follow. The follower answers by starting a full sweep (§10.2)."""
    return _REFUSAL_MAGIC + canonical_json({
        "v": version, "kind": PULL_TOO_OLD_KIND, "scope": scope,
    })


def encode_follow_no_frontier_refusal(
    *, scope: str, version: int = FLEET_SYNC_PROTOCOL_VERSION,
) -> bytes:
    """A typed refusal for a follow pull served by a member that holds no
    covered persona write floor for the organization, so it cannot claim an
    org frontier. It is the whole reply: no rows follow."""
    return _REFUSAL_MAGIC + canonical_json({
        "v": version, "kind": FOLLOW_NO_FRONTIER_KIND, "scope": scope,
    })


def is_follow_too_old_refusal(raw: bytes) -> bool:
    """Whether *raw* is the typed too-old refusal a follow pull may receive."""
    if not raw.startswith(_REFUSAL_MAGIC):
        return False
    try:
        value = json.loads(raw[len(_REFUSAL_MAGIC):])
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return False
    return isinstance(value, dict) and value.get("kind") == PULL_TOO_OLD_KIND


def _follow_refusal_kind(raw: bytes) -> str | None:
    """The ``kind`` of a refusal frame (``schema-refused``, ``pull-too-old``,
    ``follow-no-frontier``), or None if it is not a well-formed refusal."""
    if not raw.startswith(_REFUSAL_MAGIC):
        return None
    try:
        value = json.loads(raw[len(_REFUSAL_MAGIC):])
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return None
    return value.get("kind") if isinstance(value, dict) else None


class _FollowRefusal(Exception):
    """A post-handshake typed refusal on a follow reply (too-old / no-frontier):
    the follower backs off and retries, and ``graph follow status`` reports the
    refusal (operator ruling 2026-09-20, record v10). ``kind`` is the outcome
    string the scheduler records and returns."""

    def __init__(self, kind: str):
        self.kind = kind
        super().__init__(kind)


def _parse_follow_rendezvous(rendezvous: str) -> tuple[str, str]:
    """Split a stored ``org:follow`` rendezvous (``https://host[:port]/l/<token>``,
    fragment already stripped) into the relay websocket base and the link token.
    ``http(s)`` maps to ``ws(s)``; a bare ``ws(s)`` base is passed through."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(rendezvous)
    scheme = {"http": "ws", "https": "wss"}.get(parts.scheme, parts.scheme)
    token = parts.path.rstrip("/").rsplit("/", 1)[-1]
    relay = urlunsplit((scheme, parts.netloc, "", "", ""))
    return relay, token


def watermarks_from_trail(
    resume_trail: Sequence[tuple[str, str, int]] | None,
) -> dict[str, int]:
    """Per-origin watermarks a breadcrumb trail proves: the newest
    timestamp the peer verified from each origin named in the trail."""
    out: dict[str, int] = {}
    for origin, _transaction_id, timestamp_ns in resume_trail or ():
        try:
            ts = int(timestamp_ns)
        except (TypeError, ValueError):
            continue
        if ts > out.get(str(origin), 0):
            out[str(origin)] = ts
    return out


def serve_bootstrap_decision(resume_position: int, requested: bool) -> bool:
    """A bootstrap sweep goes ONLY to a machine that declares it holds no
    sync state (``requested`` = the puller's bootstrap flag) and whose trail
    resolves to nothing. Every other unresolved puller is served the
    retained journal from its oldest surviving frame.

    Under the served-ack pruning invariant no active peer is ever behind the
    retained floor, so the prefix a replay omits is content the puller
    already holds.
    """
    return resume_position == 0 and requested


def encode_pull_request(
    epoch: str,
    *,
    compat: str,
    resume: Sequence[tuple[str, str, int]] = (),
    scope: str = "personal",
    bootstrap: bool = False,
    version: int = FLEET_SYNC_PROTOCOL_VERSION,
    watermarks: Mapping[str, int] | None = None,
    personas: Mapping[str, int] | None = None,
) -> bytes:
    """Ask for every journal transaction after a content-addressed position.

    ``watermarks`` (design of record graph://1155b8f4-8cf) is the puller's
    per-origin map ``{author_pub: max timestamp_ns held}``. A server that
    receives it serves, per origin, only transactions newer than the
    puller's watermark for that origin and never the puller's own writes --
    so each write crosses the wire to each machine once, whichever server
    it comes from. The trail stays for servers that predate the field.

    ``resume`` is the puller's verified breadcrumb trail, newest first.  It
    names transactions, never the serving database's private row numbers,
    so the server recomputes the position from its own journal on every
    pull and a server restored from backup is re-served from the newest
    breadcrumb it still holds.
    """
    if len(resume) > MAX_RESUME_BREADCRUMBS:
        raise FleetSyncProtocolError("fleet sync resume trail exceeds bound")
    if version != FLEET_SYNC_PROTOCOL_VERSION:
        raise FleetSyncProtocolError("fleet sync request version is unsupported")
    body = {
        "v": version,
        "op": "pull",
        "roster_epoch": epoch,
        "compat": _require_hex64(compat, "fleet sync compat digest"),
        "resume": [
            encode_breadcrumb(breadcrumb) for breadcrumb in resume
        ],
    }
    # The personal scope keeps the historical request bytes, so a fleet with
    # mixed software versions synchronizes its personal database regardless;
    # only organization-scope pulls carry the field an older server refuses.
    if scope != "personal":
        if not scope or not isinstance(scope, str) or ":" in scope:
            raise FleetSyncProtocolError("fleet sync scope is malformed")
        body["scope"] = scope
    if bootstrap:
        body["bootstrap"] = True
    if personas:
        # The persona write floors the puller already holds, so the server sends
        # only newer ones (auto-mmwgu). Same bound and shape as watermarks.
        if len(personas) > MAX_WATERMARK_ORIGINS:
            raise FleetSyncProtocolError("fleet sync personas map exceeds bound")
        body["personas"] = {
            _require_hex64(persona, "fleet sync persona"): int(value)
            for persona, value in sorted(personas.items())
        }
    if watermarks is not None:
        if len(watermarks) > MAX_WATERMARK_ORIGINS:
            raise FleetSyncProtocolError("fleet sync watermark map exceeds bound")
        body["watermarks"] = {
            _require_hex64(origin, "fleet sync watermark origin"): int(value)
            for origin, value in sorted(watermarks.items())
        }
    return canonical_json(body)


#: Different reasons said for one peer before it is served: a peer chooses the names it asks with.
MAX_REFUSALS_SAID = 8

#: Bound on the per-origin map: a roster, not the world.
MAX_WATERMARK_ORIGINS = 4096


def decode_pull_request(
    raw: bytes,
) -> tuple[str, tuple[tuple[str, str, int], ...], str, str, bool, int, bool, dict[str, int] | None]:
    """-> (epoch, resume trail, compat, scope, bootstrap, version, watermarks,
    personas)."""
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise FleetSyncProtocolError(
            "fleet sync request is not valid JSON"
        ) from exc
    if (
        not isinstance(value, dict)
        or not _REQUEST_FIELDS <= set(value)
        or not set(value) <= (_REQUEST_FIELDS | _REQUEST_OPTIONAL_FIELDS)
    ):
        raise FleetSyncProtocolError(
            f"fleet sync request must carry {sorted(_REQUEST_FIELDS)} "
            f"plus only {sorted(_REQUEST_OPTIONAL_FIELDS)}"
        )
    if value["v"] != FLEET_SYNC_PROTOCOL_VERSION:
        raise FleetSyncProtocolError("unsupported fleet sync request version")
    version = int(value["v"])
    scope = value.get("scope", "personal")
    if not isinstance(scope, str) or not scope or ":" in scope:
        raise FleetSyncProtocolError("fleet sync scope is malformed")
    bootstrap = value.get("bootstrap", False)
    if not isinstance(bootstrap, bool):
        raise FleetSyncProtocolError("fleet sync bootstrap flag must be bool")
    watermarks = value.get("watermarks")
    if watermarks is not None:
        if (
            not isinstance(watermarks, dict)
            or len(watermarks) > MAX_WATERMARK_ORIGINS
            or any(
                not isinstance(k, str) or len(k) != 64
                or isinstance(v, bool) or not isinstance(v, int) or v < 0
                for k, v in watermarks.items()
            )
        ):
            raise FleetSyncProtocolError("fleet sync watermark map is malformed")
        watermarks = {str(k): int(v) for k, v in watermarks.items()}
    personas = value.get("personas")
    if personas is not None:
        if (
            not isinstance(personas, dict)
            or len(personas) > MAX_WATERMARK_ORIGINS
            or any(
                not isinstance(k, str) or len(k) != 64
                or not isinstance(v, int) or isinstance(v, bool) or v < 0
                for k, v in personas.items()
            )
        ):
            raise FleetSyncProtocolError("fleet sync personas map is malformed")
        personas = {str(k): int(v) for k, v in personas.items()}
    if value["op"] != "pull":
        raise FleetSyncProtocolError("unsupported fleet sync operation")
    epoch = _require_hex64(value["roster_epoch"], "fleet sync roster_epoch")
    compat = _require_hex64(value["compat"], "fleet sync compat digest")
    resume = value["resume"]
    if not isinstance(resume, list) or len(resume) > MAX_RESUME_BREADCRUMBS:
        raise FleetSyncProtocolError("fleet sync resume trail is malformed")
    return epoch, tuple(
        decode_breadcrumb(entry, "fleet sync resume breadcrumb")
        for entry in resume
    ), compat, scope, bootstrap, version, watermarks, personas


def encode_transaction_header(
    origin: str, transaction_id: str, operations: int,
    *, group: int, last: bool,
) -> bytes:
    """One header frame opens a transaction group.

    The origin, transaction id, and operation count are sent once here
    instead of being repeated inside every operation frame — the wire
    wrapper changes; mutation frame bytes, candidate hashes, and journal
    storage are untouched.

    ``group`` is this group's index within the transaction and ``last``
    whether it is the transaction's final group, so the receiver knows when
    a multi-group transaction is COMPLETE and can advance its
    contiguous-prefix cursor past it (graph://d9153c5a-76e O-G). Without
    them a crash between two groups stranded the rest forever.
    """
    header = canonical_json({
        "origin": origin,
        "transaction": transaction_id,
        "operations": operations,
        "group": int(group),
        "last": bool(last),
    })
    if len(header) > _HEADER_LIMIT:
        raise FleetSyncProtocolError(
            "fleet transaction header exceeds the channel bound"
        )
    return _TRANSACTION_MAGIC + header


def decode_transaction_header(raw: bytes) -> tuple[str, str, int, int, bool]:
    if not raw.startswith(_TRANSACTION_MAGIC):
        raise FleetSyncProtocolError("fleet transaction header has wrong magic")
    try:
        header = json.loads(raw[len(_TRANSACTION_MAGIC):])
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FleetSyncProtocolError(
            "fleet transaction header is not valid JSON"
        ) from exc
    if not isinstance(header, dict) or set(header) != {
        "origin", "transaction", "operations", "group", "last"
    }:
        raise FleetSyncProtocolError("fleet transaction header has wrong fields")
    origin = header["origin"]
    transaction = header["transaction"]
    operations = header["operations"]
    if (
        not isinstance(origin, str)
        or len(origin) != 64
        or any(ch not in "0123456789abcdef" for ch in origin)
    ):
        raise FleetSyncProtocolError("fleet transaction origin is malformed")
    if not isinstance(transaction, str) or not transaction:
        raise FleetSyncProtocolError("fleet transaction id is malformed")
    if (
        not isinstance(operations, int)
        or isinstance(operations, bool)
        or not 1 <= operations <= MAX_TRANSACTION_OPERATIONS
    ):
        raise FleetSyncProtocolError(
            "fleet transaction operation count is malformed"
        )
    group, last = header["group"], header["last"]
    if (
        not isinstance(group, int) or isinstance(group, bool) or group < 0
        or not isinstance(last, bool)
    ):
        raise FleetSyncProtocolError("fleet transaction group fields are malformed")
    return origin, transaction, operations, group, last


def encode_operation_frame(item: AuthoredMutation) -> bytes:
    """Protocol v4: a bare operation — index plus canonical mutation bytes."""
    frame = encode_mutation_frame(item.mutation)
    message = (
        _OPERATION_MAGIC
        + struct.pack(">I", item.operation_index)
        + frame
    )
    if len(message) > MAX_MESSAGE_SIZE:
        raise FleetSyncProtocolError(
            "originated mutation exceeds the fleet channel message bound"
        )
    return message


def decode_operation_frame(raw: bytes):
    if len(raw) < 9 or not raw.startswith(_OPERATION_MAGIC):
        raise FleetSyncProtocolError("fleet operation frame has wrong magic")
    operation = struct.unpack(">I", raw[4:8])[0]
    try:
        mutation = decode_mutation_frame(raw[8:])
    except Exception as exc:
        raise FleetSyncProtocolError("fleet mutation frame is malformed") from exc
    return operation, mutation


def _sweep_run_frames(run, origin: str | None = None):
    """One contiguous run of a single transaction, as v4 frames.

    ``origin`` overrides the header's origin: a follower is told the
    organization's id, never a machine or persona origin (auto-8cpnm).

    Yields ``(frame, counted)``. Both kinds enter the digest, but only
    OPERATION frames are counted -- the receiver increments its message count
    on operation frames alone, and the delta serve matches that (its header
    gets a digest add and no count). Counting headers too made every summary
    over by one per run, so the receiver rejected the pull, discarded the rows,
    and retried forever without converging.
    """
    # A swept run is outside the cursor: pages arrive in address order
    # across many transactions, the receiver applies them as contiguous
    # address prefixes, and the store seeds every origin's cursor at its
    # newest transaction when the bootstrap completes. The header fields
    # are therefore constant here.
    yield encode_transaction_header(
        origin if origin is not None else run[0].origin_incarnation,
        run[0].transaction_id, len(run), group=0, last=True,
    ), False
    for item in run:
        yield encode_operation_frame(item), True


def encode_done(
    *,
    epoch: str,
    count: int,
    digest: str,
    through_transaction_ref: int = 0,
    through_breadcrumb: tuple[str, str, int] | None = None,
    version: int = FLEET_SYNC_PROTOCOL_VERSION,
) -> bytes:
    if (
        isinstance(through_transaction_ref, bool)
        or not isinstance(through_transaction_ref, int)
        or through_transaction_ref < 0
    ):
        raise FleetSyncProtocolError("through_transaction_ref is malformed")
    return _DONE_MAGIC + canonical_json(
        {
            "v": version,
            "kind": "done",
            "roster_epoch": epoch,
            "message_count": count,
            "digest": digest,
            "through_transaction_ref": through_transaction_ref,
            "through_breadcrumb": (
                None
                if through_breadcrumb is None
                else encode_breadcrumb(through_breadcrumb)
            ),
        }
    )


def decode_done(raw: bytes) -> tuple[str, int, str, int, tuple[str, str, int] | None]:
    if not raw.startswith(_DONE_MAGIC):
        raise FleetSyncProtocolError("fleet sync summary has wrong magic")
    value = _json_object(raw[len(_DONE_MAGIC):], _DONE_FIELDS, "fleet sync summary")
    if value["kind"] != "done":
        raise FleetSyncProtocolError("fleet sync summary has wrong kind")
    epoch = value["roster_epoch"]
    digest = value["digest"]
    count = value["message_count"]
    through = value["through_transaction_ref"]
    for name, candidate in (("roster_epoch", epoch), ("digest", digest)):
        if (
            not isinstance(candidate, str)
            or len(candidate) != 64
            or any(ch not in "0123456789abcdef" for ch in candidate)
        ):
            raise FleetSyncProtocolError(f"fleet sync summary {name} is malformed")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise FleetSyncProtocolError("fleet sync summary message_count is malformed")
    if isinstance(through, bool) or not isinstance(through, int) or through < 0:
        raise FleetSyncProtocolError(
            "fleet sync summary through_transaction_ref is malformed"
        )
    raw_breadcrumb = value["through_breadcrumb"]
    breadcrumb = (
        None
        if raw_breadcrumb is None
        else decode_breadcrumb(
            raw_breadcrumb, "fleet sync summary through breadcrumb"
        )
    )
    return epoch, count, digest, through, breadcrumb


def _digest_add(digest, message: bytes) -> None:
    digest.update(len(message).to_bytes(8, "big"))
    digest.update(message)


class _ServeSession:
    """One store connection, on one thread, for the life of a serve stream.

    Every page of transaction heads and every group of a transaction used
    to open a fresh connection — ``SQLiteFleetSyncStore._open``: a sqlite
    open, the catalog attach with a ``PRAGMA table_info`` per policed table,
    the schema-object check and the trigger refresh — because
    ``asyncio.to_thread`` runs each call on whichever pool thread is free and
    sqlite connections are thread-bound. On Home's 2.8 GB autonomy store
    that open cost ~2 s, once per transaction and once per page, 175 % CPU
    continuously, and the serve ran at ~4 transactions per second while the
    same calls took 0-57 ms on an already-open connection (auto-fkqz6,
    2026-09-29, the "(0.0s waiting for a worker thread, 2.0s running)"
    lines). This session owns a single-thread executor; the connection is
    opened on that thread the first time it is needed and every store read
    of the stream runs there, so the attach happens once per serve.

    The connection stays in autocommit between calls (no open read
    transaction), so each query sees the latest committed state exactly as
    a fresh connection would, and the WAL is not pinned by it.
    """

    def __init__(self, store) -> None:
        import concurrent.futures

        self._store = store
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="fleet-serve",
        )
        self._conn = None
        self._catalog = None
        self.opens = 0

    # -- on the session thread only --

    def _bound(self):
        if self._conn is None:
            self._conn, self._catalog = self._store._open()
            self.opens += 1
        return self._conn, self._catalog

    def origin_list(self):
        _conn, catalog = self._bound()
        return catalog.origin_list()

    def next_transaction_heads_for_origin(self, incarnation, after_timestamp_ns,
                                          after_transaction_id=None, *, limit=200,
                                          through_ns=None, projection=Projection.FULL):
        _conn, catalog = self._bound()
        return catalog.next_transaction_heads_for_origin(
            incarnation, after_timestamp_ns, after_transaction_id, limit=limit,
            through_ns=through_ns, projection=projection,
        )

    def next_follow_transaction_heads(self, after_timestamp_ns, after_transaction_id,
                                      *, through_ns, limit):
        _conn, catalog = self._bound()
        return catalog.next_follow_transaction_heads(
            after_timestamp_ns, after_transaction_id, through_ns=through_ns, limit=limit,
        )

    def transaction_group(self, transaction_ref, incarnation, transaction_id,
                          *, offset: int, limit: int,
                          projection: "Projection" = None):
        _conn, catalog = self._bound()
        kwargs = {} if projection is None else {"projection": projection}
        return catalog.transaction_group(
            transaction_ref, incarnation, transaction_id, offset=offset, limit=limit, **kwargs,
        )

    def sources_to_send_first(self, items, told: set, watermarks: Mapping[str, int]):
        _conn, catalog = self._bound()
        return catalog.sources_to_send_first(items, told, watermarks)

    def sweep_page(self, frontier, start_after, max_records: int, max_bytes: int,
                   *, projection: "Projection" = None):
        from tools.network.fleet_sync.authored_sweep import read_live_authored_page

        conn, _catalog = self._bound()
        kwargs = {} if projection is None else {"projection": projection}
        return read_live_authored_page(
            conn, frontier=frontier, start_after=start_after,
            max_records=max_records, max_bytes=max_bytes, **kwargs,
        )

    def much_to_send(self, watermarks: Mapping[str, int]) -> bool:
        """Whether the total is worth saying to a puller at *watermarks*: it
        has nothing at all of an author this store has transactions of, as a
        new member, who has rows of their own and so asks for no bootstrap; or
        much is still to come, as after a copy that broke off."""
        conn, catalog = self._bound()
        waiting = 0
        for origin in catalog.origin_list():
            known = watermarks.get(origin)
            waiting += int(conn.execute(
                "SELECT COUNT(*) FROM (SELECT 1 FROM fleet_sync_transactions t"
                " JOIN fleet_sync_origins o ON o.id=t.origin_id"
                " WHERE o.incarnation=? AND t.timestamp_ns>? LIMIT ?)",
                (origin, int(known or 0), MUCH_TO_SEND)).fetchone()[0])
            if waiting >= MUCH_TO_SEND or known is None and waiting:
                return True
        return False

    def count_live_rows(self, projection: Projection = Projection.FULL) -> int:
        from tools.network.fleet_sync.authored_sweep import count_live_rows

        conn, _catalog = self._bound()
        return count_live_rows(conn, projection)

    # -- from the event loop --

    async def run(self, fn, *args, **kwargs):
        """Run *fn* on the session thread; ``(result, waited_s, ran_s)``:
        how long the call queued behind the session's previous call, and
        how long it ran."""
        submitted = time.monotonic()

        def work():
            started = time.monotonic()
            result = fn(*args, **kwargs)
            return result, started, time.monotonic()

        loop = asyncio.get_running_loop()
        result, started, ended = await loop.run_in_executor(self._executor, work)
        return result, started - submitted, ended - started

    async def close(self) -> None:
        def _close():
            if self._conn is not None:
                with contextlib.suppress(Exception):
                    self._conn.close()
                self._conn = None
                self._catalog = None

        try:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(self._executor, _close)
        finally:
            self._executor.shutdown(wait=False)


async def bounded_stream_frames(
    channel, *, first_allowance_s: float, silence_limit_s: float
):
    """Yield ``recv_message_stream`` items, bounding each silent wait.

    The timeout measures exactly the await for the peer's next frame —
    the consumer's own work between frames (applying a transaction,
    writing a swept page) never counts against the peer. A first
    silence past the bound raises :class:`FleetSyncFirstFrameSilence`
    (the bootstrap allowance); any later one raises
    :class:`FleetSyncStreamSilence`. On timeout the stream is abandoned,
    never resumed — the caller tears the channel down.

    One transport nuance: the serving channel holds a one-item
    final-boundary lookahead (``_serve_channel_records``), so delivery
    lags production by one frame. A serve wedged after producing exactly
    one frame is therefore observed here as FIRST-frame silence and gets
    the larger allowance — still bounded, just at the other constant.
    """
    from tools.network.fleet_sync_channel import wait_alive, wait_bounded_on_wake

    stream = channel.recv_message_stream().__aiter__()
    # The transport's ping, when the channel has one (a direct channel):
    # each wait for the next frame proves the peer alive under wait_alive —
    # pinging only WHILE waiting, judged on wake — so a dead or frozen peer
    # is caught in 40 s on any wait, and a busy local loop, or this
    # consumer's own apply between frames, can never fail a live peer
    # (auto-fkqz6; the direct channel carries no library keepalive).
    ping = getattr(channel, "ping", None)
    came = lambda: getattr(channel, "records_received", 0)      # noqa: E731
    allowance = first_allowance_s
    first = True
    while True:
        try:
            # The silence bound is a property of the peer's silence: judged
            # on wake, so a stall of this loop during which the frame arrived
            # is not a silent peer (reviewer auto-0925-123637, auto-fkqz6).
            # A message comes in pieces, and each piece is a sign of life: a
            # large one on a slow line may take longer than the bound.
            item = await wait_bounded_on_wake(
                wait_alive(stream.__anext__(), ping=ping, came=came), allowance, came=came)
        except StopAsyncIteration:
            return
        except asyncio.TimeoutError:
            if first:
                raise FleetSyncFirstFrameSilence(
                    "peer served no frame within the "
                    f"{allowance:.0f}s first-frame allowance"
                ) from None
            raise FleetSyncStreamSilence(
                "peer stream went silent past the "
                f"{allowance:.0f}s inter-frame bound"
            ) from None
        first = False
        allowance = silence_limit_s
        yield item


class SQLiteFleetSyncStore:
    """Short-connection access to one fixed activated personal database."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _open(self) -> tuple[FleetSyncConnection, MutationCatalog]:
        import sqlite3
        from tools.network.fleet_sync.streaming import register_streaming_functions

        # 30 s busy wait: several pulls (and the local writer) share one
        # file; the 5 s default surfaced as OperationalError at N=50.
        # mode=rw: opening never creates the file (auto-2rqvu). A store whose
        # file is gone answers OperationalError instead of coming back empty.
        conn = sqlite3.connect(
            _rw_uri(self.path), uri=True, factory=FleetSyncConnection, timeout=30.0,
        )
        sqlite_defaults.apply(conn)
        conn.row_factory = sqlite3.Row
        register_streaming_functions(conn)
        catalog = attach_active_production_catalog(conn)
        if catalog is None:
            conn.close()
            raise WatermarkError(
                f"fleet writers are not active for the store at {self.path}"
            )
        # Remote batches carrying attachment rows realize from bytes this
        # machine already holds; a digest no local file satisfies defers to
        # quarantine instead of failing the batch.
        from tools.network.fleet_sync.materialize import production_blob_store

        catalog.blob_store = production_blob_store(self.path)
        return conn, catalog

    def next_transaction(
        self, after_transaction_ref: int = 0,
    ) -> tuple[int, list[AuthoredMutation]] | None:
        """Drain helper: the next learned transaction after a local row id."""
        conn, catalog = self._open()
        try:
            return catalog.next_transaction_after_ref(after_transaction_ref)
        finally:
            conn.close()

    def resume_ref(self, breadcrumbs: Sequence[tuple[str, str, int]]) -> int:
        conn, catalog = self._open()
        try:
            return catalog.journal_resume_ref(breadcrumbs)
        finally:
            conn.close()

    def breadcrumb(
        self, transaction_ref: int
    ) -> tuple[str, str, int] | None:
        conn, catalog = self._open()
        try:
            return catalog.journal_breadcrumb(transaction_ref)
        finally:
            conn.close()

    def origin_watermarks(self) -> dict[str, int]:
        conn, catalog = self._open()
        try:
            return catalog.origin_watermarks()
        finally:
            conn.close()

    def record_first_copy_total(self, total: object) -> None:
        """Keep it unless a pull has ever come to its end here: then this is
        no first copy."""
        from tools.network.fleet_sync.sweep_receive import record_total

        if any(self.peer_last_success().values()):
            return
        conn, _ = self._open()
        try:
            record_total(conn, total)
        finally:
            conn.close()

    def record_sweep_delivered(self) -> None:
        """The keyspace half arrived. Advances SWEEPING -> PULLING.

        Idempotent and phase-guarded: a store already past this stays where it
        is rather than moving backwards, and a store that never began a
        bootstrap is untouched.
        """
        from tools.network.fleet_sync.sweep_receive import (
            BootstrapError, Phase, read_bootstrap, record_sweep_complete,
        )

        conn, _ = self._open()
        try:
            state = read_bootstrap(conn)
            if state is None or state.phase is not Phase.SWEEPING:
                return
            try:
                record_sweep_complete(conn)
            except BootstrapError:
                return
        finally:
            conn.close()

    def from_member(self, member: str) -> dict[str, int]:
        conn, catalog = self._open()
        try:
            return catalog.from_member(member)
        finally:
            conn.close()

    def record_from_members(self, member: str, reached: Mapping[str, int]) -> None:
        conn, catalog = self._open()
        try:
            catalog.record_from_members(member, reached)
        finally:
            conn.close()

    def seed_cursors_from_newest(self, *, but: Sequence[str] = ()) -> int:
        """Bootstrap completion: seed every origin's cursor at its newest
        recorded transaction (graph://d9153c5a-76e O-G migration rule for
        sweep-built stores)."""
        conn, catalog = self._open()
        try:
            return catalog.seed_cursors_from_newest(but=but)
        finally:
            conn.close()

    def record_bootstrap_complete(self) -> bool:
        """The > F half is durably applied. Releases the frontier gate.

        Only reached after a stream whose count and digest the receiver
        verified itself, so this records a proven outcome rather than a claim.
        A store that never bootstrapped, or that has not yet delivered its
        keyspace half, is left alone. Returns True only when this call
        completed a bootstrap: the one moment the cursors are seeded from
        the newest recorded transaction (O-G migration rule).
        """
        from tools.network.fleet_sync.sweep_receive import (
            BootstrapError, Phase, read_bootstrap, record_pull_complete,
        )

        conn, _ = self._open()
        try:
            state = read_bootstrap(conn)
            if state is None or state.phase is not Phase.PULLING:
                return False
            try:
                record_pull_complete(conn)
            except BootstrapError:
                return False
            return True
        finally:
            conn.close()

    def host_resweep_pending(self) -> bool:
        """A host's store asked for a sweep (host_coverage)."""
        from tools.network.fleet_sync import host_coverage

        conn, _ = self._open()
        try:
            return host_coverage.resweep_pending(conn)
        finally:
            conn.close()

    def clear_host_resweep(self) -> None:
        from tools.network.fleet_sync import host_coverage

        conn, _ = self._open()
        try:
            host_coverage.clear_resweep(conn)
        finally:
            conn.close()

    def settle_host_coverage(self, served: frozenset, *, swept: bool) -> frozenset:
        """After a pull a server answered under Projection.HOST, naming the
        sets it serves (*served*): a completed sweep (*swept*) covered them;
        otherwise a set no sweep covered asks for one on the next pull. The
        sets that asked (empty when none did)."""
        from tools.network.fleet_sync import host_coverage
        from tools.network.fleet_sync.sweep_receive import Phase, read_bootstrap

        conn, _ = self._open()
        try:
            if swept:
                host_coverage.record_covered(conn, served)
                return frozenset()
            state = read_bootstrap(conn)
            if state is not None and state.phase is not Phase.COMPLETE:
                return frozenset()               # a sweep is already under way
            missing = frozenset(served) - host_coverage.covered(conn)
            if missing:
                host_coverage.request_resweep(conn)
            return missing
        finally:
            conn.close()

    def apply_swept_page(self, items, *, complete: bool = True, from_member: bool = False,
                         own: frozenset[str] | None = None) -> None:
        """Apply one swept run through the sweep's own apply path."""
        from tools.network.fleet_sync.sweep_receive import apply_live_page

        conn, catalog = self._open()
        try:
            apply_live_page(catalog, items, complete=complete, from_member=from_member, own=own)
        finally:
            conn.close()

    # -- follower mirror state (design of record graph://5f2f5a49-00d §10.4) --

    def follow_cursor(self) -> tuple[str, int] | None:
        """The mirror's ``(genesis, cursor)`` for its followed org, or None."""
        from tools.network.fleet_sync import follow_mirror

        conn, _ = self._open()
        try:
            return follow_mirror.read_follow_cursor(conn)
        finally:
            conn.close()

    def set_follow_cursor(self, genesis: str, cursor: int) -> None:
        """Record the follower's cursor after a completed reply (it is F)."""
        from tools.network.fleet_sync import follow_mirror

        conn, _ = self._open()
        try:
            follow_mirror.write_follow_cursor(conn, genesis, cursor)
        finally:
            conn.close()

    def reset_follow_bootstrap(self) -> None:
        """Clear the bootstrap row so a too-old refusal can force a fresh
        sweep that anchors cleanly instead of colliding with a COMPLETE row."""
        from tools.network.fleet_sync import follow_mirror

        conn, _ = self._open()
        try:
            follow_mirror.reset_bootstrap(conn)
        finally:
            conn.close()

    def prune_follow_generation(self, carried_source_ids) -> int:
        """After a completed sweep, delete every public row the sweep did not
        carry (mark-and-sweep by generation) and the satellites it orphaned."""
        from tools.network.fleet_sync import follow_mirror

        conn, _ = self._open()
        try:
            return follow_mirror.prune_to_generation(
                conn, set(carried_source_ids)
            )
        finally:
            conn.close()

    def follow_status(self) -> dict | None:
        """The last follow attempt's outcome, as the mirror keeps it."""
        from tools.network.fleet_sync import follow_mirror

        conn, _ = self._open()
        try:
            return follow_mirror.read_follow_status(conn)
        finally:
            conn.close()

    def set_follow_status(self, fields: dict) -> None:
        """Record the last follow attempt's outcome for ``graph follow status``."""
        from tools.network.fleet_sync import follow_mirror

        conn, _ = self._open()
        try:
            follow_mirror.write_follow_status(conn, dict(fields))
        finally:
            conn.close()

    def sweep_page(
        self, frontier: dict, start_after, max_records: int, max_bytes: int,
        *, projection: Projection = Projection.FULL,
    ):
        """One bounded page of live rows at or below ``frontier``.

        Opens and closes its own connection so the caller hands the whole
        read to a worker thread, matching the other store methods here.
        ``projection`` selects the served surface (FULL for a fleet/org peer,
        PUBLIC for an org:follow admission).
        """
        from tools.network.fleet_sync.authored_sweep import (
            read_live_authored_page,
        )

        conn, _ = self._open()
        try:
            return read_live_authored_page(
                conn, frontier=frontier, start_after=start_after,
                max_records=max_records, max_bytes=max_bytes,
                projection=projection,
            )
        finally:
            conn.close()

    def bootstrap_in_progress(self) -> bool:
        """Whether a sweep is anchored here and not yet finished.

        True from the moment a frontier is recorded until the PULL half is
        durably applied. While true this store must not downgrade its
        negotiation: doing so would discard ``F`` while keeping the rows
        that were anchored to it.
        """
        from tools.network.fleet_sync.sweep_receive import Phase, read_bootstrap

        conn, _ = self._open()
        try:
            state = read_bootstrap(conn)
            return state is not None and state.phase is not Phase.COMPLETE
        finally:
            conn.close()

    def record_sweep_begin(
        self, control: dict, scope: str, peer_pub: str
    ) -> None:
        """Persist a sweep.begin frontier. Both transports route through here.

        Opens and closes its own connection so the caller hands the whole
        operation to a worker thread rather than passing a live connection
        across threads, matching advertisable_origin_watermarks.
        """
        from tools.network.fleet_sync.sweep_receive import handle_sweep_begin

        conn, _ = self._open()
        try:
            handle_sweep_begin(
                conn, control,
                expected_scope=scope, expected_source_pub=peer_pub,
            )
        finally:
            conn.close()

    def advertisable_origin_watermarks(self) -> dict[str, int]:
        """This store's frontier as it may be published to a peer.

        A store part-way through a bootstrap sweep holds partially applied
        transactions: applying one record creates its origin/frontier entry
        before its siblings arrive, so the computed map does NOT satisfy the
        per-origin write-floor promise. Publishing it would make a peer serve
        only what is newer -- permanently withholding rows below the claim --
        and would feed that peer's served-ack prune floor, so the rows could be
        retired while still missing here.

        Until bootstrap completes this therefore claims nothing. An empty map
        is inert: the server serves from 0 per origin, which over-covers and
        merges last-writer-wins.

        This suppresses an unearned *complete-progress claim*. It does not
        change how a bootstrap repairs itself -- the bootstrap PULL half is
        still bounded by the fixed frontier F recorded at sweep start, which is
        receive integration and is deliberately not this function's business.

        A store that never bootstrapped this way is unaffected.

        The phase check and the catalog read share one owned READ
        TRANSACTION, not merely one connection. Separate autocommit reads
        would let a bootstrap begin between them, so a phase check taken
        while the store was healthy could escort a map that is no longer
        earned. One snapshot closes that window.

        The whole operation is opened and closed here, so callers hand it to
        a worker thread rather than passing a live connection across threads.
        Both transports call this; the gate is not reimplemented per transport.
        """
        from tools.network.fleet_sync.sweep_receive import may_advertise_frontier

        conn, catalog = self._open()
        try:
            conn.execute("BEGIN")
            try:
                if not may_advertise_frontier(conn):
                    return {}
                return catalog.origin_watermarks()
            finally:
                conn.rollback()
        finally:
            conn.close()

    def origin_list(self) -> list[str]:
        conn, catalog = self._open()
        try:
            return catalog.origin_list()
        finally:
            conn.close()

    def next_transaction_for_origin(self, incarnation, after_timestamp_ns, after_transaction_id=None):
        conn, catalog = self._open()
        try:
            return catalog.next_transaction_for_origin(
                incarnation, after_timestamp_ns, after_transaction_id
            )
        finally:
            conn.close()

    def next_transaction_heads_for_origin(self, incarnation, after_timestamp_ns,
                                          after_transaction_id=None, *, limit=200,
                                          through_ns=None, projection=Projection.FULL):
        conn, catalog = self._open()
        try:
            return catalog.next_transaction_heads_for_origin(
                incarnation, after_timestamp_ns, after_transaction_id, limit=limit,
                through_ns=through_ns, projection=projection,
            )
        finally:
            conn.close()

    def transaction_group(self, transaction_ref, incarnation, transaction_id,
                          *, offset: int, limit: int,
                          projection: Projection = Projection.FULL):
        """One bounded slice of a transaction's items on a fresh connection;
        returns ``(items, more)``. ``projection`` selects the served surface
        (FULL for a fleet/org peer, PUBLIC for an org:follow admission)."""
        conn, catalog = self._open()
        try:
            return catalog.transaction_group(
                transaction_ref, incarnation, transaction_id,
                offset=offset, limit=limit, projection=projection,
            )
        finally:
            conn.close()

    def follow_delta_too_old(self, cursor: int) -> bool:
        """Whether a follow delta from the follower's single cursor predates
        retention and must be refused so the follower full-sweeps (§10.2)."""
        conn, catalog = self._open()
        try:
            return catalog.follow_delta_too_old(cursor)
        finally:
            conn.close()

    def next_follow_transaction_heads(
        self, after_timestamp_ns: int, after_transaction_id: str | None,
        *, through_ns: int, limit: int,
    ) -> list[tuple[int, int, str, str]]:
        """Retained transactions of EVERY origin after the position and at or
        below ``through_ns``, in (timestamp_ns, transaction_id) order: the one
        stream a follower sees (bead auto-8cpnm)."""
        conn, catalog = self._open()
        try:
            return catalog.next_follow_transaction_heads(
                after_timestamp_ns, after_transaction_id,
                through_ns=through_ns, limit=limit,
            )
        finally:
            conn.close()

    def next_transactions_for_origin(self, incarnation, after_timestamp_ns,
                                     after_transaction_id=None, *, limit=200):
        conn, catalog = self._open()
        try:
            return catalog.next_transactions_for_origin(
                incarnation, after_timestamp_ns, after_transaction_id, limit=limit
            )
        finally:
            conn.close()

    def implied_ack_ref(self, watermarks) -> int:
        conn, catalog = self._open()
        try:
            return catalog.implied_ack_ref(watermarks)
        finally:
            conn.close()

    def newest_transaction_ref(self) -> int:
        conn, catalog = self._open()
        try:
            return catalog.newest_transaction_ref()
        finally:
            conn.close()

    def compatibility_digest(self) -> str:
        """The replicated-surface digest for this database.

        Uses a plain connection: the digest is meaningful (and needed, for
        the first bootstrap pull) before fleet writers are activated.
        """
        import sqlite3
        from tools.network.fleet_sync.policies import compatibility_digest

        conn = sqlite3.connect(_rw_uri(self.path), uri=True)
        try:
            return compatibility_digest(conn)
        finally:
            conn.close()

    def apply(self, items: list[AuthoredMutation]) -> tuple[int, int]:
        conn, catalog = self._open()
        try:
            return catalog.apply_remote_batch(items)
        finally:
            conn.close()

    def apply_many(
        self, groups: "list[tuple[list[AuthoredMutation], bool]]", *, from_member: bool = False,
        own: frozenset[str] | None = None,
    ) -> list[tuple[int, int]]:
        """Apply several complete transactions on ONE connection.

        Opening a connection (schema audit, streaming functions, blob store)
        per transaction was the pull's dominant cost: ~4 transactions per
        second per machine under load (auto-89b7q), so pulls ran 10-60 s and
        overlapped, and every overlapping pull carried the same new writes.
        Each group still commits on its own (apply_remote_batch's
        BEGIN IMMEDIATE), so a failure mid-batch leaves earlier groups
        applied and the later ones unapplied, exactly as before.
        """
        conn, catalog = self._open()
        try:
            results = [
                catalog.apply_remote_batch(items, complete=complete, from_member=from_member, own=own)
                for items, complete in groups
            ]
            # Fold what was just applied from the WAL into the main file
            # while this connection is still open. PASSIVE never blocks a
            # reader or writer; it does as much as it can. Without it the
            # WAL grows until the last connection closes (a busy server
            # rarely has none open: personal.db-wal pinned at 102 MB, live
            # 2026-09-06), and anything reading the main file alone sees
            # the applied rows only then.
            with contextlib.suppress(Exception):
                conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            return results
        finally:
            conn.close()

    # ── write floors (auto-mmwgu): thin wrappers over fleet_sync.write_floors ──────

    def seal_machine_write_floor(self, signer, now_ns: int, *, cert=None) -> int | None:
        """Seal this store's own machine write floor at max(last write, now). *cert*
        is the machine key's delegation to *signer* when the two differ
        (production: the process key), and travels with the write floor."""
        from tools.network.fleet_sync import write_floors

        conn, catalog = self._open()
        try:
            sealed = write_floors.seal_machine_write_floor(
                conn, signer, catalog.origin_incarnation, now_ns, cert=cert,
            )
            # Fold the WAL once per round, here because this runs every
            # round for every scope store. The fold after apply_many is
            # PASSIVE and stops at any reader open at that instant; frames
            # it left behind used to wait for the NEXT apply, which in a
            # quiet phase was the next arrival, 36 s later on the org
            # acceptance harness (2026-09-20: a batch folded 28 of 46
            # frames, the remaining 18 held the row the test waited on).
            # Anything reading the main file alone, a backup or the harness
            # observer, now lags applied rows by at most one round.
            with contextlib.suppress(Exception):
                conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            return sealed
        finally:
            conn.close()

    def adopt_machine_write_floor(self, record, left_open=()) -> bool:
        """*left_open*: transaction ids of the floor's origin that the reply
        carrying it sent in part and did not finish."""
        from tools.network.fleet_sync import write_floors

        conn, catalog = self._open()
        try:
            return write_floors.adopt_machine_write_floor(
                conn, record, catalog=catalog, left_open=left_open)
        finally:
            conn.close()

    def organization_genesis(self) -> tuple[str | None, str | None]:
        """``(genesis id, its org label)`` of the organization ledger this
        store holds, ``(None, None)`` before any genesis has landed."""
        from tools.network.fleet_sync.materialize import store_genesis_id
        from tools.network.ledger.settings_bridge import read_event_wires

        conn, _catalog = self._open()
        try:
            genesis = store_genesis_id(conn)
            if genesis is None:
                return None, None
            wire = read_event_wires(conn).get(genesis)
        finally:
            conn.close()
        label = None
        if wire:
            try:
                label = json.loads(wire).get("payload", {}).get("org")
            except (ValueError, AttributeError):
                label = None
        return genesis, label

    def serve_snapshot(self) -> tuple[dict[str, int], dict[str, dict]]:
        """One snapshot for one serve, read before the first page: this
        store's cursor per origin, the bound on everything the serve says
        about each origin (this machine's own origin unbounded, it holds
        every row it wrote), and the write floors it holds, sent after the
        pages only where the bound reaches them."""
        from tools.network.fleet_sync import write_floors
        conn, catalog = self._open()
        try:
            conn.execute("BEGIN")
            try:
                bounds = catalog.origin_watermarks()
                bounds[catalog.origin_incarnation] = (1 << 63) - 1
                return bounds, write_floors.machine_write_floor_records(conn)
            finally:
                conn.rollback()
        finally:
            conn.close()

    def claim_write_floor(self, origin: str, write_floor_ns: int) -> bool:
        conn, catalog = self._open()
        try:
            return catalog.claim_write_floor(origin, write_floor_ns)
        finally:
            conn.close()

    def machine_write_floor_frames(self, version: int, watermarks, snapshot,
                                   member_org: str | None = None) -> list[bytes]:
        bounds, records = snapshot
        from tools.network.fleet_sync import write_floors
        return write_floors.machine_write_floor_frames(
            records, version, watermarks, bounds, member_org=member_org)

    def machine_write_floors(self) -> dict[str, tuple[int, str]]:
        from tools.network.fleet_sync import write_floors

        conn, _catalog = self._open()
        try:
            return write_floors.machine_write_floors(conn)
        finally:
            conn.close()

    def seal_persona_write_floor(self, *, signer, persona_cert, org: str, roster_machines) -> dict | None:
        """Seal the persona write floor from this store's positions for every
        machine of the persona's roster; None while any is unknown."""
        from tools.network.fleet_sync import write_floors

        conn, catalog = self._open()
        try:
            positions = catalog.origin_watermarks()
            return write_floors.seal_persona_write_floor(
                conn, signer=signer, persona_cert=persona_cert, org=org,
                roster_machines=set(roster_machines), positions=positions,
            )
        finally:
            conn.close()

    def persona_seal_blocker(self, *, persona: str, roster_machines) -> str | None:
        from tools.network.fleet_sync import write_floors

        conn, catalog = self._open()
        try:
            return write_floors.persona_seal_blocker(
                conn, persona=persona, roster_machines=set(roster_machines),
                positions=catalog.origin_watermarks(),
            )
        finally:
            conn.close()

    def persona_seal_gap_ns(self, roster_machines) -> int | None:
        """How far the persona floor's minimum is behind the newest position
        this store holds (write_floors.persona_seal_gap_ns)."""
        from tools.network.fleet_sync import write_floors

        conn, catalog = self._open()
        try:
            return write_floors.persona_seal_gap_ns(set(roster_machines), catalog.origin_watermarks())
        finally:
            conn.close()

    def adopt_persona_write_floor(self, record, org: str, now: int) -> bool:
        from tools.network.fleet_sync import write_floors

        conn, _catalog = self._open()
        try:
            return write_floors.adopt_persona_write_floor(conn, record, org=org, now=now)
        finally:
            conn.close()

    def persona_frontiers(self) -> dict[str, int]:
        from tools.network.fleet_sync import write_floors

        conn, _catalog = self._open()
        try:
            return write_floors.persona_frontiers(conn)
        finally:
            conn.close()

    def covered_persona_frontiers(self) -> dict[str, int]:
        """``{persona: F}`` this member may ADVERTISE (auto-xs9hz): the write floor
        of each persona whose listed machine positions this store's
        watermarks all dominate, so everything of that persona at or below
        F is held here. A persona whose newest write floor is not yet covered is
        omitted; the connector keeps the last value it advertised."""
        from tools.network.fleet_sync import write_floors

        conn, catalog = self._open()
        try:
            held = catalog.origin_watermarks()
            out: dict[str, int] = {}
            for persona, record in write_floors.persona_write_floors(conn).items():
                machines = record.get("machines") or {}
                if machines and all(
                    int(held.get(machine, -1)) >= int(position)
                    for machine, position in machines.items()
                ):
                    out[persona] = int(record["write_floor_ns"])
            return out
        finally:
            conn.close()

    def persona_write_floor_frames(self, version: int, known) -> list[bytes]:
        from tools.network.fleet_sync import write_floors

        conn, _catalog = self._open()
        try:
            return write_floors.persona_write_floor_frames(conn, version, known)
        finally:
            conn.close()

    def peer_ack_rows(self, epoch: str) -> list[tuple[str, int | None, int]]:
        """``(machine, local_watermark, updated_at_ns)`` for every peer-state
        row under *epoch*: which machines have acknowledged this store's
        prefix (a completed pull) and when each was last seen."""
        import sqlite3 as _sqlite3

        if not Path(self.path).exists():
            return []
        conn = _sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            return [
                (str(row[0]), None if row[1] is None else int(row[1]), int(row[2] or 0))
                for row in conn.execute(
                    "SELECT machine_public_key,local_watermark,updated_at_ns "
                    "FROM fleet_sync_peer_state WHERE roster_epoch=?", (epoch,),
                )
            ]
        except _sqlite3.Error:
            return []
        finally:
            conn.close()

    def peer_machines(self, epoch: str) -> list[str]:
        """Machines with a peer-state row under *epoch* (the org scope's
        state key: every co-member machine that has pulled or been served
        here), for the served-ack prune's acknowledgement set."""
        import sqlite3 as _sqlite3

        if not Path(self.path).exists():
            return []
        conn = _sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            return sorted(
                str(row[0]) for row in conn.execute(
                    "SELECT DISTINCT machine_public_key FROM fleet_sync_peer_state "
                    "WHERE roster_epoch=?", (epoch,),
                )
            )
        except _sqlite3.Error:
            return []
        finally:
            conn.close()

    def peer_last_success(self) -> dict[str, int]:
        """Newest recorded pull success per peer, across epochs, for
        stalest-first ranking. Absent machines simply have no entry."""
        import sqlite3 as _sqlite3

        if not Path(self.path).exists():
            return {}
        conn = _sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            return {
                str(row[0]): int(row[1] or 0)
                for row in conn.execute(
                    "SELECT machine_public_key,MAX(last_success_ns) "
                    "FROM fleet_sync_peer_state GROUP BY machine_public_key"
                )
            }
        except _sqlite3.Error:
            return {}
        finally:
            conn.close()

    def has_state(self) -> bool:
        """Any applied or originated sync state at all, receipts included.

        Read with a plain connection: the answer is needed before fleet
        writers are activated on a brand-new database, where absent tables
        simply mean no state.
        """
        import sqlite3 as _sqlite3

        if not Path(self.path).exists():
            return False
        conn = _sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            return conn.execute(
                "SELECT 1 FROM fleet_sync_transactions LIMIT 1"
            ).fetchone() is not None
        except _sqlite3.Error:
            return False
        finally:
            conn.close()

    def attachment_backlog(self):
        from tools.network.fleet_sync.blob_transport import (
            pending_attachment_backlog,
        )

        conn, _catalog = self._open()
        try:
            return pending_attachment_backlog(conn)
        finally:
            conn.close()

    def drain_pending_signatures(self) -> int:
        conn, catalog = self._open()
        try:
            return catalog.drain_pending_signatures()
        finally:
            conn.close()

    def drain_unrealized_rows(self) -> tuple[int, int]:
        conn, catalog = self._open()
        try:
            return catalog.drain_unrealized_rows()
        finally:
            conn.close()

    def drain_attachments(self, entries) -> int:
        from tools.network.fleet_sync.blob_transport import drain_backlog

        conn, catalog = self._open()
        try:
            return drain_backlog(catalog, entries)
        finally:
            conn.close()

    def blob_store_root(self):
        from tools.network.fleet_sync.materialize import production_blob_store

        return production_blob_store(self.path)

    def record_served_ack(
        self, machine_pub: str, epoch: str, acked_transaction_ref: int
    ) -> None:
        conn, catalog = self._open()
        try:
            catalog.record_served_ack(
                machine_pub, epoch, acked_transaction_ref
            )
        finally:
            conn.close()

    def prune_acknowledged(
        self, machine_pubs: Sequence[str], epoch: str
    ) -> tuple[int, int]:
        """Retention maintenance that yields to contention: the prune is
        ~30 ms of query work on a quiescent copy of a 73k-transaction store
        (measured 2026-09-07), and 150-170 s on the live file when
        another writer holds the store's write lock. Waiting the store's
        30 s busy timeout per statement is wrong for a background sweep;
        it waits at most PRUNE_BUSY_TIMEOUT_MS and otherwise skips this
        pass, naming the store so the long writer can be found."""
        import sqlite3 as _sqlite3

        conn, catalog = self._open()
        try:
            conn.execute(f"PRAGMA busy_timeout={int(PRUNE_BUSY_TIMEOUT_MS)}")
            return catalog.prune_acknowledged(machine_pubs, epoch)
        except _sqlite3.OperationalError as exc:
            if "locked" not in str(exc) and "busy" not in str(exc):
                raise
            logger.warning(
                "fleet sync: served-ack prune skipped, %s is write-locked by "
                "another writer for more than %.1fs (%s)",
                Path(self.path).name, PRUNE_BUSY_TIMEOUT_MS / 1000.0, exc,
            )
            return (0, 0)
        finally:
            conn.close()

    def record_peer(
        self,
        machine_pub: str,
        epoch: str,
        *,
        online: bool,
        bytes_sent: int = 0,
        bytes_received: int = 0,
        deltas_received: int = 0,
        transactions_applied: int = 0,
        acknowledgements: int = 0,
        retries: int = 0,
        peer_watermark: int | None = None,
        error: str | None = None,
        success: bool = False,
        peer_built_at: str | None = None,
    ) -> None:
        conn, _catalog = self._open()
        now = time.time_ns()
        try:
            conn.execute(
                "INSERT INTO fleet_sync_peer_state("
                "machine_public_key,roster_epoch,online,last_success_ns,"
                "peer_watermark,bytes_sent,bytes_received,"
                "deltas_received,transactions_applied,acknowledgements,retries,"
                "last_error_code,peer_built_at,updated_at_ns) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(machine_public_key,roster_epoch) DO UPDATE SET "
                "online=excluded.online,"
                # A pull that isn't a schema refusal carries no peer build, so
                # keep the last one we learned rather than nulling it.
                "peer_built_at=CASE WHEN excluded.peer_built_at IS NULL THEN "
                "fleet_sync_peer_state.peer_built_at "
                "ELSE excluded.peer_built_at END,"
                "last_success_ns=CASE WHEN ? THEN excluded.updated_at_ns "
                "ELSE fleet_sync_peer_state.last_success_ns END,"
                "peer_watermark=CASE "
                "WHEN excluded.peer_watermark IS NULL THEN "
                "fleet_sync_peer_state.peer_watermark "
                "WHEN fleet_sync_peer_state.peer_watermark IS NULL OR "
                "excluded.peer_watermark>fleet_sync_peer_state.peer_watermark "
                "THEN excluded.peer_watermark "
                "ELSE fleet_sync_peer_state.peer_watermark END,"
                "bytes_sent=fleet_sync_peer_state.bytes_sent+excluded.bytes_sent,"
                "bytes_received=fleet_sync_peer_state.bytes_received+excluded.bytes_received,"
                "deltas_received=fleet_sync_peer_state.deltas_received+"
                "excluded.deltas_received,"
                "transactions_applied=fleet_sync_peer_state.transactions_applied+"
                "excluded.transactions_applied,"
                "acknowledgements=fleet_sync_peer_state.acknowledgements+"
                "excluded.acknowledgements,"
                "retries=fleet_sync_peer_state.retries+excluded.retries,"
                "last_error_code=excluded.last_error_code,"
                "updated_at_ns=excluded.updated_at_ns",
                (
                    machine_pub, epoch, int(online), now if success else None,
                    peer_watermark, bytes_sent, bytes_received,
                    deltas_received, transactions_applied,
                    acknowledgements, retries, error, peer_built_at, now,
                    int(success),
                ),
            )
            conn.commit()
        finally:
            conn.close()


#: Harness forensics: when the per-pull ledger is on, each pull's record
#: lists the transactions it received.
_PULL_TRACE = bool(os.environ.get("AUTONOMY_HARNESS_PULL_LOG"))

#: Batched apply bounds (auto-t43kz): complete transactions queue until one
#: of these trips, then apply on a single store connection.
#: Most operations in one wire transaction group. A transaction with more
#: surviving rows is served as several groups under the same (origin,
#: transaction id): the puller applies each group as it arrives, so a large
#: transaction never needs to be built in full before its first frame (the
#: 60 s stream-silence bound) and never exceeds the receiver's per-group
#: operation bound (MAX_TRANSACTION_OPERATIONS).
SERVE_GROUP_OPERATIONS = 2_000

#: A serve phase (heads page, transaction slice) slower than this is logged
#: with what it was doing: the evidence a stalled stream needs.
SLOW_SERVE_PHASE_S = 2.0

#: Longest a pull holds received, unapplied transactions before committing
#: them: progress survives a round that is write floor after this many seconds.
APPLY_FLUSH_INTERVAL_S = 5.0
APPLY_BATCH_TRANSACTIONS = 200
APPLY_BATCH_OPERATIONS = 5_000

#: While a direct serve is silent (a bootstrap sweep can send nothing for
#: a while), the observer is touched this often so the supervisor's
#: activity window sees a LIVE stream, not a stuck counter.
DIRECT_STREAM_HEARTBEAT_S = 10.0


async def _observe_stream(stream, observer):
    """Yield *stream*'s frames while reporting begin/touch/end to *observer*.

    ``touch`` fires on every frame AND every DIRECT_STREAM_HEARTBEAT_S of
    silence while the inner stream is still working (the build phase), so
    activity age stays fresh for as long as the serve is genuinely alive.
    Consumer cancellation (the peer disconnected) cancels the pending inner
    step and closes the inner generator; ``end`` always fires exactly once.
    """
    observer.begin()
    iterator = stream.__aiter__()
    pending = None
    try:
        while True:
            pending = asyncio.ensure_future(iterator.__anext__())
            while True:
                try:
                    frame = await asyncio.wait_for(
                        asyncio.shield(pending), DIRECT_STREAM_HEARTBEAT_S
                    )
                    break
                except asyncio.TimeoutError:
                    observer.touch()
                except StopAsyncIteration:
                    pending = None
                    return
            pending = None
            observer.touch()
            yield frame
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            with contextlib.suppress(BaseException):
                await pending
        with contextlib.suppress(BaseException):
            await stream.aclose()
        observer.end()


#: Transactions fetched per store connection while serving a pull.
SERVE_PAGE_TRANSACTIONS = 200

#: Least time between two served-ack prunes of one scope on this machine.
#: The prune holds the store's write lock for up to its budget; once a
#: minute is plenty for retention and invisible to the dashboard's writers.
PRUNE_MIN_INTERVAL_S = 60.0
#: Ruling on auto-coea3 (membership half, 2026-09-07): membership grants the
#: right to pull, not the power to freeze another member's compaction. A
#: still-member machine that has not completed a pull of an org scope for
#: this long stops holding that store's served-ack retirement; its row is
#: kept, so its own next pull resumes from its watermark (a bootstrap
#: sweep if the rows are gone).
ORG_PRUNE_ABSENCE_S = 7 * 24 * 3600.0

#: How long the served-ack prune waits for a store's write lock before it
#: skips the pass (a background sweep must never queue behind a long writer).
PRUNE_BUSY_TIMEOUT_MS = 2_000


class _OriginPager:
    """Per-origin paging: for each origin other than the puller, every
    retained transaction with timestamp_ns above the puller's watermark for
    that origin, in (timestamp_ns, transaction_id) order. Each call opens a
    short-lived store connection, as the legacy pager does."""

    def __init__(self, store, watermarks, exclude_origin: str | None,
                 skip_origins: Sequence[str] = (), bounds: Mapping[str, int] | None = None,
                 projection: "Projection" = None):
        self.store = store
        # Only transactions with something to send under the reader's
        # projection are walked (catalog._sendable_sql).
        self.projection = Projection.FULL if projection is None else projection
        self.watermarks = dict(watermarks)
        # The server's own cursor per origin, read once before the first
        # page: nothing about an origin is served past it (auto-mmwgu,
        # corrected 2026-09-20). None serves unbounded (bootstrap sweeps).
        self.bounds = None if bounds is None else dict(bounds)
        self.exclude = exclude_origin
        self.skip = set(skip_origins)
        self._authors: list[str] | None = None
        self._index = 0
        self._position: tuple[int, str | None] | None = None
        self.newest_ref = 0
        self._buffer: list = []

    def next(self):
        if self._authors is None:
            # The puller's own origin is served like any other: normally
            # the server holds nothing above the puller's own watermark
            # (zero rows, zero cost), but a machine restored from a backup
            # has lost its own newest writes and its own-origin watermark
            # says so. Excluding it left scenario (e) unrecoverable
            # (test_restored_backup_server_reconverges, 2026-09-07).
            self._authors = [
                origin for origin in self.store.origin_list()
                if origin not in self.skip
            ]
        while self._index < len(self._authors):
            origin = self._authors[self._index]
            if self._buffer:
                ref, timestamp, transaction_id = self._buffer.pop(0)
                self._position = (timestamp, transaction_id)
                self.newest_ref = max(self.newest_ref, ref)
                return ref, (origin, transaction_id, timestamp)
            if self._position is None:
                self._position = (int(self.watermarks.get(origin, 0)), None)
            timestamp, transaction_id = self._position
            through_ns = None if self.bounds is None else int(self.bounds.get(origin, -1))
            self._buffer = self.store.next_transaction_heads_for_origin(
                origin, timestamp, transaction_id, limit=SERVE_PAGE_TRANSACTIONS,
                through_ns=through_ns, projection=self.projection,
            )
            if not self._buffer:
                self._index += 1
                self._position = None
        return None


class _FollowPager:
    """One-origin paging for a follower (bead auto-8cpnm, graph://6ad52a52-f75
    piece 6): every retained transaction of every origin with timestamp in
    ``(cursor, frontier]``, in (timestamp_ns, transaction_id) order across
    origins, so the follower sees the organization as one author with one
    position. Per-origin ``bounds`` (the server's own cursor per origin) still
    hold: a transaction beyond this server's cursor for its origin is never
    served, whatever the frontier says."""

    def __init__(self, store, cursor: int, frontier: int,
                 bounds: Mapping[str, int] | None = None):
        self.store = store
        self.frontier = int(frontier)
        self.bounds = None if bounds is None else dict(bounds)
        self._position: tuple[int, str | None] = (int(cursor), None)
        self._buffer: list = []
        self._exhausted = False
        self.newest_ref = 0

    def next(self):
        while True:
            if self._buffer:
                ref, timestamp, transaction_id, origin = self._buffer.pop(0)
                self._position = (timestamp, transaction_id)
                if (
                    self.bounds is not None
                    and timestamp > int(self.bounds.get(origin, -1))
                ):
                    continue
                self.newest_ref = max(self.newest_ref, ref)
                return ref, (origin, transaction_id, timestamp)
            if self._exhausted:
                return None
            timestamp, transaction_id = self._position
            self._buffer = self.store.next_follow_transaction_heads(
                timestamp, transaction_id,
                through_ns=self.frontier, limit=SERVE_PAGE_TRANSACTIONS,
            )
            if not self._buffer:
                self._exhausted = True


#: Over the relay: the largest file fetched, and how much of files one round
#: brings. A new organization shares 8 MiB a second there with all its
#: computers' texts, so a round of files takes a few seconds of it.
RELAY_FILE_MAX_BYTES = 8 * 1024 * 1024
RELAY_FILES_ROUND_BYTES = 16 * 1024 * 1024
#: A file that failed is asked for again after this long, twice as long each
#: time up to the second, with up to half as much again at random, so that many
#: computers that failed together don't come back together.
FILE_RETRY_S = 60.0
FILE_RETRY_MAX_S = 6 * 3600.0


class _AttachmentWaits:
    """Which files of one scope to ask one peer for now. In memory: after a restart
    each is simply asked for once more."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, chance: Callable[[], float] = random.random):
        self._clock, self._chance = clock, chance
        self._failed: dict[str, tuple[int, float]] = {}     # digest -> (times, not before)

    def choose(self, entries, *, over_relay: bool) -> list[str]:
        from tools.network.fleet_sync.blob_transport import MAX_BLOB_REQUEST_DIGESTS

        sizes = {e.digest: int(e.size) for e in entries}
        for gone in set(self._failed) - set(sizes):
            del self._failed[gone]
        now, left, chosen = self._clock(), RELAY_FILES_ROUND_BYTES, []
        for digest, size in sorted(sizes.items(), key=lambda item: (item[1], item[0])):
            if len(chosen) == MAX_BLOB_REQUEST_DIGESTS:
                break
            if self._failed.get(digest, (0, now))[1] > now:
                continue
            if over_relay:
                if size > RELAY_FILE_MAX_BYTES or size > left:
                    break                       # sorted: every one behind it is larger
                left -= size
            chosen.append(digest)
        return chosen

    def note(self, arrived: Iterable[str], failed: Iterable[str]) -> None:
        for digest in arrived:
            self._failed.pop(digest, None)
        for digest in failed:
            times = self._failed.get(digest, (0, 0.0))[0] + 1
            wait = min(FILE_RETRY_S * 2 ** min(times - 1, 20), FILE_RETRY_MAX_S)
            self._failed[digest] = (times, self._clock() + wait * (1 + self._chance() / 2))


class FleetSyncScheduler:
    """One direct listener plus bounded, roster-filtered outbound pulls."""

    def __init__(self, config: FleetSyncRuntimeConfig):
        self.config = config
        self._roster_snapshot: tuple[RosterEntry, ...] = ()
        #: No personal root: org scopes only (FleetSyncRuntimeConfig).
        self._org_only = config.personal_root_pub is None
        if self._org_only:
            if (config.machine_key is not None or config.roster_entries is not None
                    or config.peer_addresses is not None
                    or config.personal_db_path is not None
                    or config.roster_machine_pub is not None
                    or config.delegation_cert is not None or config.require_delegation):
                raise ValueError("an org-only fleet sync config names no personal identity")
            if config.scope_writer_key is None or config.direct_listener:
                raise ValueError("an org-only fleet sync config sets scope_writer_key "
                                 "and direct_listener=False")
            from tools.network.org_member_channel import _NoPersonalHello

            # Refuses every personal hello; org hellos go to the org channels.
            self.authenticator = _NoPersonalHello()
        else:
            self.authenticator = FleetAuthenticator(
                config.machine_key,
                root_pub=config.personal_root_pub,
                roster_entries=lambda: self._roster_snapshot,
                roster_machine_pub=config.roster_machine_pub,
                delegation_cert=config.delegation_cert,
                require_delegation=config.require_delegation,
            )
        self.store = (SQLiteFleetSyncStore(config.personal_db_path)
                      if config.personal_db_path is not None else None)
        #: (scope, source) -> monotonic time before which a source that
        #: cannot cover this store's pinned bootstrap is not pulled again,
        #: and those already said once (auto-hv2u5).
        self._bootstrap_waits: dict[tuple[str, str], float] = {}
        #: (scope, who asks) -> (rows in all, count again from then on): a peer that stays
        #: without one author asks every round, and a large store reads much.
        self._row_totals: dict[tuple[str, Projection], tuple[int, float]] = {}
        #: scope -> (organization, operation) of a relay pull still running in
        #: the connector after this scheduler went on with its round.
        self._left_running: dict[str, tuple[str, str]] = {}
        self._bootstrap_wait_logged: set[tuple[str, str]] = set()
        self.server = FleetDirectServer(
            self.authenticator,
            self._handle,
            host=config.listen_host,
            port=config.listen_port,
            org_channel_for=self._org_channel_for_genesis,
        )
        self._task: asyncio.Task | None = None
        self._roster_task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self._failures: dict[str, int] = {}
        self._next_attempt: dict[str, float] = {}
        #: Scopes whose files are being fetched, and which of them wait, by peer:
        #: what one computer lacks another may have.
        self._fetching_files: set[str] = set()
        self._file_waits: dict[tuple[str, str], _AttachmentWaits] = {}
        #: (peer, organization) -> reasons its requests were refused for, as said in the log.
        self._refusals_said: dict[tuple[str, str | None], set[str]] = {}
        #: scope -> peer -> wall-clock ns of this process's last sync attempt
        #: (_sync_scope starting a pull, success or failure), merged with the
        #: durable last success for ranking (last_contact_weights).
        self._last_attempt_ns: dict[str, dict[str, int]] = {}
        #: peer -> why it could not be attempted at all, and when we will look
        #: again (auto-ieh3l acceptance 2 and 5). In memory only: the contract
        #: is explicit that a discovery miss "must not exit the service, mint a
        #: link, or write a new durable retry database".
        self._discovery_unavailable: dict[str, dict] = {}
        #: peer -> PeerPathController. One per peer, which is the guarantee
        #: auto-ieh3l gave auto-fh2nv: this machine never has two concurrent
        #: opens for the same peer.
        self._peer_paths: dict = {}
        #: scope -> {peer key: (persona_pub, machine)} relay slots for org
        #: co-members this round (see _org_peer_candidates).
        self._org_relay_locators: dict[str, dict[str, tuple[str, str]]] = {}
        #: The organization's Host-role machines serving at its relay, by
        #: scope and machine. Never sync peers (_co_member); folder transfer
        #: asks them as holders, because after a microVM session's commit
        #: the new delta is on its host first (graph://f7dc2e42-622 part A).
        self._org_host_locators: dict[str, dict[str, tuple[str, str]]] = {}
        #: genesis -> the error the host check last failed with (logged once
        #: per organization per failure state; _is_host).
        self._host_check_failing: dict[str, str] = {}
        #: peer -> (decision, loop time until which the RELAY path is held
        #: off). Set only by a stand_down or a stop; a retry leaves the relay
        #: immediately available again and the peer's own `_next_attempt`
        #: governs when the round comes back. This is what makes the
        #: controller's decision change behaviour rather than only the log.
        self._relay_hold: dict[str, tuple[str, float]] = {}
        self._activated_scopes: set[Path] = set()
        #: Per-machine random source for peer selection (see rank_peers).
        self._last_prune_at: dict[str, float] = {}
        self._after_serve_tasks: set = set()
        #: scope -> address-set fingerprint last published to the org's
        #: reachability set by this process (the row itself is compared
        #: too, so a restart with unchanged addresses writes nothing).
        self._published_reachability: dict[str, str] = {}
        self._rng = random.Random(int.from_bytes(os.urandom(8), "big"))
        #: ``{scope: (link, next pull, failures in a row)}``. After a start
        #: it begins from the last try the mirror remembers.
        self._follow_due: dict[str, tuple[tuple, float, int]] = {}
        #: ``async (stage_dir, *, source_machine_pub) -> installed`` for the
        #: PERSONAL scope, set by the owning DashboardFleetSyncService. The
        #: dashboard process holds live production handles on personal.db,
        #: so an inline quiesce always refuses there; the service's install
        #: pauses this scheduler, quiesces, installs, and resumes -- the same
        #: path the relay puller uses. None (connector, tests) installs inline.
        #: Optional ``begin()/touch()/end()`` observer for DIRECT-path serves
        #: (the connector installs one). It is how a serving connector's
        #: supervisor learns a direct stream is live: relay streams already
        #: count in the connector's active_streams, direct ones did not, and
        #: the currency watchdog recycled a connector 61s into SJC's 2.27 GB
        #: direct autonomy build -- twice (2026-09-06 20:18Z).
        self.stream_observer = None

    @property
    def port(self) -> int | None:
        return self.server.port if self.config.direct_listener else None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.running:
            return
        if not self._org_only:
            self._roster_snapshot = await asyncio.to_thread(
                lambda: tuple(self.config.roster_entries())
            )
            self.authenticator.authorize(self.authenticator.machine_pub)
        if self.config.direct_listener:
            await self.server.start()
        self._stopping.clear()
        if not self._org_only:
            self._roster_task = asyncio.create_task(
                self._refresh_roster(), name="fleet-sync-roster"
            )
        self._task = asyncio.create_task(self._run(), name="fleet-sync-scheduler")

    async def stop(self) -> None:
        self._stopping.set()
        task = self._task
        roster_task = self._roster_task
        self._task = None
        self._roster_task = None
        tasks = [candidate for candidate in (task, roster_task) if candidate]
        for candidate in tasks:
            candidate.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self.config.direct_listener:
            await self.server.stop()

    def _current_epoch(self) -> str:
        return roster_epoch(
            self._roster_snapshot, self.config.personal_root_pub
        )

    def _scope_epochs(self, scope: str) -> tuple[str, str]:
        """``(wire epoch, peer-state key)`` for one scope.

        Personal, and an org scope with no org channel on this machine:
        both are the personal roster hash, as always. An org scope with an
        org channel (auto-coea3, design §2): the wire epoch is
        org_epoch(org, newest adopted seq) and the peer-state key is
        org_state_key(org) -- one key per (machine pair, org), unchanged
        by membership changes, the same on every one of this machine's
        pulls and serves of that scope whichever hello admitted the peer.
        """
        if scope != "personal":
            channel = self._org_channels().get(scope)
            if channel is not None:
                from tools.network.fleet_org_channel import org_epoch, org_state_key

                return (
                    org_epoch(channel.org),
                    org_state_key(channel.org),
                )
        epoch = self._current_epoch()
        return epoch, epoch

    def _scope_paths(self) -> dict[str, Path]:
        """Synchronized databases by scope slug, personal always first
        (when this machine has one)."""
        scopes: dict[str, Path] = {}
        if self.config.personal_db_path is not None:
            scopes["personal"] = Path(self.config.personal_db_path)
        if self.config.sync_scopes is not None:
            for slug, path in self.config.sync_scopes().items():
                if slug != "personal":
                    scopes[str(slug)] = Path(path)
        return scopes

    def _scope_writer_key(self, scope: str) -> "KeyPair | None":
        """The key config.scope_writer_key names for *scope*, or None. With
        None every use is exactly as before the hook: the store is activated
        under the roster machine key (authenticator.machine_pub) and its
        machine write floor is signed by config.machine_key with its
        delegation certificate."""
        provider = getattr(self.config, "scope_writer_key", None)
        if provider is None or scope == "personal":
            return None
        return provider(scope)

    def _store_for(self, scope: str) -> SQLiteFleetSyncStore:
        """The scope's store, with its fleet writers activated once.

        Organization databases share the graph schema, so the same policy
        audit applies; activation fails closed on any unpoliced table.
        """
        paths = self._scope_paths()
        if scope not in paths:
            raise FleetSyncProtocolError(
                f"unknown fleet sync scope: {scope!r}"
            )
        path = paths[scope]
        if scope == "personal":
            return self.store
        if not path.exists():
            # A scope whose store is gone (Forgotten mid-round, or named by a
            # stale in-memory channel) is never re-created here: GraphDB opens
            # create by default, and a forgotten org came back as an empty
            # fleet-activated store this way (auto-2rqvu).
            raise FleetSyncProtocolError(
                f"fleet sync scope {scope!r} has no local store at {path}; not creating one"
            )
        # The cache is by path, and a path can be a NEW file: `graph follow
        # remove` then `add` deletes and recreates a followed mirror under the
        # same name (Windows signed-release node, 2026-09-26: every follow
        # round then failed with "fleet writers are not active"). A cached
        # path counts as activated only while the file still carries the
        # capture triggers.
        if path in self._activated_scopes and not _store_carries_capture(path):
            self._activated_scopes.discard(path)
        if path not in self._activated_scopes:
            from tools.graph.db import GraphDB

            graph = GraphDB(path)
            try:
                writer = self._scope_writer_key(scope)
                graph.activate_fleet_sync_writers(
                    writer.public_hex if writer is not None
                    else self.authenticator.machine_pub
                )
            finally:
                graph.close()
            self._activated_scopes.add(path)
        return SQLiteFleetSyncStore(path)

    # -- org channels (auto-coea3) -----------------------------------------

    def _scope_org_from_store(self, scope: str, store: "SQLiteFleetSyncStore") -> str | None:
        """The organization (ledger genesis id) an org scope's store holds,
        for a scope this node has no channel for: the genesis, once landed,
        whose org label is the org id the store's own bootstrap row names
        for the slug (org_ops.list_orgs). Refuses a genesis with another
        label; answers None, and the floor is held back for the round, when
        no genesis has landed, its label cannot be read, the stores cannot
        be listed, or no row names the slug: the organization a floor is
        verified against is always one this node's roster named (review of
        599cc7a1: no fail-open path)."""
        genesis, label = store.organization_genesis()
        if genesis is None or label is None:
            return None   # no genesis, or one whose org label cannot be read
        try:
            from tools.graph import org_ops

            expected = {ref.slug: str(ref.id) for ref in org_ops.list_orgs()}.get(scope)
        except Exception:
            logger.warning(
                "fleet sync scope %r: organization stores could not be listed; "
                "the persona write floor is held back", scope, exc_info=True,
            )
            return None
        if expected is None:
            return None   # no bootstrap row names this slug: nothing to check against
        if str(label) != expected:
            raise WriteFloorError(
                f"scope {scope!r} holds a genesis for organization {label!r}; "
                f"the roster names {expected!r}"
            )
        return genesis

    def _org_channels(self) -> dict[str, "OrgFleetAuthenticator"]:
        """scope slug -> org hello authenticator, for the scopes that have
        one. A failing provider yields no channels rather than a crash: the
        personal path does not depend on it."""
        provider = self.config.org_channels
        if provider is None:
            return {}
        try:
            return dict(provider())
        except Exception:
            logger.warning("fleet sync: org channel provider failed", exc_info=True)
            return {}

    def _org_relay_slots(self) -> dict[str, list]:
        """scope slug -> the org's live serving slots at its relay, or {}."""
        provider = self.config.org_relay_slots
        if provider is None:
            return {}
        try:
            return {str(k): list(v) for k, v in provider().items()}
        except Exception:
            logger.warning("fleet sync: org relay slot provider failed", exc_info=True)
            return {}

    def _org_channel_for_genesis(self, org: str) -> "OrgFleetAuthenticator | None":
        """The org hello authenticator for an organization's genesis id (the
        listener's lookup for an incoming org hello), or None."""
        for channel in self._org_channels().values():
            if channel.org == org:
                return channel
        return None

    def _org_scopes_for(self, admitted_org: str) -> list[str]:
        """The scope slugs this machine syncs for *admitted_org*."""
        return [
            scope for scope, channel in self._org_channels().items()
            if channel.org == admitted_org and scope != "personal"
        ]

    def _confine_scope(
        self, scope: str, admitted_org: str | None, *, follow: bool = False
    ) -> str:
        """A connection admitted by an org hello may request only that
        organization's scope: never the personal scope, never another
        organization's. A personal-admitted connection is unrestricted.
        Returns this machine's own scope to serve.

        A scope slug is a machine-local name: two members can hold one
        organization under different slugs, and a host holds no slug at all
        (auto-j1n2k). So the organization may also be named by its identity:
        a request whose scope is the admitted organization's genesis id is
        served this machine's scope for that organization.

        A ``follow`` admission (org:follow link, design of record
        graph://5f2f5a49-00d §10.3) is confined to the organization its link
        grants, whatever name the request carries: a follower only knows the
        name it gave its own mirror, which may be another than ours, and it
        learns the genesis id with its first sweep. So the name decides
        nothing and opens nothing; ``personal`` is refused as malformed."""
        if admitted_org is None:
            return scope
        mine = self._org_scopes_for(admitted_org)
        if scope == admitted_org and len(mine) == 1:
            return mine[0]
        if follow:
            if scope == "personal" or len(mine) != 1:
                raise FleetSyncScopeRefused(
                    f"follow scope confinement: scope {scope!r} is not the "
                    "organization this follow admission names"
                )
            return mine[0]
        if scope not in mine:
            raise FleetSyncScopeRefused(
                f"scope {scope!r} is not the organization this connection "
                "was admitted to"
            )
        return scope

    def _admitted_scope(
        self, scope: str, admitted_org: str | None, peer_pub: str, *, follow: bool = False
    ) -> str:
        """:meth:`_confine_scope` for a request of *peer_pub*. A refusal is
        said once for each peer and reason, and again only after that peer was
        served: it asks every round, and the refused side is told nothing."""
        key = (peer_pub, admitted_org)
        try:
            mine = self._confine_scope(scope, admitted_org, follow=follow)
        except FleetSyncScopeRefused as refusal:
            said = self._refusals_said.setdefault(key, set())
            if str(refusal) not in said and len(said) < MAX_REFUSALS_SAID:
                said.add(str(refusal))
                logger.warning(
                    "fleet sync refused %s: %s (organization %s; said once until it is served)",
                    peer_pub[:12] or "a follower", refusal, str(admitted_org)[:12],
                )
            raise
        if not follow:              # followers come without a name of their own: one served says nothing of another
            self._refusals_said.pop(key, None)
        return mine

    def follow_frontier(self, org: str) -> int | None:
        """The organization's frontier F this member can serve a follower up
        to: the minimum over its covered persona write floors for the org's
        scope, the same value ``_handle`` computes for a follow admission
        (design of record graph://5f2f5a49-00d §10.2; graph://6ad52a52-f75
        pieces 4 and 6). ``None`` when this member holds no covered persona
        write floor for the organization — it cannot claim F, so the link
        server refuses the follow before a byte is served (the member-local
        CLOSE_FOLLOW_NO_FRONTIER refusal, §10.3). Blocking (opens the store):
        callers on an event loop wrap it in ``asyncio.to_thread``."""
        floors: list[int] = []
        for scope in self._org_scopes_for(org):
            store = self._store_for(scope)
            floors.extend(
                int(v) for v in store.covered_persona_frontiers().values()
            )
        if not floors:
            return None
        return min(floors)

    def _blob_paths(self, admitted_org: str | None) -> list[Path]:
        """Stores a blob request may be answered from: every synchronized
        scope for a personal-admitted peer (digests are self-certifying),
        only the admitted organization's scope(s) for an org-admitted one."""
        paths = self._scope_paths()
        if admitted_org is None:
            return list(paths.values())
        return [paths[s] for s in self._org_scopes_for(admitted_org) if s in paths]

    def _publish_org_reachability(self) -> None:
        """This machine's row in each org scope's reachability set, written
        only when its address set changed since the stored row. Skipped for
        a scope whose database is not the one the settings write path
        resolves for that slug (an explicitly pathed scope in a test or
        harness process without AUTONOMY_ORGS_DIR), so a row never lands in
        a store this scheduler does not sync."""
        provider = self.config.advertised_addresses
        if provider is None:
            return
        channels = self._org_channels()
        if not channels:
            return
        try:
            addresses = tuple(provider())
        except Exception:
            logger.warning("fleet sync: advertised address provider failed", exc_info=True)
            return
        from tools.graph.db import _org_db_path
        from tools.network.fleet_org_reachability import (
            digest_addresses, publish_if_changed,
        )

        fingerprint = digest_addresses(addresses)
        paths = self._scope_paths()
        for scope, channel in channels.items():
            if scope == "personal" or scope not in paths:
                continue
            if self._published_reachability.get(scope) == fingerprint:
                continue
            try:
                if Path(_org_db_path(scope)).resolve() != Path(paths[scope]).resolve():
                    logger.info(
                        "fleet sync scope %r: reachability row not published; the "
                        "scope's database is not the settings home for that slug",
                        scope,
                    )
                    self._published_reachability[scope] = fingerprint
                    continue
                written = publish_if_changed(
                    scope, channel.machine_key, channel.persona_cert, addresses,
                )
            except Exception:
                logger.warning(
                    "fleet sync scope %r: reachability row publish failed",
                    scope, exc_info=True,
                )
                continue
            self._published_reachability[scope] = fingerprint
            if written:
                logger.info(
                    "fleet sync scope %r: published this machine's %d address(es) "
                    "to the org reachability set", scope, len(addresses),
                )

    def _co_member(self, channel: "OrgFleetAuthenticator", persona: str, *,
                   unknown: bool = False) -> bool:
        """Whether *persona* is a co-member to pull *channel*'s organization
        from: a member, never this machine's own persona, and not a host.
        *unknown* is the answer while membership cannot be told (is_member
        None); every source admits it, as before (the org hello proves who
        on connect). A host offers
        member-message/1 only and is not a fleet-sync peer; dialling it every
        round failed capability negotiation for each host in each
        organization (auto-bbfl1). "Is a host" is the fold's
        (config.is_host); a host still syncs FROM here, served
        Projection.HOST (auto-yhsbs.4)."""
        if persona == channel.persona_pub:
            return False
        member = channel.is_member(persona)
        if member is None:
            member = unknown
        if not member:
            return False
        return not self._is_host(channel.org, persona)

    def _is_host(self, genesis: str, persona: str) -> bool:
        """config.is_host for discovery, with a check that cannot answer (no
        ledger, an empty or tampered one) treated as "not a host", so
        discovery still dials the organization's co-members. Serving does not
        use this (:meth:`_host_admission` fails closed). Logged once per organization each time the check starts
        failing, or fails differently."""
        check = self.config.is_host
        if check is None:
            return False
        try:
            answer = bool(check(genesis, persona))
        except Exception as exc:
            state = f"{type(exc).__name__}: {exc}"[:200]
            if self._host_check_failing.get(genesis) != state:
                self._host_check_failing[genesis] = state
                logger.warning(
                    "org %s: host check failed (%s); treating peers as not hosts",
                    genesis[:12], state)
            return False
        if self._host_check_failing.pop(genesis, None) is not None:
            logger.info("org %s: host check answers again", genesis[:12])
        return answer

    def _org_peer_candidates(
        self, channels: Mapping[str, "OrgFleetAuthenticator"],
    ) -> dict[str, dict[str, tuple[str, ...]]]:
        """scope -> {machine_pub: addresses} of co-member machines: the
        verified reachability rows replicated into each org scope's own
        database, unioned with the org_peer_addresses hook (first contact;
        the harness). Hook addresses come first for a machine both name."""
        from tools.network.fleet_org_reachability import (
            co_member_addresses,
            seeded_co_member_addresses,
        )

        merged: dict[str, dict[str, list[str]]] = {}
        provider = self.config.org_peer_addresses
        if provider is not None:
            try:
                for scope, peers in provider().items():
                    merged.setdefault(str(scope), {})
                    for machine_pub, addresses in peers.items():
                        merged[str(scope)][machine_pub] = list(addresses)
            except Exception:
                logger.warning(
                    "fleet sync: org peer address provider failed", exc_info=True
                )
        paths = self._scope_paths()
        for scope, channel in channels.items():
            if scope == "personal" or scope not in paths:
                continue
            try:
                # Rows under MY persona are my own fleet's machines (this
                # process key's predecessors included): pulled on the
                # personal path, never as org co-members.
                rows = co_member_addresses(
                    paths[scope], org=channel.org,
                    own_machine_pub=channel.machine_pub,
                    is_member=lambda persona, _ch=channel: self._co_member(_ch, persona, unknown=True),
                )
            except Exception:
                logger.warning(
                    "fleet sync scope %r: reachability rows unreadable",
                    scope, exc_info=True,
                )
                continue
            # The machine-local install seed (what the sponsor served at
            # join) fills in ONLY machines with no replicated row yet: the
            # first pull brings the real rows, which shadow it from then on.
            try:
                seeded = seeded_co_member_addresses(
                    scope, org=channel.org,
                    own_machine_pub=channel.machine_pub,
                    is_member=lambda persona, _ch=channel: self._co_member(_ch, persona, unknown=True),
                )
            except Exception:
                logger.warning(
                    "fleet sync scope %r: install seed unreadable", scope, exc_info=True,
                )
                seeded = {}
            for machine_pub, addresses in seeded.items():
                rows.setdefault(machine_pub, addresses)
            bucket = merged.setdefault(scope, {})
            for machine_pub, addresses in rows.items():
                known = bucket.get(machine_pub, [])
                bucket[machine_pub] = known + [a for a in addresses if a not in known]
            # The org's live serving slots at its relay: every co-member
            # machine serving the organization right now, dialable through
            # the relay carrier whether or not it published a direct address.
            # Keyed by the slot's serving machine (stable per org and
            # machine); the org hello still proves WHO on connect.
            relay_slots = self._org_relay_slots().get(scope) or ()
            locators = self._org_relay_locators.setdefault(scope, {})
            locators.clear()
            host_locators = self._org_host_locators.setdefault(scope, {})
            host_locators.clear()
            for slot in relay_slots:
                persona = slot.get("persona_pub") if isinstance(slot, Mapping) else None
                machine = slot.get("machine") if isinstance(slot, Mapping) else None
                if not persona or not machine or persona == channel.persona_pub \
                        or machine == channel.machine_pub:
                    continue  # my own persona's machines are my fleet's
                # An unknown member is dialled, as before: the org hello
                # proves who on connect. A host never is (auto-bbfl1).
                if not self._co_member(channel, persona, unknown=True):
                    if channel.is_member(persona) and self._is_host(channel.org, persona):
                        host_locators[str(machine)] = (str(persona), str(machine))
                    continue
                locators[str(machine)] = (str(persona), str(machine))
                bucket.setdefault(str(machine), [])
            # Machines that dialled us and introduced themselves in their
            # org hello: sync is pull-only, so this is how the first-dialled
            # side learns where to pull back until the peer's row crosses.
            for machine_pub, addresses in channel.admitted_addresses().items():
                if machine_pub in (self.authenticator.machine_pub, channel.machine_pub):
                    continue
                known = bucket.get(machine_pub, [])
                bucket[machine_pub] = known + [a for a in addresses if a not in known]
        # A peer with no direct address but a relay slot stays a candidate:
        # the pull tries nothing direct and falls back to the relay, as a
        # rostered peer that publishes only a locator does.
        return {
            scope: {
                pub: tuple(addrs) for pub, addrs in peers.items()
                if addrs or pub in self._org_relay_locators.get(scope, {})
            }
            for scope, peers in merged.items()
        }

    async def refresh_roster(self) -> None:
        """Refresh the verified admission snapshot, including serve-only runtimes."""
        snapshot = await asyncio.to_thread(
            lambda: tuple(self.config.roster_entries())
        )
        resolve(snapshot, anchor_root_pub=self.config.personal_root_pub)
        self._roster_snapshot = snapshot
        self.authenticator.invalidate_authorization_cache()

    async def _refresh_roster(self) -> None:
        while not self._stopping.is_set():
            try:
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=self.config.poll_interval
                )
                continue
            except asyncio.TimeoutError:
                pass
            try:
                await self.refresh_roster()
            except Exception:
                logger.warning("fleet roster refresh failed", exc_info=True)

    def _projection_for(self, follow_admission: bool, admitted_org: str | None,
                        peer_pub: str) -> Projection:
        """The surface this request is served. A follow admission: the public
        projection (design of record graph://5f2f5a49-00d §10.2). An org peer
        whose proved persona holds the host role in the fold now: the HOST
        projection, the ledger and nothing else (auto-yhsbs.4, T4), chosen
        here and never asked for. Another member's computer: everything but
        the sessions of a person (MEMBER, auto-y6v2v). One's own computers,
        through whichever hello: the full replicated surface."""
        if follow_admission:
            return Projection.PUBLIC
        if admitted_org is not None and self._host_admission(admitted_org, peer_pub):
            return Projection.HOST
        if admitted_org is not None and not self._own_person(admitted_org, peer_pub):
            return Projection.MEMBER
        return Projection.FULL

    def _own_person(self, genesis: str, peer_pub: str) -> bool:
        """Whether the org peer *peer_pub* speaks for the same person as this
        computer. Anything unknown is another person."""
        channel = self._org_channel_for_genesis(genesis)
        admitted = channel.admitted(peer_pub) if channel is not None else None
        return admitted is not None and admitted.persona_pub == channel.persona_pub

    def from_member(self, org_channel, peer_pub: str) -> bool:
        """Whether what *peer_pub* delivers on *org_channel* (None: the personal
        route) comes to a person's computer from another person's. The
        organization's hello admits no computer of one's own person
        (OrgFleetAuthenticator._verify_peer). Never on a host: it stands for
        nobody and holds nothing of a person's own (Projection.HOST), and its
        image can't read what the dashboard's plugins declare."""
        return (org_channel is not None and not self._org_only
                and not self._own_person(org_channel.org, peer_pub))

    def _own_computers(self) -> frozenset[str]:
        """The keys of this person's computers, each of which writes under its
        own (an entry's origin), those no longer in use included."""
        return frozenset({self.authenticator.machine_pub, *(e.machine_pub for e in self._roster_snapshot)})

    def _host_admission(self, genesis: str, peer_pub: str) -> bool:
        """Whether the org peer *peer_pub* (its serving key) was admitted as
        a host: its proved persona holds the host role in the fold now. A
        check that cannot answer raises, and that request fails: serving must
        never fall back to the full surface (unlike discovery's
        :meth:`_is_host`, where "not a host" only decides whom to dial)."""
        check = self.config.is_host
        if check is None:
            return False
        channel = self._org_channel_for_genesis(genesis)
        admitted = channel.admitted(peer_pub) if channel is not None else None
        if admitted is None:
            return False
        return bool(check(genesis, admitted.persona_pub))

    async def _handle(
        self,
        _token: str,
        message: bytes,
        peer_pub: str,
        *,
        telemetry_channel: str = "direct",
        telemetry_mode: str = "delta",
        telemetry_stats: dict[str, int] | None = None,
        telemetry_started_at_ns: int | None = None,
        telemetry_started_monotonic_ns: int | None = None,
        authorize: Callable[[str], None] | None = None,
        admitted_org: str | None = None,
        admission=None,
    ):
        """``authorize`` / ``admitted_org``: set by the listener for a
        connection admitted by the ORG hello (fleet_org_channel): the
        per-message re-check is that authenticator's, and the connection is
        confined to the admitted organization's scope. Absent, the
        connection is a personal-roster one and behaves exactly as before.

        ``admission`` is the whole :class:`fleet_sync_channel.Admission` for a
        caller that has one to hand — the link server serving an ``org:follow``
        grant passes ``Admission(kind="follow", org=<meta.org>)`` and no client
        credential (design of record graph://5f2f5a49-00d §10.1). Its ``org``
        confines the scope like ``admitted_org``, and a ``follow`` admission
        carries no per-message authorizer (the link's fragment key already
        authenticated the whole exchange), so the re-check is a no-op and the
        stateless follower leaves no ``fleet_sync_peer_state`` frontier row.
"""
        from tools.network.fleet_sync.blob_transport import peek_request_op

        follow_admission = getattr(admission, "kind", None) == "follow"
        if admission is not None and admitted_org is None:
            admitted_org = getattr(admission, "org", None)
        projection = self._projection_for(follow_admission, admitted_org, peer_pub)
        host_admission = projection is Projection.HOST
        if follow_admission:
            authorize = lambda _pub: None  # noqa: E731 — link auth, not peer
        if authorize is None:
            authorize = self.authenticator.authorize
        op = peek_request_op(message)
        if op is not None and op.startswith("fountain."):
            # Shared-folder objects (RaptorQ, tools/network/fleet_transfer):
            # the same admitted channel, confined by the same admission.
            # A follow admission carries no shared folders. A host admission
            # is served them: the host service keeps the organization's
            # folder copies with this same transfer (operator 2026-11-24,
            # graph://f7dc2e42-622 decisions 1, 2 and 11).
            if follow_admission:
                return canonical_json({"v": 1, "ok": False, "error": "unavailable"})
            authorize(peer_pub)
            from tools.network.fleet_transfer import serve as transfer_serve

            return await transfer_serve(
                message, peer_pub=peer_pub, admitted_org=admitted_org,
            )
        # Everything below is organization sync: attachment bodies ("blob")
        # and row pulls. A host service serves neither; shared-folder objects
        # (fountain.*, above) are all it holds for others.
        if not getattr(self.config, "serves_org_pulls", True):
            raise FleetSyncProtocolError(
                "this machine serves no sync pulls (a host service: organization "
                "sync never pulls from a host)"
            )
        if op == "blob":
            if follow_admission or host_admission:
                # A follow admission serves attachment METADATA only; blob
                # BODIES are deferred to a later version (design of record
                # graph://5f2f5a49-00d §10.3). Answer any blob request with an
                # empty response — every requested digest reported missing, no
                # chunk served, no store touched.
                return self._follow_blob_response(message)
            return self._blob_response(
                message, peer_pub, telemetry_channel,
                authorize=authorize, admitted_org=admitted_org,
            )
        (
            _requested_epoch, resume_trail, peer_digest, scope, bootstrap,
            protocol_version, watermarks, known_personas,
        ) = decode_pull_request(message)
        # DIAGNOSTIC (2026-09-08, operator escalation): name every scope a peer
        # actually ASKS for, before any confinement or store resolution. Home
        # logs a completed round per scope, so a scope that is never requested
        # is invisible — org scopes stopped appearing in the serve log at
        # 2026-09-07T20:28 with no error, and this line distinguishes "the peer
        # stopped asking" from "home refused/failed" without guessing.
        logger.warning(
            "fleet sync PULL REQUEST from %s: scope=%r admitted_org=%r "
            "bootstrap=%s proto=%s watermarks=%s known_scopes=%s",
            peer_pub[:12], scope, admitted_org, bootstrap, protocol_version,
            len(watermarks or ()), sorted(self._scope_paths()),
        )
        # The name the peer used goes back on the wire (it checks the
        # sweep's scope against what it asked for); everything on this side
        # uses this machine's own scope.
        wire_scope = scope
        scope = self._admitted_scope(scope, admitted_org, peer_pub, follow=follow_admission)
        store = await asyncio.to_thread(self._store_for, scope)
        # The peer's frontier arrives here on every pull because the server
        # cannot page a delta without it. Keeping it is what lets the Fleet
        # view say how far behind a peer IS, rather than only when it last
        # connected -- a peer can pull every twenty seconds and be sixteen
        # hours behind. Nothing new crosses the wire; this only stops
        # discarding what already did. It must never fail the serve.
        if watermarks and not follow_admission:
            # A follow admission has no peer credential and the server holds
            # no per-follower state (design of record §10.1): the frontier row
            # is keyed by a peer machine, which a follower is not.
            from tools.network import fleet_sync_peer_scope

            def record(store=store) -> None:
                # Reduced on arrival against THIS machine's cursors now, per
                # origin (graph://6aa9bffc-ca9 Record 3).
                fleet_sync_peer_scope.record_frontier(
                    peer_pub, scope=scope, watermarks=watermarks,
                    local=store.origin_watermarks(),
                )

            with contextlib.suppress(Exception):
                await asyncio.to_thread(record)
        epoch, state_epoch = self._scope_epochs(scope)
        record_here = telemetry_stats is None
        stats = telemetry_stats if telemetry_stats is not None else {}
        stats.setdefault("bytes_sent", 0)
        stats.setdefault("bytes_received", len(message))
        stats.setdefault("mutation_frames", 0)
        stats.setdefault("transactions", 0)
        started_at_ns = telemetry_started_at_ns or time.time_ns()
        started_monotonic_ns = (
            telemetry_started_monotonic_ns or time.monotonic_ns()
        )

        async def response():
            digest = hashlib.sha256()
            count = 0
            deferred_after_done = False
            outcome = "failed"
            error_code = "stream_incomplete"
            # One connection for every page and group of this stream.
            session = _ServeSession(store)
            try:
                # Frames are only intelligible between machines that agree on
                # the replicated surface. Refuse a mixed-schema pull with a
                # typed frame the puller records as a pause, and let the
                # ordinary poll loop resume once the lagging machine's own
                # software applies the same migration locally.
                local_digest = await asyncio.to_thread(
                    store.compatibility_digest
                )
                if peer_digest != local_digest:
                    from tools.network import build_version
                    refusal = encode_schema_refusal(
                        digest=local_digest, version=protocol_version,
                        built_at=build_version.disk_built_at(),
                    )
                    stats["bytes_sent"] += len(refusal)
                    error_code = "schema_mismatch"
                    yield refusal
                    return
                # The presented trail names transactions, never local row
                # ids; the position is recomputed here so a database restored
                # from backup re-serves its divergence window instead of
                # honouring a cursor into journal rows that no longer exist.
                # Local alias (assigning the parameter name inside this
                # generator would make it generator-local and unbound).
                # A request without a watermark map (older client, or a
                # trail-only resume): the trail names transactions the peer
                # verified, so its newest timestamp per origin is a
                # watermark the peer has earned. Origins absent from the
                # trail replay from 0; last-writer-wins makes that inert.
                origin_watermarks = (
                    dict(watermarks) if watermarks is not None
                    else watermarks_from_trail(resume_trail)
                )
                # The map proves the prefix it covers, which feeds the same
                # served-ack floor the trail did (may be 0).
                cursor = await asyncio.to_thread(
                    store.implied_ack_ref, origin_watermarks
                )
                # An empty server has nothing a bootstrap delivers; two
                # freshly prepared machines must meet through (empty) deltas,
                # not by seeding each other's blank databases.
                server_has_content = await asyncio.to_thread(store.has_state)
                served_bootstrap = False
                sweep_frontier: dict[str, int] = {}
                needs_bootstrap = serve_bootstrap_decision(cursor, bootstrap)
                # One question, one answer: a peer that needs a bootstrap and
                # can speak the sweep gets the sweep. There is no second
                # bootstrap mechanism to negotiate against any more.
                serve_sweep = needs_bootstrap and server_has_content
                # A follower sees the organization as one author with one
                # position (graph://6ad52a52-f75 principle 5, pieces 4 and 6;
                # bead auto-8cpnm): the org frontier F is this member's
                # minimum over its covered persona write floors, the follower's
                # cursor c is one integer presented under the organization's
                # id, nothing above F is served, and no machine, persona or
                # origin map ever crosses. Without a covered floor the member
                # cannot claim F and refuses.
                follow_frontier: int | None = None
                follow_cursor = 0
                if follow_admission:
                    covered = await asyncio.to_thread(
                        store.covered_persona_frontiers
                    )
                    if not covered:
                        refusal = encode_follow_no_frontier_refusal(scope=scope)
                        stats["bytes_sent"] += len(refusal)
                        error_code = "follow_no_frontier"
                        yield refusal
                        return
                    follow_frontier = min(int(v) for v in covered.values())
                    follow_cursor = int((watermarks or {}).get(admitted_org, 0))
                    serve_sweep = follow_cursor == 0 and server_has_content
                if follow_admission and not serve_sweep:
                    # A follow delta whose cursor predates the catalog's
                    # retention window may have missed a pruned demotion
                    # tombstone. Refuse with a typed too-old error and no
                    # rows; the follower answers with a full sweep (§10.2).
                    too_old = await asyncio.to_thread(
                        store.follow_delta_too_old, follow_cursor
                    )
                    if too_old:
                        refusal = encode_follow_too_old_refusal(scope=scope)
                        stats["bytes_sent"] += len(refusal)
                        error_code = "pull_too_old"
                        yield refusal
                        return
                total_frame = None
                if server_has_content and projection in (Projection.FULL, Projection.MEMBER):
                    # How much there is in all, so that the other side can
                    # show a share, whether its first copy goes as a sweep or
                    # as a delta (one that holds rows of its own). The reader
                    # keeps it only while its first copy isn't through. A number
                    # to show, never a condition: it rides on a keepalive,
                    # which every version passes over, and without it the copy
                    # goes on as before.
                    try:
                        if bootstrap or (await session.run(session.much_to_send, origin_watermarks))[0]:
                            total, again_at = self._row_totals.get((scope, projection), (0, 0.0))
                            if time.monotonic() >= again_at:
                                total, _waited_s, ran_s = await session.run(session.count_live_rows, projection)
                                self._row_totals[scope, projection] = (total, time.monotonic() + max(5.0, 100 * ran_s))
                                logger.info("fleet sync serve %s scope %r: %d row(s) in all, counted in %.2fs",
                                            peer_pub[:12], scope, total, ran_s)
                            total_frame = canonical_json({"v": protocol_version, "kind": "keepalive", "total": total})
                    except Exception:
                        logger.warning("fleet sync serve scope %r: rows not counted",
                                       scope, exc_info=True)
                if total_frame is not None and not serve_sweep:
                    stats["bytes_sent"] += len(total_frame)
                    yield total_frame
                if serve_sweep:
                    # The peer asked for a bootstrap, so it gets the
                    # frontier its sweep is anchored to. Emitted ONCE,
                    # before any page.
                    #
                    # Read BEFORE serving anything, and never advanced: the
                    # partition is SWEEP <= F / PULL > F, so a frontier taken
                    # later would move the boundary and strand every key
                    # between the two readings. Anything landing after this
                    # read is above F and belongs to the peer's delta.
                    sweep_frontier = await asyncio.to_thread(
                        store.origin_watermarks
                    )
                    if follow_admission:
                        # The partition for a follower is F for every origin,
                        # never above this server's own cursor for it: a
                        # completed follow sweep is the live public surface at
                        # or below F, and nothing above F is served.
                        sweep_frontier = {
                            origin: min(int(follow_frontier), int(held))
                            for origin, held in sweep_frontier.items()
                        }
                    # The source is the key this side authenticated with on
                    # THIS connection: the organization channel's machine key
                    # for an org hello, the personal one otherwise. The puller
                    # requires it to be the peer it authenticated, and the two
                    # keys can differ on one machine (a host's first pull,
                    # SJC-3 2026-11-25: "sweep.begin source is not the
                    # authenticated peer").
                    source_channel = (self._org_channel_for_genesis(admitted_org)
                                      if admitted_org is not None else None)
                    begin_body = {
                        "v": protocol_version,
                        "kind": SWEEP_BEGIN_KIND,
                        "scope": wire_scope,
                        "source_machine_pub": (
                            source_channel.machine_pub if source_channel is not None
                            else self.authenticator.machine_pub),
                        "frontier": sweep_frontier,
                    }
                    if host_admission:
                        # The sets this sweep carries: a host records them as
                        # covered once it completes (host_coverage).
                        begin_body["host_sets"] = sorted(host_set_ids())
                    if follow_admission:
                        # The follow reply's opening marker; absent under FULL,
                        # so a fleet member's sweep does not change by a byte.
                        begin_body["projection"] = "public"
                        # One origin, one position: the organization at F. The
                        # source is the organization too: no machine identity
                        # crosses to a follower.
                        begin_body["source_machine_pub"] = admitted_org
                        begin_body["frontier"] = {admitted_org: int(follow_frontier)}
                    begin = canonical_json(begin_body)
                    stats["bytes_sent"] += len(begin)
                    yield begin
                    if total_frame is not None:             # a sweep opens with its begin
                        stats["bytes_sent"] += len(total_frame)
                        yield total_frame

                    # Pages, in canonical address order. The framing is the
                    # v4 delta framing unchanged: a swept page is contiguous
                    # runs of one (origin, transaction), which is exactly what
                    # a transaction group already is. Reusing it means no
                    # second codec to drift, and the receiver applies each run
                    # as it lands -- so what is committed is always a
                    # contiguous prefix of the address order, which is the
                    # property a crashed sweep resumes on.
                    sweep_cursor = None
                    swept_records = 0
                    while True:
                        authorize(peer_pub)
                        page, _waited_s, _ran_s = await session.run(
                            session.sweep_page, sweep_frontier, sweep_cursor,
                            SERVE_GROUP_OPERATIONS, MAX_TRANSACTION_FRAME_BYTES,
                            projection=projection,
                        )
                        run: list = []
                        run_identity = None
                        for item in page.records:
                            identity = (
                                item.origin_incarnation, item.transaction_id
                            )
                            if identity != run_identity:
                                if run:
                                    for frame, counted in _sweep_run_frames(
                                        run, admitted_org if follow_admission else None,
                                    ):
                                        # Swept frames must enter the digest,
                                        # and OPERATION frames the count, on
                                        # exactly the terms the receiver uses.
                                        # A summary that disagrees with what
                                        # the receiver computed rejects the
                                        # pull and discards every row.
                                        _digest_add(digest, frame)
                                        if counted:
                                            count += 1
                                        stats["bytes_sent"] += len(frame)
                                        yield frame
                                run = []
                                run_identity = identity
                            run.append(item)
                        if run:
                            for frame, counted in _sweep_run_frames(
                                run, admitted_org if follow_admission else None,
                            ):
                                _digest_add(digest, frame)
                                if counted:
                                    count += 1
                                stats["bytes_sent"] += len(frame)
                                yield frame
                        swept_records += len(page.records)
                        if page.exhausted:
                            break
                        sweep_cursor = page.examined_through
                        if sweep_cursor is None:
                            break

                    end = canonical_json({
                        "v": protocol_version,
                        "kind": SWEEP_END_KIND,
                        "records": swept_records,
                    })
                    stats["bytes_sent"] += len(end)
                    yield end
                    served_bootstrap = True
                # A resolvable trail is the peer's durable acknowledgement of
                # this journal's prefix through that transaction. Record it
                # before serving; the fleet-wide floor of these
                # acknowledgements is what authorizes journal pruning.
                if cursor > 0 and not follow_admission:
                    # A follower leaves no served-ack row: the server keeps no
                    # per-follower state (§10.2, QA-5).
                    try:
                        await asyncio.to_thread(
                            store.record_served_ack,
                            peer_pub, state_epoch, cursor,
                        )
                    except Exception:
                        logger.warning(
                            "fleet sync served-ack record failed",
                            exc_info=True,
                        )
                if served_bootstrap:
                    # THE PARTITION. The sweep delivered every key at or below
                    # F, so the delta serves strictly above it. F was read once
                    # before the first page and never advanced, so the two
                    # halves meet exactly: nothing is served twice and nothing
                    # falls between them.
                    origin_watermarks = sweep_frontier
                elif follow_admission:
                    # A pure delta reply to a follow admission opens with its
                    # own control record (a bootstrap reply already opened with
                    # sweep.begin, which carried the marker). The follower
                    # refuses any reply that does not open projected (§10.2).
                    pull_begin = canonical_json({
                        "v": protocol_version,
                        "kind": PULL_BEGIN_KIND,
                        "scope": scope,
                        "projection": "public",
                        "frontier": {admitted_org: int(follow_frontier)},
                    })
                    stats["bytes_sent"] += len(pull_begin)
                    yield pull_begin
                elif host_admission:
                    # A HOST delta opens naming the sets this server serves a
                    # host, so a host that was never swept for one (made
                    # host-readable after its watermark passed the set's rows)
                    # asks for a sweep (host_coverage). Outside the digest.
                    pull_begin = canonical_json({
                        "v": protocol_version,
                        "kind": PULL_BEGIN_KIND,
                        "scope": scope,
                        "projection": "host",
                        "host_sets": sorted(host_set_ids()),
                    })
                    stats["bytes_sent"] += len(pull_begin)
                    yield pull_begin
                # Every origin is served from the puller's watermark, the
                # puller's own included (a machine restored from a backup
                # has lost its own newest writes). Frames are built from
                # catalog and live rows (catalog.transaction_items).
                # One snapshot: the server's cursor per origin, read once,
                # bounds every page and the write floor frames after them.
                serve_snapshot = await asyncio.to_thread(store.serve_snapshot)
                if follow_admission:
                    # Nothing above F is served: after a follow sweep (which
                    # delivered everything at or below F) there is no delta in
                    # this reply; a delta reply serves (c, F] as one origin.
                    pager = (
                        _FollowPager(session, follow_frontier, follow_frontier)
                        if served_bootstrap else
                        _FollowPager(session, follow_cursor, follow_frontier, bounds=serve_snapshot[0])
                    )
                else:
                    pager = _OriginPager(session, origin_watermarks, None,
                                         bounds=serve_snapshot[0], projection=projection)
                slowest_phase = ("", 0.0, "")
                # Sources whose row was sent ahead of what hangs on them.
                told: set[str] = set()
                while True:
                    authorize(peer_pub)
                    page, waited_s, ran_s = await session.run(pager.next)
                    phase_s = waited_s + ran_s
                    if phase_s > slowest_phase[1]:
                        slowest_phase = ("heads", phase_s, "")
                    if phase_s >= SLOW_SERVE_PHASE_S:
                        logger.warning(
                            "fleet sync serve %s scope %r: fetching the next "
                            "transaction heads took %.1fs (%.1fs waiting for the "
                            "serve thread, %.1fs running)",
                            peer_pub[:12], scope, phase_s, waited_s, ran_s,
                        )
                    if page is None:
                        break
                    ref, header = page
                    cursor = max(cursor, ref)
                    stats["transactions"] += 1
                    origin_key, transaction_id, timestamp_ns = header
                    offset = 0
                    more = True
                    group_index = 0
                    held: list | None = None
                    if True:
                        while more:
                            authorize(peer_pub)
                            # A large transaction is paged: each group
                            # carries its own header and the receiver
                            # applies them as they land.
                            group_limit = SERVE_GROUP_OPERATIONS
                            (items, more), waited_s, ran_s = await session.run(
                                session.transaction_group, ref, origin_key,
                                transaction_id, offset=offset,
                                limit=group_limit, projection=projection,
                            )
                            phase_s = waited_s + ran_s
                            if phase_s > slowest_phase[1]:
                                slowest_phase = ("slice", phase_s, transaction_id)
                            if phase_s >= SLOW_SERVE_PHASE_S:
                                tables = sorted({i.mutation.table for i in items})
                                logger.warning(
                                    "fleet sync serve %s scope %r: building "
                                    "%d row(s) of transaction %s (offset %d, "
                                    "tables %s) took %.1fs (%.1fs waiting for the "
                                    "serve thread, %.1fs running)",
                                    peer_pub[:12], scope, len(items), transaction_id,
                                    offset, ",".join(tables), phase_s, waited_s, ran_s,
                                )
                            offset += group_limit
                            if projection is Projection.FULL and scope != "personal" and items:
                                # Each as an unfinished part of its own
                                # transaction, which follows in its place.
                                first, _waited_s, _ran_s = await session.run(
                                    session.sources_to_send_first, items, told, origin_watermarks)
                                for ahead in first:
                                    for frame in (
                                        encode_transaction_header(
                                            ahead.origin_incarnation, ahead.transaction_id, 1, group=0, last=False),
                                        encode_operation_frame(ahead),
                                    ):
                                        _digest_add(digest, frame)
                                        stats["bytes_sent"] += len(frame)
                                        yield frame
                                    count += 1
                                    stats["mutation_frames"] += 1
                            # One group is held back until the next one with
                            # rows is known, or the transaction ends: the
                            # header's `last` must be true on the final group
                            # SENT. A later slice can yield nothing (for a
                            # host, the rows of other sets), and a reply that
                            # ended on last=false left the reader holding the
                            # transaction open for good.
                            ready: list[tuple[list, bool]] = []
                            if items:
                                if held is not None:
                                    ready.append((held, False))
                                held = items
                            if not more and held is not None:
                                ready.append((held, True))
                                held = None
                            for group_items, is_last in ready:
                                # Origin, transaction id and the group's
                                # operation count travel once in a header
                                # frame. A large transaction arrives as
                                # several groups under one transaction id;
                                # the header's `last` tells the receiver when
                                # it is whole.
                                opening = encode_transaction_header(
                                    admitted_org if follow_admission else origin_key,
                                    transaction_id, len(group_items),
                                    group=group_index, last=is_last,
                                )
                                group_index += 1
                                _digest_add(digest, opening)
                                stats["bytes_sent"] += len(opening)
                                yield opening
                                for item in group_items:
                                    authorize(peer_pub)
                                    encoded = encode_operation_frame(item)
                                    _digest_add(digest, encoded)
                                    count += 1
                                    stats["mutation_frames"] += 1
                                    stats["bytes_sent"] += len(encoded)
                                    yield encoded
                    # A transaction that yields nothing (the rare cited row
                    # this store cannot resolve) is not named to the reader:
                    # a reader is sent rows, and the position this reply
                    # reached travels once, in the write floors and the
                    # summary that end it.
                authorize(peer_pub)
                if served_bootstrap:
                    newest = await asyncio.to_thread(
                        store.newest_transaction_ref
                    )
                    cursor = max(cursor, newest)
                through_breadcrumb = None
                if follow_admission:
                    # No breadcrumb (it names a machine origin) and no write
                    # floors: a follower's position is F, carried in the
                    # opening record, and no map crosses.
                    cursor = 0
                if cursor:
                    through_breadcrumb = await asyncio.to_thread(
                        store.breadcrumb, cursor
                    )
                # WARNING on purpose: the serving connector's log level is
                # WARNING, and this one line per round is the evidence that
                # the serve reached its end (a puller reporting silence for
                # a round that has this line was not served slowly; it was
                # not delivered to).
                logger.warning(
                    "fleet sync serve %s scope %r: done after %d "
                    "transaction(s), %d frame(s); slowest phase %s %.1fs %s",
                    peer_pub[:12], scope, stats.get("transactions", 0), count,
                    slowest_phase[0] or "none", slowest_phase[1],
                    slowest_phase[2],
                )
                # Write floors go AFTER every transaction of the stream and before
                # the summary, so a receiver that records a write floor has already
                # committed everything at or below it (write_floors.py). Outside the
                # digest and count, like the other control frames.
                if not follow_admission:
                    # Another person's computer — a co-member (MEMBER) or a host
                    # of theirs (HOST) — receives only machine floors certified
                    # for the organization it is admitted to; a floor whose
                    # certificate names a different org is withheld. One's own
                    # computers (FULL) receive every held floor.
                    member_org = (admitted_org
                                  if projection in (Projection.MEMBER, Projection.HOST)
                                  else None)
                    for frame in await asyncio.to_thread(
                        store.machine_write_floor_frames, protocol_version, watermarks or {},
                        serve_snapshot, member_org,
                    ):
                        stats["bytes_sent"] += len(frame)
                        yield frame
                    for frame in await asyncio.to_thread(
                        store.persona_write_floor_frames, protocol_version, known_personas or {},
                    ):
                        stats["bytes_sent"] += len(frame)
                        yield frame
                done = encode_done(
                    epoch=epoch,
                    count=count,
                    digest=digest.hexdigest(),
                    through_transaction_ref=cursor,
                    through_breadcrumb=through_breadcrumb,
                    version=protocol_version,
                )
                stats["bytes_sent"] += len(done)
                yield done
                outcome = "success"
                error_code = ""
                # The channel server marks a streamed record final only
                # when the generator yields the next one or ENDS (one-
                # message lookahead, relaykit message_session.response_messages).
                # Everything that used to run here after the done frame
                # (served-ack prune, the telemetry write) held that frame
                # back for as long as it took; on home's autonomy store the
                # puller saw every data frame and then 60 s of silence
                # (SJC-2, 2026-09-07 07:06Z). The tail work is handed to a
                # task and the generator ends now.
                deferred_after_done = True
                self._spawn_after_serve(
                    store=store, scope=scope, epoch=state_epoch, peer_pub=peer_pub,
                    telemetry=(
                        dict(
                            channel=telemetry_channel, direction="serve",
                            mode=telemetry_mode, outcome="success",
                            started_at_ns=started_at_ns, error_code="",
                            scope=scope, **stats,
                        ) if record_here else None
                    ),
                    started_monotonic_ns=started_monotonic_ns,
                )
                return
            except asyncio.CancelledError:
                outcome = "cancelled"
                error_code = ""
                raise
            except Exception as exc:
                error_code = type(exc).__name__
                raise
            finally:
                await session.close()
                if outcome != "success":
                    # A serve that did not reach its done frame: the
                    # generator was closed (peer gone, connector stopping)
                    # or failed. Named with how far it got, so a puller's
                    # silence can be matched to the server's side.
                    logger.warning(
                        "fleet sync serve %s scope %r: ended early (%s%s) "
                        "after %d transaction(s), %d frame(s)",
                        peer_pub[:12], scope, outcome,
                        f" {error_code}" if error_code else "",
                        stats.get("transactions", 0), count,
                    )
                recorder = self.config.telemetry_recorder
                if record_here and recorder is not None and not deferred_after_done:
                    duration_ms = max(
                        0,
                        (time.monotonic_ns() - started_monotonic_ns) // 1_000_000,
                    )
                    # Telemetry must never fail a transfer, but it must not
                    # fail SILENTLY either. A suppress here hid a total
                    # recording outage for five hours on home (2026-09-09
                    # 18:40Z onward, auto-0905-002201): every write was
                    # rejected as undeclared-field and the operator's only
                    # signal was a frozen chart, while sync itself was
                    # healthy. Rate-limited so a persistent failure cannot
                    # become the log.
                    try:
                        await asyncio.to_thread(
                            recorder,
                            peer_pub,
                            channel=telemetry_channel,
                            direction="serve",
                            mode=telemetry_mode,
                            outcome=outcome,
                            started_at_ns=started_at_ns,
                            duration_ms=duration_ms,
                            error_code=error_code,
                            scope=scope,
                            **stats,
                        )
                    except Exception as exc:
                        _log_telemetry_failure("serve", scope, exc)

        return self._observed(response(), telemetry_channel)

    def _spawn_after_serve(self, *, store, scope, epoch, peer_pub, telemetry,
                           started_monotonic_ns) -> None:
        """Run the post-serve work (telemetry write, served-ack prune) off
        the response generator, so the done frame is never held back."""
        loop = asyncio.get_running_loop()
        task = loop.create_task(self._after_serve(
            store=store, scope=scope, epoch=epoch, peer_pub=peer_pub,
            telemetry=telemetry, started_monotonic_ns=started_monotonic_ns,
        ))
        self._after_serve_tasks.add(task)
        task.add_done_callback(self._after_serve_tasks.discard)

    def _org_ack_holders(
        self, store, channel: "OrgFleetAuthenticator", scope_path: Path,
        state_epoch: str, *, now_ns: int | None = None,
    ) -> list[str]:
        """The machines whose acknowledgement an org store waits for before
        retiring rows (ruling on auto-coea3): every machine with a COMPLETED
        pull recorded under the org key -- own fleet not special-cased --
        except one whose persona is outside the newest adopted member set
        (it cannot pull again; retire now) and one absent longer than
        ORG_PRUNE_ABSENCE_S (its row stays as its watermark). A machine
        with no completed pull holds nothing. A persona is known from the
        peer's admitted hello or its verified reachability row; unknown
        counts as a member within the absence bound."""
        from tools.network.fleet_org_reachability import read_rows, verify_row

        now_ns = time.time_ns() if now_ns is None else now_ns
        absence_ns = int(ORG_PRUNE_ABSENCE_S * 1e9)
        personas: dict[str, str] = {}
        for key, payload in read_rows(scope_path).items():
            verified = verify_row(key, payload, org=channel.org)
            if verified is not None:
                personas[key] = verified[0]
        holders: list[str] = []
        for machine, ack, updated_at_ns in store.peer_ack_rows(state_epoch):
            if machine == self.authenticator.machine_pub or ack is None:
                continue
            admitted = channel.admitted(machine)
            persona = admitted.persona_pub if admitted is not None else personas.get(machine)
            if persona is not None and channel.is_member(persona) is False:
                continue
            if now_ns - updated_at_ns > absence_ns:
                continue
            holders.append(machine)
        return sorted(holders)

    async def _after_serve(self, *, store, scope, epoch, peer_pub, telemetry,
                           started_monotonic_ns) -> None:
        recorder = self.config.telemetry_recorder
        if telemetry is not None and recorder is not None:
            duration_ms = max(
                0, (time.monotonic_ns() - started_monotonic_ns) // 1_000_000,
            )
            try:
                await asyncio.to_thread(
                    recorder, peer_pub, duration_ms=duration_ms, **telemetry,
                )
            except Exception as exc:
                _log_telemetry_failure("after-serve", scope, exc)
        # Retire transaction rows every active peer has acknowledged.
        # Best-effort maintenance: a failure is logged, never raised. A
        # solo roster prunes nothing (acknowledged_journal_floor returns
        # None for an empty peer list). Rate-limited per scope: the prune
        # takes the store's write lock for up to its budget, and a peer
        # polling every second re-armed it after every serve (home's
        # autonomy store write-locked continuously, 2026-09-07 04:42Z).
        try:
            loop_now = asyncio.get_running_loop().time()
            last = self._last_prune_at.get(scope, 0.0)
            if loop_now - last < PRUNE_MIN_INTERVAL_S:
                return
            self._last_prune_at[scope] = loop_now
            active = {} if self._org_only else resolve(
                self._roster_snapshot,
                anchor_root_pub=self.config.personal_root_pub,
            )
            others = sorted(
                pub for pub in active
                if pub != self.authenticator.machine_pub
            )
            channel = self._org_channels().get(scope) if scope != "personal" else None
            if channel is not None:
                # An org scope is also pulled by co-members' machines, which
                # no personal roster names: the acknowledgement set is the
                # machines with a completed pull under the org key, minus
                # removed personas and the long absent (_org_ack_holders).
                others = await asyncio.to_thread(
                    self._org_ack_holders, store, channel,
                    self._scope_paths()[scope], epoch,
                )
            started = time.monotonic()
            journal_rows, transaction_rows = await asyncio.to_thread(
                store.prune_acknowledged, others, epoch
            )
            took = time.monotonic() - started
            if transaction_rows or took >= SLOW_SERVE_PHASE_S:
                logger.warning(
                    "fleet sync scope %r: served-ack prune retired %d "
                    "transaction row(s) in %.1fs", scope, transaction_rows, took,
                )
        except Exception:
            logger.warning("fleet sync journal prune failed", exc_info=True)

    def _blob_response(
        self, message: bytes, peer_pub: str, telemetry_channel: str = "direct",
        *, authorize: Callable[[str], None] | None = None,
        admitted_org: str | None = None,
    ):
        """Serve requested attachment objects in bounded chunk frames.

        ``telemetry_channel`` was read here without being a parameter after
        the stream observer landed (NameError on every blob request, so no
        attachment ever crossed a fleet: test_end_to_end_attachment_crosses_
        the_fleet, found 2026-09-07)."""
        from tools.network.fleet_sync.blob_transport import (
            decode_blob_request,
            iter_blob_frames,
        )

        digests = decode_blob_request(message)
        if authorize is None:
            authorize = self.authenticator.authorize
        # Digests are self-certifying, so every synchronized scope's store
        # and attachment rows are legitimate candidates regardless of which
        # scope's backlog asked -- for a personal-admitted peer. An
        # org-admitted peer is answered from that organization's scope only.
        db_paths = self._blob_paths(admitted_org)
        may_have = None
        if self._projection_for(False, admitted_org, peer_pub) is Projection.MEMBER:
            from tools.network.fleet_sync.blob_transport import member_may_have

            may_have = member_may_have

        async def response():
            frames = iter_blob_frames(db_paths, digests, may_have=may_have)
            while True:
                authorize(peer_pub)
                frame = await asyncio.to_thread(next, frames, None)
                if frame is None:
                    return
                yield frame

        return self._observed(response(), telemetry_channel)

    def _follow_blob_response(self, message: bytes):
        """A blob request on a follow admission (design of record
        graph://5f2f5a49-00d §10.3): attachment metadata crosses, blob bodies
        do not in v1, so this returns an empty response — one blob.done frame
        reporting every requested digest missing and no chunk served. No store
        is opened and no path is authorized: a follower cannot reach a body."""
        from tools.network.fleet_sync.blob_transport import (
            decode_blob_request,
            done_frame,
        )

        digests = decode_blob_request(message)

        async def response():
            yield done_frame([], list(digests))

        return response()

    def _observed(self, stream, telemetry_channel: str):
        """Wrap a direct-path serve stream with the stream observer, if any.
        Relay serves count themselves in the connector runtime; wrapping
        them too would double-count."""
        observer = self.stream_observer
        if observer is None or telemetry_channel != "direct":
            return stream
        return _observe_stream(stream, observer)

    async def _drain_attachment_backlog(
        self, machine_pub: str, addresses: Sequence[str],
        scope: str = "personal", *, authenticator=None,
        relay_slot: "tuple[str, str] | None" = None, relay_connector=None,
    ) -> None:
        """Fetch files whose rows have arrived, after the pull that brought
        them, over the road that pull took: the relay slot when one is given,
        else the first address that answers. ``authenticator`` is the one the
        pull connected with (the org channel for a co-member's machine);
        default the personal one.

        Smallest first, one after the other, one fetch for a scope at a time.
        The relay is everybody's, and texts share it: over it a round is
        bounded, and a file above the bound waits for a direct road. A file
        the peer doesn't have, or that breaks off, waits longer each time and
        never holds up another (``_AttachmentWaits``)."""
        if authenticator is None:
            authenticator = self.authenticator
        from tools.network.fleet_sync.blob_transport import (
            BlobReceiver,
            encode_blob_request,
        )

        if scope in self._fetching_files:
            return
        self._fetching_files.add(scope)
        channel = receiver = None
        try:
            scope_store = await asyncio.to_thread(self._store_for, scope)
            entries = await asyncio.to_thread(scope_store.attachment_backlog)
            waits = self._file_waits.setdefault((machine_pub, scope), _AttachmentWaits())
            digests = waits.choose(entries, over_relay=relay_slot is not None)
            if not digests:
                return
            opened = await open_peer_channel(
                machine_pub, addresses, authenticator=authenticator,
                timeout=self.config.connect_timeout,
                relay_slot=relay_slot, relay_connector=relay_connector,
            )
            channel = opened.channel
            if channel is None:
                raise opened.last_error or FleetSyncPeerUnreachable(
                    "no address of the peer to fetch files from")
            store = await asyncio.to_thread(scope_store.blob_store_root)
            receiver = BlobReceiver(store)
            broke_off = None
            try:
                await channel.send_message(encode_blob_request(digests))
                # Blob serves have no build phase; the inter-frame bound
                # covers both positions.
                async for frame, _final in bounded_stream_frames(
                    channel,
                    first_allowance_s=self.config.pull_stream_silence_limit_s,
                    silence_limit_s=self.config.pull_stream_silence_limit_s,
                ):
                    authenticator.authorize(machine_pub)
                    await asyncio.to_thread(receiver.feed, frame)
                    if receiver.done:
                        break
                if not receiver.done:
                    raise FleetSyncProtocolError(
                        "blob stream ended without terminal frame"
                    )
            except Exception as exc:
                broke_off = exc
            # What arrived whole is kept, also when the stream broke off.
            cleared, arrived = 0, set()
            for digest in receiver.adopted:
                rows = [e for e in entries if e.digest == digest]
                landed = await asyncio.to_thread(scope_store.drain_attachments, rows)
                cleared += landed
                if landed == len(rows):
                    arrived.add(digest)
            tried = digests
            if broke_off is not None:
                # The peer sends in the order asked and passes over what it
                # lacks: tried are those up to the one it broke off in.
                last = digests.index(receiver.begun) if receiver.begun in digests else -1
                tried = digests[:last + (1 if receiver.begun not in receiver.adopted else 2)]
                tried = tried or digests[:1]
            failed = [d for d in tried if d not in receiver.adopted]
            # One whose row still doesn't take it isn't fetched every round.
            waits.note(arrived, failed + [d for d in receiver.adopted if d not in arrived])
            logger.info(
                "fleet attachment drain: %d adopted, %d cleared, %d missing, "
                "%d more waiting%s",
                len(receiver.adopted), cleared, len(receiver.missing),
                len({e.digest for e in entries}) - len(arrived),
                " (over the relay)" if relay_slot is not None else "",
            )
            if broke_off is not None:
                raise broke_off
        finally:
            self._fetching_files.discard(scope)
            try:
                if receiver is not None:
                    receiver.close()
            finally:
                if channel is not None:
                    with contextlib.suppress(Exception):
                        await channel.close()

    def _peer_relay_locators(self) -> "dict | None":
        """Peers with a verified serving-slot locator, or None.

        ``None`` means NO LOCATOR SOURCE WAS CONSULTED -- there is no provider
        configured, or the provider failed. An empty dict means a source was
        consulted and no peer has a locator. Those are different facts and
        collapsing them is what lets a record assert an absence nobody
        observed; see :meth:`_record_discovery_unavailable`. Found by
        auto-0831-221227 validating auto-e38g4, and it is the same defect
        class they withheld ``relay_absent`` to avoid in the first place.

        Never raises: a discovery source that fails must not stop the round.
        It reports that it saw nothing, not that there was nothing to see.
        """
        provider = self.config.peer_relay_locators
        if provider is None:
            return None
        try:
            locators = provider()
        except Exception:
            return None
        return None if locators is None else dict(locators)

    def _resolve_peers(self, active, addresses, now: float, locators=None) -> list:
        """Which rostered peers to attempt this round, and record the rest.

        THE ONE PLACE peer selection happens, so the authority rules are
        stated once (contract sections 1 and 10):

        * The ROSTER decides who is a peer. ``active`` is already resolved
          against the personal root, so a machine that authenticates but is
          absent from it is never selected — reachability alone never admits.
        * Reachability decides only WHERE. A rostered peer with no address is
          a discovery miss, not a non-peer: it is recorded and retried, never
          silently dropped and never permanently abandoned.
        * Nothing invitation-derived participates. Addresses arrive from
          verified reachability only, so an obsolete invitation cannot be
          selected and cannot resurrect as a fallback.

        Before this, an unaddressable peer simply fell out of a comprehension:
        membership said to sync with it, nothing could say where it was, and
        no surface carried either fact — the deleted `route is None -> return`
        give-up in a newer, quieter shape.
        """
        # None and {} mean different things here: nothing was consulted, versus
        # a source answered and no peer has a locator. Only the second earns
        # `relay_absent` on the record below.
        consulted = locators is not None
        locators = locators or {}
        peers = [pub for pub in sorted(active)
                 if pub != self.authenticator.machine_pub]
        for machine_pub in peers:
            if not addresses.get(machine_pub) and not locators.get(machine_pub):
                self._record_discovery_unavailable(
                    machine_pub, now, relay_absent=consulted,
                )
        for machine_pub in list(self._discovery_unavailable):
            if (addresses.get(machine_pub) or locators.get(machine_pub)
                    or machine_pub not in active):
                # Discovered, or no longer a peer. Either way it stops being a
                # miss, and the next real failure starts from a clean envelope
                # instead of inheriting this one.
                self._discovery_unavailable.pop(machine_pub, None)
                self._failures.pop(machine_pub, None)
                self._next_attempt.pop(machine_pub, None)
        return [
            machine_pub for machine_pub in peers
            if (addresses.get(machine_pub) or locators.get(machine_pub))
            and now >= self._next_attempt.get(machine_pub, 0.0)
        ]

    def _rank_round(self, scope: str, eligible: Sequence[str],
                    last_success_ns: Mapping[str, int]) -> list[str]:
        """This round's pull targets among *eligible* for *scope*: rank_peers
        over each peer's last contact, the newer of its last success and its
        last sync attempt (auto-o7dh8: a peer that fails goes to the back of
        the line like one that succeeded)."""
        return rank_peers(
            eligible,
            last_contact_weights(last_success_ns, self._last_attempt_ns.get(scope, {})),
            limit=self.config.max_concurrent_pulls, rng=self._rng,
        )

    def _backoff_delay(self, failures: int) -> float:
        """The one retry envelope this scheduler has: exponential from
        ``min_backoff``, saturating at ``max_backoff``. Shared by the peer's
        next attempt and by the relay hold so the two cannot drift apart."""
        return min(
            self.config.max_backoff,
            self.config.min_backoff * (2 ** min(max(failures, 1) - 1, 16)),
        )

    async def _relay_fallback(self, machine_pub: str, scope: str, direct_error,
                              org_channel: "OrgFleetAuthenticator | None" = None,
                              *, job: "Mapping | None" = None,
                              on_progress=None):
        """Delegate one scope pull to the relay after direct is exhausted.

        *job* names a different body for the same operation (a shared-folder
        object: ask a holder and/or fetch it, tools/network/fleet_transfer);
        *on_progress* receives the job's progress while it runs. Hold, peer
        controller and operation id are the scope pull's, unchanged.

        Returns the connector's outcome mapping, or None when the relay is not
        available or declined — in which case the caller raises the direct
        error it already has, so a peer with no relay path fails exactly as it
        does today.

        WHY DELEGATION RATHER THAN A DIAL HERE. `fleet_relay_connect` needs
        `connector.fleet_streams`, and that adapter lives in the CONNECTOR
        process; this scheduler instance is the DASHBOARD's. Measured on sjc-2
        2026-09-10: the dashboard logs "fleet sync pull", the connector logs
        "PULL REQUEST from". Dialling from here would be dialling from the
        wrong process.

        ONE CONTROLLER IS PRESERVED, which is the property that matters. This
        side still decides which peer and mints the operation id; the
        connector is told and never selects. Its own `peer_addresses` stays
        empty, so there is no second peer selector and no second opener for
        the same peer — the promise auto-ieh3l made to auto-fh2nv holds.

        The three carrier failures map through fleet_peer_path so a refusal,
        a reset and a transport fault produce different decisions rather than
        collapsing into "it failed".
        """
        delegate = self.config.relay_pull
        if delegate is None:
            return None
        from tools.network import fleet_peer_path as fpp

        now = asyncio.get_running_loop().time()
        hold = self._relay_hold.get(machine_pub)
        if hold is not None:
            held_decision, until = hold
            if now < until:
                # THE DECISION IS ACTED ON, not merely logged. A stand_down
                # means another attempt holds this peer: delegating now would
                # create the second concurrent open this bead promised never to
                # create. A stop means the peer or the protocol said do not
                # come back. Either way the relay is not tried again until the
                # envelope expires, while direct keeps being tried every round.
                logger.info(
                    "fleet sync peer %s scope %r: relay held off (%s) for "
                    "another %.1fs; direct error was %r",
                    machine_pub[:12], scope, held_decision, until - now,
                    direct_error,
                )
                return None
            self._relay_hold.pop(machine_pub, None)
        controller = self._peer_paths.get(machine_pub)
        if controller is None:
            controller = fpp.PeerPathController(
                authority_domain=org_channel.org if org_channel is not None else "personal",
                peer_machine_pub=machine_pub,
            )
            self._peer_paths[machine_pub] = controller
        operation_id = new_session_id()
        # An org co-member is reached through THAT org's connector (its
        # tunnel is on the org's relay), at the slot the relay listed for
        # it; a personal peer through the personal connector as before.
        delegate_kwargs: dict = {}
        if org_channel is not None:
            delegate_kwargs["org"] = scope
            slot = self._org_relay_locators.get(scope, {}).get(machine_pub) \
                or self._org_host_locators.get(scope, {}).get(machine_pub)
            if slot is not None:
                delegate_kwargs["slot"] = slot
        if job is not None:
            delegate_kwargs["job"] = dict(job)
            if on_progress is not None:
                delegate_kwargs["on_progress"] = on_progress
        try:
            outcome = await delegate(
                peer_machine_pub=machine_pub,
                scope=scope,
                operation_id=operation_id,
                **delegate_kwargs,
            )
        except Exception as exc:
            decision = self._relay_decision(controller, exc)
            if decision in (fpp.STAND_DOWN, fpp.STOP):
                # Measured from NOW, not from the pre-delegation `now`: a
                # delegated pull can poll for minutes, so an envelope anchored
                # before it started would already have expired and the hold
                # would silently do nothing.
                self._relay_hold[machine_pub] = (
                    decision,
                    asyncio.get_running_loop().time() + self._backoff_delay(
                        self._failures.get(machine_pub, 0) + 1
                    ),
                )
            logger.warning(
                "fleet sync peer %s scope %r: relay fallback %s after direct "
                "failed (%s: %s); direct error was %r",
                machine_pub[:12], scope, decision,
                type(exc).__name__, exc, direct_error,
            )
            return None
        self._relay_hold.pop(machine_pub, None)
        if not isinstance(outcome, Mapping):
            return None
        if outcome.get("outcome") == "running":
            self._left_running[scope] = (delegate_kwargs.get("org", "personal"), outcome["operation_id"])
        return dict(outcome)

    @staticmethod
    def _relay_decision(controller, exc) -> str:
        """Map one carrier failure onto the controller's decision.

        Kept separate from the transport so the mapping is exercised without a
        relay: the three types auto-fh2nv raises are deliberately distinct and
        collapsing them turns losing a race into a retry storm.
        """
        reason = getattr(exc, "reason", None)
        if reason is not None:
            return controller.open_refused(str(reason))
        pair_id = getattr(exc, "pair_id", None)
        code = getattr(exc, "code", None)
        if pair_id is not None and code is not None:
            # ADOPT THE PAIR BEFORE FENCING ON IT. The pair is opened in the
            # CONNECTOR process, so this controller never saw `opened()` and
            # holds no pair id; `reset` would answer IGNORE for every code and
            # the stop/retry distinction could never fire from here at all.
            # Adoption is sound because the operation id is the fence: this
            # failure was read back under the id this controller minted for
            # this peer moments ago, so the pair the connector reports for it
            # is ours by construction. Found by auto-0909-161758 reviewing
            # auto-ew9wf.
            controller.opened(str(pair_id))
            return controller.reset(str(pair_id), int(code))
        return controller.transport_failed()

    def _record_discovery_unavailable(self, machine_pub: str, now: float, *,
                                      relay_absent: bool = False) -> None:
        """Record that a rostered peer could not be addressed, and when we
        will look again (auto-ieh3l, contract section 7).

        The property the old permanent exit existed to preserve — that a dead
        puller stays distinguishable from a quietly working one — is preserved
        by THIS RECORD, not by giving up. So it carries what was missing
        (direct addresses, a relay locator, or both), when we last looked, and
        when we look next.

        Backoff reuses the scheduler's own min/max envelope rather than a new
        one: the contract's recommended 0.5-to-30s ladder is marked
        [UNAPPROVED] pending the design checkpoint, and inventing numbers here
        is exactly the unapproved policy it warns against. The existing
        envelope is already operator-configured and already governs every
        other peer failure.
        """
        state = self._discovery_unavailable.get(machine_pub)
        misses = (state or {}).get("misses", 0) + 1
        delay = min(
            self.config.max_backoff,
            self.config.min_backoff * (2 ** min(misses - 1, 16)),
        )
        next_attempt = now + delay
        self._next_attempt[machine_pub] = next_attempt
        self._discovery_unavailable[machine_pub] = {
            "reason": "discovery_unavailable",
            "misses": misses,
            # Wall clock of the FIRST miss in this envelope, so a status
            # surface can say "not discoverable since <time>"; the other
            # times here are the scheduler's monotonic clock.
            "since": (state or {}).get("since") or time.time(),
            "last_attempt": now,
            "next_attempt": next_attempt,
            # Only what this code actually observed.
            #
            # `relay_absent` was withheld until a locator could actually be
            # looked up and found missing: writing True before that would have
            # read as an observation while being a placeholder, which is the
            # precise defect class this record exists to avoid. auto-e38g4
            # fills the descriptor's relay locator, so the caller consults a
            # real locator map and passes what it saw. A caller that consulted
            # no locator source still asserts nothing.
            "direct_absent": True,
            **({"relay_absent": True} if relay_absent else {}),
        }
        if misses == 1 or misses % 20 == 0:
            # Once when it starts, then rarely. A peer that is simply not
            # published yet must not become the log.
            logger.warning(
                "fleet sync peer %s: discovery_unavailable — rostered but no "
                "direct address and no relay locator; retrying in %.1fs "
                "(miss %d). Membership is unaffected; this is WHERE, not WHO.",
                machine_pub[:12], delay, misses,
            )

    def discovery_unavailable(self) -> dict:
        """Peers the roster names that nothing can currently address.

        Read by status surfaces so "no peers to sync with" and "peers I cannot
        find" stop looking the same. Empty is the healthy answer.
        """
        return {pub: dict(state)
                for pub, state in self._discovery_unavailable.items()}


    async def _run(self) -> None:
        while not self._stopping.is_set():
            if self._org_only:
                active, addresses = {}, {}
            else:
                active = resolve(self._roster_snapshot,
                                 anchor_root_pub=self.config.personal_root_pub)
                addresses = self.config.peer_addresses()
            now = asyncio.get_running_loop().time()
            eligible = self._resolve_peers(
                active, addresses, now, self._peer_relay_locators(),
            )
            selected = eligible
            if eligible:
                try:
                    weights = await asyncio.to_thread(
                        self.store.peer_last_success
                    )
                except Exception:
                    weights = {}
                selected = self._rank_round("personal", eligible, weights)
                self._last_round_selection = tuple(selected)
            if selected:
                # Try the address that last carried a successful sync with
                # each peer first (auto-fpjdr). One telemetry read per round,
                # off the event loop and shared by every peer in it, rather
                # than a blocking read inside the gather. A failed read
                # yields no rows, which leaves the existing order intact.
                # Nothing to order unless some selected peer has a choice
                # to make, so skip the store read entirely in that case.
                # The helper already returns early for a single candidate;
                # this keeps the round from paying for the read at all.
                hint_rows: object = ()
                if any(
                    len(addresses.get(machine_pub, ())) > 1
                    for machine_pub in selected
                ):
                    try:
                        hint_rows = await asyncio.to_thread(
                            fleet_sync_telemetry.read_channel_rows
                        )
                    except Exception:
                        hint_rows = ()
                await asyncio.gather(
                    *(self._sync_peer(
                        machine_pub,
                        tuple(order_candidates(
                            machine_pub,
                            addresses.get(machine_pub, ()),
                            read_rows=lambda **_: hint_rows,
                        )),
                    ) for machine_pub in selected),
                    return_exceptions=True,
                )
            # Fleet-first (graph://c2baad48-0a3 §3): the machine's own
            # roster is pulled above, then co-members' machines, so a fleet
            # converges internally before it presents one face outward.
            try:
                await self._sync_org_peers(set(active), now)
            except Exception:
                logger.warning("org peers: round failed", exc_info=True)
            # Followed-org mirrors (design of record graph://5f2f5a49-00d
            # §10.4): each pulls another org's public surface over its own
            # credential-free org:follow link. Independent of the fleet and org
            # paths above; a follow failure never stops them.
            try:
                await self._sync_follow_scopes(now)
            except Exception:
                logger.warning("follow: round failed", exc_info=True)
            # End of the round: seal this machine's write floor on every scope store
            # and, where the whole persona fleet has a known position, the
            # persona write floor (auto-mmwgu). Needs no peer: the promise is about
            # this machine's own future writes.
            try:
                await asyncio.to_thread(self._seal_write_floors, set(active))
            except Exception:
                logger.warning("fleet sync: sealing write floors failed", exc_info=True)
            try:
                await asyncio.wait_for(
                    self._stopping.wait(), timeout=self.config.poll_interval
                )
            except asyncio.TimeoutError:
                pass

    def _seal_write_floors(self, roster_machines: set[str]) -> None:
        """One machine write floor per scope store, then the persona write floor per org
        scope that has a channel. Blocking; run in a worker thread."""
        channels = self._org_channels()
        followed = self._followed_scopes()
        for scope in sorted(self._scope_paths()):
            if scope in followed:
                # A followed mirror is filled only by its org:follow pull
                # (_sync_follow_scope): this machine writes nothing into it,
                # so it has no write floor to seal and no org channel to
                # miss. Skipped silently, not warned about every round.
                continue
            try:
                store = self._store_for(scope)
            except Exception:
                logger.warning("fleet sync: no store for scope %r at write floor time", scope, exc_info=True)
                continue
            writer = self._scope_writer_key(scope)
            # Who signs this scope's machine write floor, and whether a
            # certificate travels with it:
            #  - a scope writer key (the host service): sign with it, no cert;
            #    this machine is known in the scope's store by that key.
            #  - else, for an organization scope, this computer's OWN machine
            #    key, which is the store's origin, so the floor is signer==origin
            #    and carries no certificate.
            #  - else (the personal scope, or no own key): machine_key and the
            #    delegation certificate.
            if writer is not None:
                signer, floor_cert = writer, None
            elif scope != "personal" and self.config.own_machine_key is not None:
                signer, floor_cert = self.config.own_machine_key, None
            else:
                signer, floor_cert = self.config.machine_key, self.config.delegation_cert
            scope_roster = roster_machines
            if writer is not None:
                scope_roster = ({m for m in roster_machines if m != self.authenticator.machine_pub}
                                | {writer.public_hex})
            floor = store.seal_machine_write_floor(signer, time.time_ns(), cert=floor_cert)
            if floor is None:
                logger.warning(
                    "fleet sync scope %r: write floor paused, the clock is behind the "
                    "write floor", scope,
                )
                continue
            if scope == "personal":
                continue
            channel = channels.get(scope)
            if channel is None:
                # No silent exit (auto-mmwgu observability), and no guessed
                # cause: the line names which part of the channel this
                # process lacks, read from the installed state.
                self._log_seal_decline(scope, self._org_channel_absence(scope))
                continue
            # The persona cert names the org channel's key as its leaf, so
            # that key signs the persona write floor (the sync process key may be a
            # different delegate).
            sealed = store.seal_persona_write_floor(
                signer=channel.machine_key, persona_cert=channel.persona_cert,
                org=channel.org, roster_machines=scope_roster,
            )
            if sealed is not None:
                logger.info(
                    "fleet sync scope %r: persona write floor sealed at %d over %d machine(s)",
                    scope, int(sealed["write_floor_ns"]), len(sealed["machines"]),
                )
                self._frontier_changed(scope)
                continue
            reason = store.persona_seal_blocker(
                persona=str(channel.persona_cert.subject.id),
                roster_machines=scope_roster,
            )
            gap_ns = store.persona_seal_gap_ns(scope_roster) if reason else None
            self._log_seal_decline(scope, reason or "unknown", gap_ns=gap_ns)

    def _log_seal_decline(self, scope: str, reason: str, *, gap_ns: int | None = None) -> None:
        """One persona write floor decline line per scope at WARNING when it
        means something, DEBUG otherwise (auto-mmwgu, reopened 2026-09-28:
        4,569 identical WARNING lines a day on Home said nothing).

        The settled case (every roster machine has a position, none moved
        since the last seal) is the normal state of a quiet fleet and logs
        at DEBUG. It is a fault when the floor has fallen more than
        PERSONA_FLOOR_BEHIND_S behind the newest position this store holds
        (``gap_ns``, a difference of two positions in the write stream, as
        fleet_sync_report.compare_frontiers measures between machines; never
        the floor's age against a clock, which on a quiet scope grows while
        nothing is wrong): then a roster machine's position stopped moving
        here while others kept writing, nothing the persona wrote since is
        claimable by this member, and the line (naming that machine) is a
        WARNING. Any other reason is a WARNING when it first appears or
        changes, and again at most every SEAL_DECLINE_REPEAT_S; in between it
        is DEBUG."""
        from tools.network.fleet_sync import write_floors

        log = getattr(self, "_seal_decline_log", None)
        if log is None:
            log = self._seal_decline_log = {}
        now = time.monotonic()
        kind = re.sub(r"\d+", "#", reason)
        behind = False
        if write_floors.persona_seal_settled(reason):
            behind = gap_ns is not None and gap_ns / 1e9 > PERSONA_FLOOR_BEHIND_S
            if not behind:
                logger.debug("fleet sync scope %r: persona write floor settled: %s", scope, reason)
                return
            kind = "behind:" + kind
        last = log.get(scope)
        if last is not None and last[0] == kind and now - last[1] < SEAL_DECLINE_REPEAT_S:
            logger.debug("fleet sync scope %r: persona write floor NOT sealed (repeat): %s", scope, reason)
            return
        log[scope] = (kind, now)
        logger.warning(
            "fleet sync scope %r: persona write floor NOT sealed%s: %s",
            scope, " (held floor is behind the newest position here)" if behind else "", reason,
        )

    def _frontier_changed(self, scope: str) -> None:
        """A persona write floor of *scope* moved here: tell whoever
        advertises this member's frontier (config.frontier_changed)."""
        callback = self.config.frontier_changed
        if callback is None or scope == "personal":
            return
        try:
            callback(scope)
        except Exception:
            logger.warning("fleet sync scope %r: frontier-changed callback failed",
                           scope, exc_info=True)

    def _org_channel_absence(self, scope: str) -> str:
        """Why this process holds no org channel for *scope*, read from the
        installed state (config.org_channel_report), never inferred. An
        org channel is a fleet:sync certificate paired with the org serving
        key it names; either part can be the one missing."""
        base = "this process holds no org sync channel: "
        held = None
        provider = self.config.org_channel_report
        if provider is not None:
            try:
                held = dict(provider()).get(scope)
            except Exception:
                logger.warning("fleet sync: org channel report failed", exc_info=True)
        if not isinstance(held, Mapping):
            return base + (
                "neither a fleet:sync certificate nor an org serving key is "
                "installed for this scope"
            )
        cert, key = held.get("certificate"), bool(held.get("key_held"))
        if cert and not key:
            return base + (
                "the fleet:sync certificate is installed but the org serving "
                "key is not held"
            )
        if key and not cert:
            return base + (
                "the org serving key is held but no fleet:sync certificate is "
                "installed"
            )
        if cert and key:
            return base + (
                "certificate and serving key are both held but the channel "
                "was not built"
            )
        return base + (
            "neither a fleet:sync certificate nor an org serving key is "
            "installed for this scope"
        )

    def _followed_scopes(self) -> set[str]:
        """The scope slugs whose local database is a followed mirror
        (``orgs.type='followed'``). These sync ONLY over their org:follow link
        (``_sync_follow_scope``), never through the personal roster or an org
        hello. Resolved fresh each round so a newly materialized mirror joins
        without a restart; a store that cannot be read is treated as not
        followed (it is then pulled the ordinary way, which merely fails)."""
        from tools.graph.db import is_followed_org

        followed: set[str] = set()
        for scope in self._scope_paths():
            if scope == "personal":
                continue
            try:
                if is_followed_org(scope):
                    followed.add(scope)
            except Exception:
                continue
        return followed

    async def _sync_org_peers(self, own_fleet: set[str], now: float) -> None:
        """One round's outward pulls: for every org scope with an org
        channel, a bounded stalest-first selection of co-member machines
        that are NOT in the personal roster, each pulling that scope only,
        through the org hello."""
        channels = self._org_channels()
        if not channels:
            return
        await asyncio.to_thread(self._publish_org_reachability)
        by_scope = await asyncio.to_thread(self._org_peer_candidates, channels)
        paths = self._scope_paths()
        jobs: list[tuple[str, str, tuple[str, ...], "OrgFleetAuthenticator"]] = []
        for scope, peers in by_scope.items():
            channel = channels.get(scope)
            if channel is None or scope not in paths or scope == "personal":
                continue
            relay_locators = self._org_relay_locators.get(scope, {})
            eligible = [
                machine_pub for machine_pub in sorted(peers)
                if machine_pub not in (self.authenticator.machine_pub, channel.machine_pub)
                and machine_pub not in own_fleet
                and (peers.get(machine_pub) or machine_pub in relay_locators)
                and now >= self._next_attempt.get(machine_pub, 0.0)
            ]
            if not eligible:
                continue
            try:
                store = await asyncio.to_thread(self._store_for, scope)
                weights = await asyncio.to_thread(store.peer_last_success)
            except Exception:
                weights = {}
            selected = self._rank_round(scope, eligible, weights)
            jobs.extend(
                (scope, machine_pub, tuple(peers[machine_pub]), channel)
                for machine_pub in selected
            )
        if jobs:
            await asyncio.gather(
                *(self._sync_scope(machine_pub, addresses, scope, org_channel=channel)
                  for scope, machine_pub, addresses, channel in jobs),
                return_exceptions=True,
            )

    # -- followed-org mirrors (design of record graph://5f2f5a49-00d §10.4) ---

    async def _sync_follow_scopes(self, now: float) -> None:
        """One round's follow pulls: for every enabled followed mirror, pull
        its public surface over its own org:follow link. Each is independent;
        one failing never stops the others, and a followed mirror is never
        pulled any other way.

        The round materializes the mirrors first: the connector's start-up
        call is the only other one, and a standalone node (no fleet runtime,
        no connector) never made it, so a stub minted by an early settings
        read stayed an untyped member scope forever (Windows signed-release
        node, 2026-09-27: no adoption line, is_followed_org False)."""
        try:
            await asyncio.to_thread(materialize_follow_scopes)
        except Exception:
            logger.warning("follow: mirror materialization failed", exc_info=True)
        followed = self._followed_scopes()
        self._follow_due = {s: v for s, v in self._follow_due.items() if s in followed}
        if not followed:
            return
        rows_by_slug = dict(_enabled_follow_rows())
        for scope in sorted(followed):
            row = rows_by_slug.get(scope)
            if row is None:
                # The mirror exists but its follow row is gone or disabled;
                # leave the mirror in place (readable) and pull nothing.
                # Followed again, it is new.
                self._follow_due.pop(scope, None)
                continue
            link = (row.get("rendezvous"), row.get("link_pub"))
            usual = self._follow_period(row)
            known, due, failures = self._follow_due.get(scope, (None, 0.0, 0))
            if known is None:
                due = await asyncio.to_thread(self._follow_due_after_start, scope, row, usual)
                self._follow_due[scope] = (link, due, 0)
            elif known != link:
                due, failures = 0.0, 0
            if self._follow_clock() < due:
                continue
            outcome = None
            try:
                outcome = await self._sync_follow_scope(scope, row)
            except Exception:
                logger.warning(
                    "follow: scope %r pull failed", scope, exc_info=True,
                )
            if outcome == "ok" and not self._live_guides and self._is_platform_follow(row):
                # Autonomy's live notes take the place of the packaged guides,
                # once: a later start looks for itself.
                from tools.graph import platform_guides

                self._live_guides = True
                await asyncio.to_thread(platform_guides.install_quietly)
            failures = 0 if outcome == "ok" else failures + 1
            self._follow_due[scope] = (
                link, self._follow_clock() + self._follow_pause(usual, failures), failures)

    #: The wall clock: the last try is remembered across a restart.
    _follow_clock = staticmethod(time.time)

    _live_guides = False

    @staticmethod
    def _is_platform_follow(row: Mapping) -> bool:
        from tools.graph.cross_org import _platform_follow

        return _platform_follow() == (row.get("org_uuid"), row.get("link_pub"))

    def _follow_period(self, row: Mapping) -> float:
        return (self.config.platform_follow_interval if self._is_platform_follow(row)
                else self.config.follow_interval)

    def _follow_pause(self, usual: float, failures: int) -> float:
        """Seconds until a followed organization is asked again."""
        if failures:
            usual = min(self.config.platform_follow_interval,
                        self.config.follow_retry * 2 ** min(failures - 1, 20))
        return usual * self._rng.uniform(0.75, 1.25)

    def _follow_due_after_start(self, scope: str, row: Mapping, usual: float) -> float:
        """When *scope* is asked for the first time in this process: at once,
        unless its mirror was already filled over this follow a while ago."""
        try:
            status = self._store_for(scope).follow_status() or {}
            at = float(status.get("at") or 0)
            added = datetime.fromisoformat(
                str(row.get("added_at") or "").replace("Z", "+00:00")).timestamp()
        except Exception:
            return 0.0
        if not added <= at <= self._follow_clock():
            return 0.0
        return at + self._follow_pause(usual, 0 if status.get("outcome") == "ok" else 1)

    async def _follow_channel(self, row: Mapping):
        """Open the org:follow channel for one follow row. The harness injects
        ``config.follow_connect``; the built-in dialer parses the rendezvous
        URL and dials with only the link's fragment key (no membership, no
        client credential — verify_link_server_hello is the whole auth)."""
        if self.config.follow_connect is not None:
            return await self.config.follow_connect(row)
        from tools.network.relaykit.viewer import ViewerChannel

        relay_url, token = _parse_follow_rendezvous(str(row.get("rendezvous") or ""))
        return await ViewerChannel.connect(
            relay_url, token,
            link_pub=str(row.get("link_pub") or ""),
            org=str(row.get("org_uuid") or ""),
            ping_timeout=None,
        )

    async def _sync_follow_scope(self, scope: str, row: Mapping) -> str:
        """Pull one followed org's public surface into its mirror.

        Opens the org:follow channel, sends the ``follow`` op carrying the
        mirror's single integer cursor for the org (under the org's genesis id),
        reads the reply with the same streamed pull loop org sync uses, and
        applies it through the shared sweep/delta apply path. The reply MUST
        open with the projection marker (``sweep.begin``/``pull.begin`` carrying
        ``projection: public``); a reply that does not is refused before any row
        is applied. On a completed bootstrap sweep the mirror is pruned by
        generation (mark-and-sweep). On a too-old refusal the follower resets
        and starts a full sweep; on a no-frontier refusal it backs off and
        retries next round. Returns a short outcome string.
        """
        store = await asyncio.to_thread(self._store_for, scope)
        outcome = await self._follow_attempt(scope, row, store, force_sweep=False)
        if outcome == "too_old":
            # The delta cursor predates retention: reset and full-sweep now, so
            # a demotion pruned past the tombstone is reconciled within one
            # round rather than waiting for the next (§10.2).
            await asyncio.to_thread(store.reset_follow_bootstrap)
            outcome = await self._follow_attempt(
                scope, row, store, force_sweep=True,
            )
        return outcome

    async def _record_follow_status(
        self, scope: str, store: "SQLiteFleetSyncStore | None" = None, **fields,
    ) -> None:
        # Persist into the mirror so `graph follow status` (a separate process)
        # can read it. Best effort: a status write must never fail a pull.
        if store is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(store.set_follow_status, dict(fields))
        recorder = self.config.follow_status_recorder
        if recorder is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(recorder, scope, dict(fields))

    async def _follow_attempt(
        self, scope: str, row: Mapping, store: "SQLiteFleetSyncStore",
        *, force_sweep: bool,
    ) -> str:
        cursor_row = None if force_sweep else await asyncio.to_thread(
            store.follow_cursor
        )
        bootstrap_incomplete = await asyncio.to_thread(store.bootstrap_in_progress)
        has_state = await asyncio.to_thread(store.has_state)
        watermarks: dict[str, int] | None = None
        if (
            cursor_row is not None
            and not bootstrap_incomplete
            and has_state
        ):
            # A completed prior pull: ask for the delta above F, presented as
            # the one watermark under the org's genesis id.
            genesis, cursor = cursor_row
            watermarks = {genesis: int(cursor)}
        # else: cursor 0 (no key) -> the server serves a full sweep.
        local_digest = await asyncio.to_thread(store.compatibility_digest)
        request = json.loads(encode_pull_request(
            "00" * 32, compat=local_digest, scope=scope,
            bootstrap=watermarks is None,
            watermarks=watermarks,
        ))
        try:
            channel = await self._follow_channel(row)
        except Exception as exc:
            await self._record_follow_status(
                scope, store, outcome="unreachable",
                error=f"{type(exc).__name__}: {exc}"[:200],
                at=time.time(),
            )
            logger.info("follow: %r rendezvous unreachable: %s", scope, exc)
            return "unreachable"
        received = [0]
        try:
            await channel.send_message(json.dumps(
                {"v": 1, "op": "follow", "request": request}
            ).encode())
            return await self._follow_receive(scope, store, channel, received)
        except _FollowRefusal as refusal:
            await self._record_follow_status(
                scope, store, outcome=refusal.kind, refusal=refusal.kind,
                at=time.time(),
                retry_after=time.time() + self.config.follow_retry,
            )
            return refusal.kind
        finally:
            with contextlib.suppress(Exception):
                await channel.close()
            # A follow has no peer machine to keep a row for; its bytes count
            # for its scope, as every other pull's do.
            if self.config.telemetry_recorder is not None and received[0]:
                from tools.network import fleet_sync_traffic
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(
                        fleet_sync_traffic.record_bytes, transport="relay",
                        direction="received", scope=scope, amount=received[0])

    async def _follow_receive(
        self, scope: str, store: "SQLiteFleetSyncStore", channel,
        received: list[int] | None = None,
    ) -> str:
        """Read and apply one follow reply. Raises :class:`_FollowRefusal` on a
        typed refusal; returns the outcome on a completed reply. *received*
        is a one-entry list the bytes of the reply are added to."""
        received = [0] if received is None else received
        digest = hashlib.sha256()
        message_count = 0
        opened_projected = False
        sweeping = False
        was_sweep = False
        learned_genesis: str | None = None
        frontier_F: int | None = None
        carried_source_ids: set[str] = set()
        not_public = 0
        pending: list[AuthoredMutation] = []
        header: tuple[str, str, int, int, bool] | None = None
        saw_done = False

        async def flush() -> None:
            nonlocal pending
            if not pending:
                return
            items = pending
            pending = []
            if was_sweep:
                for item in items:
                    if (
                        item.mutation.table == "sources"
                        and not item.mutation.tombstone
                    ):
                        carried_source_ids.add(str(item.mutation.address[0]))
            await asyncio.to_thread(store.apply_swept_page, items)

        async for message, stream_final in bounded_stream_frames(
            channel,
            first_allowance_s=self.config.pull_first_frame_allowance_s,
            silence_limit_s=self.config.pull_stream_silence_limit_s,
        ):
            received[0] += len(message)
            if message.startswith(_REFUSAL_MAGIC):
                kind = _follow_refusal_kind(message)
                if kind == "schema-refused":
                    raise FleetSyncSchemaMismatch(
                        "follow peer replicated schema differs"
                    )
                if kind == PULL_TOO_OLD_KIND:
                    raise _FollowRefusal("too_old")
                if kind == FOLLOW_NO_FRONTIER_KIND:
                    raise _FollowRefusal("no_frontier")
                raise FleetSyncProtocolError("unknown follow refusal frame")
            if message.startswith(_DONE_MAGIC):
                _epoch, expected_count, expected_digest, _through, _bc = (
                    decode_done(message)
                )
                if not stream_final:
                    raise FleetSyncProtocolError("follow summary is not final")
                await flush()
                if not opened_projected:
                    # A reply that never carried the projection marker is
                    # refused, having applied nothing (design §10.2).
                    raise FleetSyncProtocolError(
                        "follow reply did not open with the projection marker"
                    )
                if message_count != expected_count:
                    raise FleetSyncProtocolError("follow message count mismatch")
                if digest.hexdigest() != expected_digest:
                    raise FleetSyncProtocolError("follow stream digest mismatch")
                saw_done = True
                if not_public:
                    logger.warning(
                        "follow: %r sent %d row(s) that are not public; not kept",
                        scope, not_public)
                break
            if stream_final:
                raise FleetSyncProtocolError("follow mutation ended the stream")
            if message.startswith(_TRANSACTION_MAGIC):
                if not opened_projected:
                    raise FleetSyncProtocolError(
                        "follow reply served rows before the projection marker"
                    )
                await flush()
                header = decode_transaction_header(message)
                _digest_add(digest, message)
                continue
            if message.startswith(_OPERATION_MAGIC):
                if header is None or not opened_projected:
                    raise FleetSyncProtocolError(
                        "follow operation frame arrived before its header"
                    )
                operation, mutation = decode_operation_frame(message)
                # Every row the follower applies names the org's genesis id as
                # origin (the header carries it), never a machine or persona.
                if follower_accepts(mutation):
                    pending.append(AuthoredMutation(
                        header[0], header[1], operation, mutation,
                    ))
                else:
                    not_public += 1
                _digest_add(digest, message)
                message_count += 1
                continue
            if message.startswith(b"{"):
                control = _json_loose(message)
                kind = control.get("kind")
                if kind == "keepalive":
                    continue
                if kind == SWEEP_BEGIN_KIND:
                    if control.get("projection") != "public":
                        raise FleetSyncProtocolError(
                            "follow sweep did not carry projection=public"
                        )
                    source = control.get("source_machine_pub")
                    frontier = control.get("frontier")
                    if not isinstance(frontier, dict) or len(frontier) != 1:
                        raise FleetSyncProtocolError(
                            "follow sweep frontier is not one origin"
                        )
                    learned_genesis = next(iter(frontier))
                    frontier_F = int(frontier[learned_genesis])
                    # The channel's fragment key already authenticated the
                    # server; the sweep names the org by its genesis id, which
                    # is the one origin the follower stamps every row with.
                    await asyncio.to_thread(
                        store.record_sweep_begin, control, scope, str(source),
                    )
                    sweeping = True
                    was_sweep = True
                    opened_projected = True
                    continue
                if kind == PULL_BEGIN_KIND:
                    if control.get("projection") != "public":
                        raise FleetSyncProtocolError(
                            "follow delta did not carry projection=public"
                        )
                    frontier = control.get("frontier")
                    if not isinstance(frontier, dict) or len(frontier) != 1:
                        raise FleetSyncProtocolError(
                            "follow delta frontier is not one origin"
                        )
                    learned_genesis = next(iter(frontier))
                    frontier_F = int(frontier[learned_genesis])
                    opened_projected = True
                    continue
                if kind == SWEEP_END_KIND:
                    await flush()
                    header = None
                    sweeping = False
                    await asyncio.to_thread(store.record_sweep_delivered)
                    continue
                if kind == "transaction.empty":
                    # A transaction of which nothing survives; the follower's
                    # position is F (set at completion), so nothing to record.
                    await flush()
                    header = None
                    continue
                # write-floor / retired / origin-map frames never cross to a
                # follower (§10.2); anything else is a protocol error.
                raise FleetSyncProtocolError(
                    "unexpected control frame on a follow reply"
                )
            raise FleetSyncProtocolError("unknown follow stream frame")

        if not saw_done:
            raise FleetSyncProtocolError("follow stream ended without summary")

        if was_sweep:
            # sweep.end advanced SWEEPING->PULLING; the follow reply has no
            # delta half, so the pull half is complete now.
            completed = await asyncio.to_thread(store.record_bootstrap_complete)
            if completed and learned_genesis is not None:
                # Mark-and-sweep prune: everything the completed sweep did not
                # carry is stale and deleted; the mirror stays readable.
                pruned = await asyncio.to_thread(
                    store.prune_follow_generation, carried_source_ids,
                )
                logger.info(
                    "follow: %r sweep complete, %d public row(s) carried, "
                    "%d pruned", scope, len(carried_source_ids), pruned,
                )
        if learned_genesis is not None and frontier_F is not None:
            await asyncio.to_thread(
                store.set_follow_cursor, learned_genesis, int(frontier_F),
            )
        await self._record_follow_status(
            scope, store, outcome="ok", at=time.time(), projection="public",
        )
        return "ok"

    async def _sync_peer(self, machine_pub: str, addresses: Sequence[str]) -> None:
        """Pull every synchronized scope from one peer, personal first.

        A schema mismatch pauses only its own scope: the typed refusal is
        recorded and the remaining scopes still sync. Any other failure is
        transport-level and backs off the whole peer.
        """
        # A failure on ONE scope must not skip the others. It used to
        # `return`, so a single unpullable scope silently starved every scope
        # after it in the iteration order -- and the order is sorted, so a
        # stray database named 'None' sorted ahead of every real org and
        # stopped all four of them dead for 24h while personal (iterated
        # first) kept working and every check read green. Transport failures
        # still back the peer off through the caller's normal path; they no
        # longer decide the fate of unrelated scopes.
        followed = self._followed_scopes()
        for scope in self._scope_paths():
            if scope in followed:
                # A followed mirror is pulled only over its own org:follow link
                # by _sync_follow_scope, never from a personal-roster peer
                # (design of record graph://5f2f5a49-00d §10.4). A rostered peer
                # is not serving another org's public surface.
                continue
            outcome = await self._sync_scope(machine_pub, addresses, scope)
            if outcome == "peer_unreachable":
                # The peer itself is not answering. Trying the remaining
                # scopes would just repeat the same failed dial per scope,
                # so stop and let the ordinary backoff handle the peer.
                return
            if outcome == "scope_failed":
                # This scope alone failed while the peer is reachable. It
                # must NOT decide the fate of the others: a single unpullable
                # scope used to `return` here, and a stray database named
                # 'None' sorted ahead of every real organization and starved
                # all four of them for 24h while personal, iterated first,
                # kept working (live 2026-09-07/08).
                logger.warning(
                    "fleet sync peer %s scope %r failed; continuing with the "
                    "remaining scopes", machine_pub[:12], scope,
                )
                continue

    def _bootstrap_pinned(self, scope: str) -> bool:
        """Whether *scope*'s store still has a bootstrap in progress."""
        try:
            return bool(self._store_for(scope).bootstrap_in_progress())
        except FleetSyncProtocolError:
            return False   # no store: nothing is pinned; the pull reports it

    async def _sync_scope(
        self, machine_pub: str, addresses: Sequence[str], scope: str,
        *, org_channel: "OrgFleetAuthenticator | None" = None,
    ) -> str:
        """Pull one scope from one peer, then absorb any ledger-event rows.

        Returns ``"ok"``, ``"scope_failed"`` (this scope only; the peer is
        reachable and the others should still be tried), or
        ``"peer_unreachable"`` (the dial itself failed, so trying the rest
        would repeat it per scope). Conflating those two is what let one bad
        scope starve every scope after it.
        """
        from tools.network.fleet_sync.sweep_receive import BootstrapPhaseError

        # A copy over the relay that this scheduler left running: one pull of an
        # organization at a time, so none is started beside it from anywhere.
        left = self._left_running.get(scope)
        if left is not None:
            if await self.config.relay_pull.running(*left):
                return "ok"
            self._left_running.pop(scope, None)
        wait_key = (scope, machine_pub)
        if self._bootstrap_waits.get(wait_key, 0.0) > time.monotonic():
            # This source cannot complete the bootstrap this store started:
            # not pulled again before its retry (auto-hv2u5) -- while that
            # bootstrap is still in progress. Once it completes (from another
            # source) nothing is pinned, and the source is pulled at once.
            if await asyncio.to_thread(self._bootstrap_pinned, scope):
                return "ok"
            self._bootstrap_waits.pop(wait_key, None)
        # An attempt to sync from this peer: it moves the peer to the back of
        # the next round's line whether or not the pull succeeds (auto-o7dh8).
        self._last_attempt_ns.setdefault(scope, {})[machine_pub] = time.time_ns()
        try:
            await self._pull_scope(
                machine_pub, addresses, scope, org_channel=org_channel
            )
        except BootstrapPhaseError:
            # The store's bootstrap is pinned to a frontier F this source
            # does not cover (sweep_receive.begin_bootstrap, deliberately).
            # Pulling it every round only repeats the refusal, so it waits
            # BOOTSTRAP_WAIT_RETRY_S before trying this source again, said
            # once per scope and source. Other sources are still tried; F and
            # the refusal are unchanged.
            self._bootstrap_waits[wait_key] = time.monotonic() + BOOTSTRAP_WAIT_RETRY_S
            if wait_key not in self._bootstrap_wait_logged:
                self._bootstrap_wait_logged.add(wait_key)
                logger.warning(
                    "fleet sync scope %r: bootstrap waits for a source that covers F; "
                    "not pulling it from %s again for %ds",
                    scope, machine_pub[:12], int(BOOTSTRAP_WAIT_RETRY_S),
                )
            return "ok"
        except FleetSyncSchemaMismatch:
            logger.info(
                "fleet sync scope %r paused on schema mismatch", scope
            )
            return "ok"
        except FleetSyncPeerUnreachable as exc:
            logger.info(
                "fleet sync peer %s unreachable on scope %r: %s",
                machine_pub[:12], scope, exc,
            )
            return "peer_unreachable"
        except Exception:
            logger.warning(
                "fleet sync peer %s scope %r pull failed",
                machine_pub[:12], scope, exc_info=True,
            )
            return "scope_failed"
        self._bootstrap_waits.pop(wait_key, None)
        self._bootstrap_wait_logged.discard(wait_key)
        # A pulled scope may carry ledger-event rows. Since the conversion
        # (d5f0558c) an event IS its Settings row, so replication delivers it
        # into the store directly and there is nothing to absorb -- the
        # reconcile step was removed with the mirror it repaired. Left as a
        # comment rather than a dangling call: the call outlived the method
        # and raised AttributeError on every successful pull, which aborted
        # the peer's remaining scopes (2026-09-08, mine).
        return "ok"

    async def _pull_scope(
        self, machine_pub: str, addresses: Sequence[str], scope: str,
        *, org_channel: "OrgFleetAuthenticator | None" = None,
        relay_slot: "tuple[str, str] | None" = None,
        relay_connector=None,
        relay_operation_id: "str | None" = None,
        on_progress: "Callable[[int], None] | None" = None,
    ) -> None:
        """``on_progress`` is called with the bytes received so far on every
        frame and whenever something was applied: a pull that calls it moves.

        ``org_channel``: pull *scope* from a co-member's machine through
        the org hello (auto-coea3) instead of the personal roster's; the
        request, the stream and the apply are otherwise identical.

        ``relay_slot`` + ``relay_connector``: obtain the channel from the
        relay carrier instead of dialling a direct address (auto-ew9wf). The
        slot is the peer's exact ``(persona_pub, machine)`` — the carrier
        decides WHERE and the fleet handshake still decides WHO, because
        fleet_relay_connect verifies ``expected_machine_pub`` exactly as
        fleet_direct_connect does.

        ONLY the channel differs. Everything after it — the request, the
        stream, the apply, the telemetry and the acknowledgement — is the same
        code on both paths, which is the point: a relay pull that diverged
        after the channel would be a second implementation of synchronisation
        rather than a second way to reach a peer. What the request ASKS is the
        same too: the reply is bounded by the per-origin watermark map read
        from this machine's store, and the resume trail comes from the same
        breadcrumb reader in both processes (fleet_relay_sync.configure).

        A relay pull runs in the CONNECTOR process, which is where the adapter
        lives; the dashboard reaches it by delegating an operation, never by
        dialling from its own process. The delegating side therefore writes no
        telemetry row of its own — see the delegation branch below.
        """
        store = await asyncio.to_thread(self._store_for, scope)
        epoch, state_epoch = self._scope_epochs(scope)
        authenticator = org_channel if org_channel is not None else self.authenticator
        channel = None
        sent = 0
        received = 0
        mutation_frames = 0
        transactions = 0
        started_at_ns = time.time_ns()
        started_monotonic_ns = time.monotonic_ns()
        peer_watermark: int | None = None
        # Bound before the connect: the commit-on-failure path below reads
        # them on ANY failure, including one before the receive loop ever
        # ran (connect refused), where they used to be unbound and the
        # handler itself crashed, masking the real error (SJC-2, 2026-09-07).
        batch: list[list[AuthoredMutation]] = []
        batch_bytes = 0
        flush_batch = None
        say_it_moves = on_progress or (lambda _received: None)
        #: The candidate that actually connected -- the tier-used readout.
        connected_address: str | None = None
        #: Harness-only trace of (origin[:8], transaction_id, timestamp) per
        #: received transaction, for duplication forensics.
        received_ids: list[tuple[str, str, int]] = []
        # Initialized BEFORE the try: the except/finally paths read them,
        # and a pull that fails at connect never reaches the in-try inits
        # (a bad candidate stopped being recorded as a retry, 2026-09-06).
        protocol_version = FLEET_SYNC_PROTOCOL_VERSION
        # The organization a persona.write_floor on this scope must be for: the org
        # hello's, or this node's own channel for the scope on a
        # personal-roster pull of an org scope. None on the personal scope.
        scope_org = org_channel.org if org_channel is not None else None
        # What this pull calls the scope on the wire. A short name is this
        # machine's own, and the peer may hold the organization under another
        # (auto-j1n2k), so a connection admitted for the organization names it
        # by its identity, which is what the peer compares. Everything on this
        # side goes on under the short name. The operator's own machines are
        # admitted for no organization and are asked by name.
        asked_scope = org_channel.org if org_channel is not None else scope
        if scope_org is None and scope != "personal":
            own_channel = self._org_channels().get(scope)
            scope_org = own_channel.org if own_channel is not None else None

        async def record(
            outcome: str,
            error_code: str = "",
            acknowledged_transaction_ref: int | None = None,
            acknowledged_breadcrumb: tuple[str, str, int] | None = None,
        ) -> None:
            recorder = self.config.telemetry_recorder
            if recorder is None:
                return
            duration_ms = max(
                0, (time.monotonic_ns() - started_monotonic_ns) // 1_000_000
            )
            values = {
                "channel": "direct",
                "direction": "pull",
                "mode": "delta",
                "scope": scope,
                "outcome": outcome,
                "started_at_ns": started_at_ns,
                "duration_ms": duration_ms,
                "bytes_sent": sent,
                "bytes_received": received,
                "mutation_frames": mutation_frames,
                "transactions": transactions,
                "error_code": error_code,
            }
            if connected_address is not None:
                from tools.network.fleet_direct_config import path_class as _pc

                values["address"] = connected_address
                if relay_slot is not None:
                    # Not a dialable address and must not be classified as one:
                    # path_class reads a host out of a URL, and "relay:<slot>"
                    # is a slot name. Saying channel=relay here is what lets a
                    # reader tell a relay pull from a direct one at all.
                    values["channel"] = "relay"
                    values["path_class"] = "relay"
                else:
                    values["path_class"] = _pc(connected_address)
            if _PULL_TRACE:
                values["received"] = list(received_ids)
            if acknowledged_transaction_ref is not None:
                values["acknowledged_transaction_ref"] = (
                    acknowledged_transaction_ref
                )
            if acknowledged_breadcrumb is not None:
                values["acknowledged_breadcrumb"] = (
                    encode_breadcrumb(acknowledged_breadcrumb)
                )
            with contextlib.suppress(Exception):
                await asyncio.to_thread(
                    recorder,
                    machine_pub,
                    **values,
                )
        try:
            opened = await open_peer_channel(
                machine_pub, addresses,
                authenticator=authenticator,
                timeout=self.config.connect_timeout,
                org_channel=org_channel,
                relay_slot=relay_slot,
                relay_connector=relay_connector,
                relay_operation_id=relay_operation_id,
            )
            channel, connected_address = opened.channel, opened.address
            last_error, candidate_failures = opened.last_error, opened.failures
            if channel is None:
                if last_error is None:
                    # NO DIRECT ADDRESS AT ALL (auto-e38g4). Until a peer could
                    # publish a relay locator this was unreachable by
                    # definition and _resolve_peers never selected it, so
                    # arriving here meant a bug and the code asserted. A peer
                    # behind NAT that publishes only a locator is the case a
                    # relay exists for, and it reaches this line legitimately:
                    # zero candidates, nothing tried, nothing failed.
                    last_error = FleetSyncPeerUnreachable(
                        "peer published no direct address")
                else:
                    # Every candidate failed. Name each one: the raised error
                    # is only the LAST candidate's (often the harmless
                    # container bridge address, refused in milliseconds),
                    # which hid what happened to the reachable one
                    # (SJC-2 -> home, 2026-09-07).
                    logger.warning(
                        "fleet sync peer %s scope %r: no candidate connected: %s",
                        machine_pub[:12], scope,
                        "; ".join(f"{a} -> {e}" for a, e in candidate_failures),
                    )
                # DIRECT IS EXHAUSTED, NOT THE PEER (auto-ew9wf). Direct stays
                # first and this only runs when every address has failed -- or
                # when there was never one to try -- so a working direct path
                # is never displaced by the relay.
                delegated = await self._relay_fallback(
                    machine_pub, scope, last_error, org_channel=org_channel,
                )
                if delegated is not None:
                    # NO TELEMETRY ROW IS WRITTEN HERE, deliberately. The
                    # connector carried the bytes and recorded them under this
                    # same (peer, channel, direction, scope) key with
                    # channel="relay"; that row IS the pull's record and both
                    # processes write the same machine-homed store. A row from
                    # this process could only be wrong in one of two ways:
                    # channel="relay" would overwrite the connector's real
                    # measurements with zero bytes, and channel="direct" --
                    # which is what it did -- credits the DIRECT key with an
                    # iteration and a success, and refreshes its last_outcome
                    # and last_success_at_ns, for a pull direct had just failed
                    # to carry. So the direct channel's readout -- what an
                    # operator and fleet_doctor read -- claimed successes that
                    # never happened, with zero bytes to show for them.
                    #
                    # `fleet_sync_telemetry.direct_pull_fresh` is built on
                    # exactly those two fields, to let a relay loop defer to a
                    # working direct path. It has NO production caller today
                    # (only a test), so the phantom row corrupted the readout
                    # rather than misrouting anything live -- but it pre-armed
                    # that gate to answer "direct is fine" the moment anything
                    # consults it. Stated at that strength deliberately: I
                    # first described the live misrouting as fact, and
                    # auto-0905-002201 caught that the function I named did not
                    # even exist under that name.
                    # Found by auto-0909-161758 reviewing auto-ew9wf.
                    return delegated
                raise FleetSyncPeerUnreachable(
                    f"no candidate address connected: {last_error!r}"
                ) from last_error

            await asyncio.to_thread(
                store.record_peer, machine_pub, state_epoch, online=True
            )
            resume_trail: Sequence[tuple[str, str, int]] = ()
            if self.config.resume_cursor is not None:
                resume_trail = tuple(await asyncio.to_thread(
                    self.config.resume_cursor, machine_pub, scope
                ))
            local_digest = await asyncio.to_thread(
                store.compatibility_digest
            )
            # A bootstrap already in progress pins the negotiation. Falling
            # back to v4 would strand a keyspace this store has only
            # partially swept -- abandoning F while keeping the rows it
            # anchored. Refusing the downgrade keeps the sweep the only way
            # this store can finish what it started.
            resuming_sweep = await asyncio.to_thread(
                store.bootstrap_in_progress
            )
            # ASK FOR THE SWEEP AGAIN WHILE ONE IS UNFINISHED. `has_state` is
            # true the moment the interrupted sweep applied its first row, so
            # keying the request on it alone made a killed joiner stop asking
            # and finish by delta. Its data converged and its bootstrap row
            # stayed at SWEEPING forever, so may_advertise_frontier was
            # permanently false: the machine held every row and could never
            # serve one. Found by test_flap_during_bootstrap, which kills a
            # joiner twice mid-sweep (2026-09-09).
            # A host that asked for a re-sweep (host_coverage) asks as a
            # store with nothing: a server sweeps only a puller whose
            # position resolves to nothing (serve_bootstrap_decision).
            resweep = await asyncio.to_thread(store.host_resweep_pending)
            bootstrap = resuming_sweep or resweep or not await asyncio.to_thread(
                store.has_state
            )
            # Gated: an incomplete bootstrap publishes nothing. One shared
            # store method owns the phase check and the catalog read.
            watermarks = await asyncio.to_thread(
                store.advertisable_origin_watermarks
            )
            if resweep:
                watermarks, resume_trail = {}, ()
            # ONE'S OWN COMPUTERS' ENTRIES, ASKED OF ANOTHER PERSON'S. Every
            # computer passes on what it holds, but another member's may not
            # have been given all we wrote, and a gap leaves no mark. So what
            # comes from there is taken in and our position stays: our own
            # computer is asked for the whole stretch as if nothing had come.
            # How far each member's computer has given it is kept beside the
            # position and claimed to that one alone, so that it doesn't send
            # it again in every round.
            from_member = self.from_member(org_channel, machine_pub)
            own_origins = self._own_computers() if from_member else frozenset()
            # In an organization's store: whose computers wrote what arrives.
            own = self._own_computers() if scope != "personal" and not self._org_only else None
            given_to: dict[str, int] = {}
            # A pull from no position at all: whatever the server answers
            # with, a sweep or a delta from zero, carries every row of the
            # sets it serves, so it covers them (host_coverage below).
            from_zero = not watermarks
            if own_origins and not bootstrap:
                for origin, at in (await asyncio.to_thread(store.from_member, machine_pub)).items():
                    if origin in own_origins and at > watermarks.get(origin, 0):
                        watermarks = {**watermarks, origin: at}
            known_personas = (
                await asyncio.to_thread(store.persona_frontiers)
                if scope != "personal" else {}
            )
            request = encode_pull_request(
                epoch, compat=local_digest, resume=resume_trail,
                scope=asked_scope, bootstrap=bootstrap, version=protocol_version,
                watermarks=watermarks, personas=known_personas,
            )
            sent += len(request)
            # The line that was missing. A SUCCESSFUL pull logged nothing, so
            # a pull that asked correctly and came back empty was invisible on
            # the side that noticed it -- which is how four org scopes stayed
            # a day behind while every check read green. This states exactly
            # what was claimed, so an empty answer is immediately either "my
            # claim was wrong" or "the server did not serve".
            await channel.send_message(request)
            # Logged AFTER the send, never before: a line that announces an
            # intention lies the moment the code beneath it changes. This one
            # said "asking" while an edit had removed the send, and the puller
            # sat silent for an hour looking like a server fault (2026-09-08).
            logger.warning(
                "fleet sync pull %s scope %r: asked v%d, %d watermark(s) "
                "newest=%s, resume=%d crumb(s), bootstrap=%s pid=%d",
                machine_pub[:12], scope, protocol_version, len(watermarks or {}),
                max(watermarks.values()) if watermarks else None,
                len(resume_trail), bootstrap,
                # Which process asked: during a worker hand-off two
                # schedulers run at once (auto-2rqvu).
                os.getpid(),
            )

            digest = hashlib.sha256()
            message_count = 0
            pending: list[AuthoredMutation] = []
            # True between sweep.begin and sweep.end. While set, completed
            # runs go to apply_swept (contiguous prefixes) rather than the
            # delta batcher (which reorders across transactions).
            sweeping = False
            pending_count: int | None = None
            pending_complete = True
            transaction_group: tuple[str, str] | None = None
            saw_done = False
            through_transaction_ref = 0
            through_breadcrumb: tuple[str, str, int] | None = None
            # The host-readable sets a server answering under Projection.HOST
            # names (host_coverage); None from any other reply.
            served_host_sets: frozenset | None = None

            # Complete transactions are queued and applied in bounded batches
            # on one connection (auto-t43kz); see SQLiteFleetSyncStore.apply_many.
            async def flush_batch() -> None:
                nonlocal peer_watermark, transactions, batch, batch_bytes
                groups, batch, batch_bytes = batch, [], 0
                results = (
                    await asyncio.to_thread(store.apply_many, groups, from_member=from_member, own=own) if groups else []
                )
                say_it_moves(received)
                if not groups:
                    return
                applied = 0
                for (items, _complete), (won, _ignored) in zip(groups, results):
                    if won == len(items):
                        _emit_settings_materialized(items)
                    elif won:
                        # The catalog returns counts, not the winning subset:
                        # one coalesced gap asks consumers to re-resolve.
                        _emit_settings_materialized(gap=True)
                    transactions += 1
                    peer_watermark = max(
                        peer_watermark or 0,
                        max(item.mutation.timestamp_ns for item in items),
                    )
                    if won:
                        applied += 1
                if applied:
                    await asyncio.to_thread(
                        store.record_peer,
                        machine_pub,
                        state_epoch,
                        online=True,
                        transactions_applied=applied,
                        peer_watermark=peer_watermark,
                    )

            last_flush_at = asyncio.get_running_loop().time()

            settings_unsaid, settings_said_at = False, float("-inf")

            async def apply_swept(items: list[AuthoredMutation]) -> None:
                """Apply one swept run immediately, in arrival order.

                NOT the delta batcher: that accumulates across transactions
                and flushes on its own schedule, so what reaches the store is
                not necessarily a contiguous prefix of the address order. A
                sweep's crash-resume reads the furthest row present and
                continues past it, so a non-contiguous commit leaves a hole
                the cursor steps straight over and never revisits.
                """
                nonlocal settings_unsaid, settings_said_at
                await asyncio.to_thread(
                    store.apply_swept_page, items, complete=items[0].origin_incarnation not in own_origins,
                    from_member=from_member, own=own)
                say_it_moves(received)
                # Settings come long before a first copy ends. Said while it
                # runs, spaced out, so that a workspace is known once it is
                # here; whatever is left over is said when the sweep ends.
                settings_unsaid = settings_unsaid or any(
                    item.mutation.table == "settings" for item in items)
                now = asyncio.get_running_loop().time()
                if settings_unsaid and now - settings_said_at >= SWEEP_SETTINGS_HINT_S:
                    _emit_settings_materialized(gap=True)
                    settings_unsaid, settings_said_at = False, now

            #: Transactions THIS reply sent a group of without (yet) the
            #: last one. A floor at the end of the reply completes what this
            #: side held in part from an earlier pull and the reply said
            #: nothing of; never one the reply itself left open.
            left_open: set[tuple[str, str]] = set()

            async def apply_pending(
                items: list[AuthoredMutation], *, complete: bool = True,
            ) -> None:
                nonlocal batch_bytes, last_flush_at
                if _PULL_TRACE and items:
                    received_ids.append((
                        items[0].origin_incarnation[:8], items[0].transaction_id,
                        items[0].mutation.timestamp_ns,
                    ))
                if items:
                    if items[0].origin_incarnation in own_origins:
                        complete = False
                        given_to[items[0].origin_incarnation] = max(
                            given_to.get(items[0].origin_incarnation, 0), items[0].mutation.timestamp_ns)
                    named = (items[0].origin_incarnation, items[0].transaction_id)
                    if complete:
                        left_open.discard(named)
                    else:
                        left_open.add(named)
                batch.append((list(items), complete))
                # Operations, not bytes, bound the batch: frames were
                # already size-checked on decode, and a transaction is at
                # most MAX_TRANSACTION_OPERATIONS operations.
                batch_bytes += len(items)
                now_flush = asyncio.get_running_loop().time()
                if (
                    len(batch) >= APPLY_BATCH_TRANSACTIONS
                    or batch_bytes >= APPLY_BATCH_OPERATIONS
                    # Time also bounds a batch: a round write floor by the server
                    # (a connector recycled mid-serve, a dropped link)
                    # keeps what arrived before the write floor instead of losing
                    # the whole round and repeating it identically
                    # (SJC-2 autonomy, 23 identical failed rounds,
                    # 2026-09-07).
                    or now_flush - last_flush_at >= APPLY_FLUSH_INTERVAL_S
                ):
                    await flush_batch()
                    last_flush_at = asyncio.get_running_loop().time()

            def validate_pending() -> None:
                if not pending:
                    return
                if pending_count != len(pending) or len({
                    item.operation_index for item in pending
                }) != len(pending):
                    raise FleetSyncProtocolError(
                        "fleet transaction is incomplete or out of order"
                    )

            async for message, stream_final in bounded_stream_frames(
                channel,
                first_allowance_s=self.config.pull_first_frame_allowance_s,
                silence_limit_s=self.config.pull_stream_silence_limit_s,
            ):
                # A kick that lands after the hello revokes this live session
                # before another application message is accepted.
                authenticator.authorize(machine_pub)
                received += len(message)
                say_it_moves(received)
                if message.startswith(_REFUSAL_MAGIC):
                    # Capture — do NOT discard — the peer's digest and build
                    # timestamp, so the fleet view can name WHICH build the
                    # incompatible peer runs, not just that a hash differs.
                    peer_refusal_digest, peer_built_at = decode_schema_refusal(
                        message
                    )
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(
                            store.record_peer, machine_pub, state_epoch,
                            online=False, error="schema_mismatch",
                            peer_built_at=peer_built_at,
                        )
                    raise FleetSyncSchemaMismatch(
                        "peer replicated schema differs; synchronization "
                        "pauses until this machine applies the same migration"
                    )
                if message.startswith(_DONE_MAGIC):
                    (
                        remote_epoch,
                        expected_count,
                        expected_digest,
                        through_transaction_ref,
                        through_breadcrumb,
                    ) = decode_done(message)
                    if not stream_final:
                        raise FleetSyncProtocolError("fleet summary is not final")
                    if pending:
                        validate_pending()
                        await apply_pending(pending, complete=pending_complete)
                        pending = []
                    await flush_batch()
                    if message_count != expected_count:
                        raise FleetSyncProtocolError("fleet message count mismatch")
                    if digest.hexdigest() != expected_digest:
                        raise FleetSyncProtocolError("fleet stream digest mismatch")
                    # A differing epoch is observable state, not authority:
                    # each accepted key already passed the receiver's roster.
                    _ = remote_epoch
                    saw_done = True
                    break
                if stream_final:
                    raise FleetSyncProtocolError("fleet mutation ended the stream")
                if message.startswith(_TRANSACTION_MAGIC):
                    # v4: the header opens a group; a previous group must be
                    # complete before it applies, exactly like the v3
                    # identity-change boundary.
                    origin, transaction_id, operations, _group, is_last = (
                        decode_transaction_header(message)
                    )
                    if pending:
                        validate_pending()
                        if sweeping:
                            await apply_swept(pending)
                        else:
                            await apply_pending(pending, complete=pending_complete)
                        pending = []
                    transaction_group = (origin, transaction_id)
                    pending_count = operations
                    # The header says whether this is the transaction's last
                    # group: only then is the transaction complete and the
                    # origin's cursor allowed past it.
                    pending_complete = is_last
                    _digest_add(digest, message)
                    continue
                if message.startswith(_OPERATION_MAGIC):
                    if transaction_group is None:
                        raise FleetSyncProtocolError(
                            "fleet operation frame arrived before its "
                            "transaction header"
                        )
                    operation, mutation = decode_operation_frame(message)
                    pending.append(AuthoredMutation(
                        transaction_group[0], transaction_group[1],
                        operation, mutation,
                    ))
                    _digest_add(digest, message)
                    message_count += 1
                    mutation_frames += 1
                    if pending_count is not None and len(pending) >= pending_count:
                        # The group is complete: queue it now rather than
                        # at the NEXT header. A stall after the last
                        # frame of a group used to leave that group (and
                        # the timed flush, which only ran from here)
                        # waiting for a header that never came (SJC-2
                        # autonomy, 2026-09-07).
                        validate_pending()
                        await (apply_swept(pending) if sweeping
                               else apply_pending(pending, complete=pending_complete))
                        pending = []
                        transaction_group = None
                        pending_count = None
                    continue
                if message.startswith(b"{"):
                    control = _json_loose(message)
                    kind = control.get("kind")
                    if kind == "keepalive":
                        # Outside the summary digest and count. One of a first
                        # copy says how many rows there are in all.
                        if "total" in control:
                            try:
                                await asyncio.to_thread(store.record_first_copy_total, control["total"])
                            except Exception:
                                logger.warning("fleet sync scope %r: total not kept", scope, exc_info=True)
                        continue
                    if kind == "transaction.empty":
                        # Sent by a server older than 2026-11-25, once per
                        # transaction it had nothing to send for. Nothing is
                        # recorded: this side's position for an origin moves
                        # by the rows it applies and the write floor that
                        # ends the reply. Remove once no such server remains.
                        if pending:
                            validate_pending()
                            await apply_pending(pending, complete=pending_complete)
                            pending = []
                        transaction_group = None
                        continue
                    if kind == SWEEP_END_KIND:
                        # The live keyspace is exhausted. NOT bootstrap
                        # completion: the > F half still owes, and the
                        # frontier stays unadvertised until it lands.
                        if pending:
                            validate_pending()
                            await apply_swept(pending)
                            pending = []
                        transaction_group = None
                        sweeping = False
                        # The keyspace half is delivered. NOT completion: the
                        # > F half still owes, and the frontier stays
                        # unadvertised until it is durably applied.
                        await asyncio.to_thread(store.record_sweep_delivered)
                        # The swept rows are committed. They arrive as pages,
                        # not as transactions, so no per-row hint named them:
                        # one gap hint asks every consumer to re-resolve.
                        # Without it a first-time reader's consumers learned
                        # of nothing until their own slow sweep (a host's
                        # folder service waited 600 s, SJC-3 2026-11-25).
                        _emit_settings_materialized(gap=True)
                        continue
                    if kind == SWEEP_BEGIN_KIND:
                        # The serving store's frontier, once, before any page.
                        # Persisted through the SHARED validator -- this
                        # receiver does not parse the record itself, so the
                        # direct and relay paths cannot drift into disagreeing
                        # about what anchors a store. Applying a page before
                        # this lands raises BootstrapNotRecorded, so a
                        # reordered stream fails loudly instead of leaving
                        # rows with no recorded origin.
                        await asyncio.to_thread(
                            store.record_sweep_begin, control, asked_scope, machine_pub,
                        )
                        sweeping = True
                        given_to.update({
                            origin: int(at) for origin, at in (control.get("frontier") or {}).items()
                            if origin in own_origins})
                        served_host_sets = parse_host_sets(control)
                        # A re-sweep a host asked for is now carried by this
                        # sweep's own bootstrap row (host_coverage).
                        await asyncio.to_thread(store.clear_host_resweep)
                        continue
                    if kind == PULL_BEGIN_KIND and control.get("projection") == "host":
                        # A HOST delta's opening: the sets that server serves.
                        served_host_sets = parse_host_sets(control)
                        continue
                    if kind in (MACHINE_WRITE_FLOOR_KIND, PERSONA_WRITE_FLOOR_KIND):
                        # A write floor moves an origin's watermark past rows this
                        # pull may still hold unflushed: commit them first,
                        # so a write floor is never recorded ahead of the rows at or
                        # below it (write_floors.py). Outside the digest.
                        if pending:
                            validate_pending()
                            await (apply_swept(pending) if sweeping
                                   else apply_pending(pending, complete=pending_complete))
                            pending = []
                        transaction_group = None
                        await flush_batch()
                        if control.get("origin") in own_origins:
                            # That computer's word on how far it got, not ours.
                            given_to[control["origin"]] = max(
                                given_to.get(control["origin"], 0), int(control.get("write_floor_ns") or 0))
                            continue
                        try:
                            if kind == MACHINE_WRITE_FLOOR_KIND:
                                # Stored, and in the same transaction claimed
                                # as the cursor where every row of that origin
                                # at or below it is resolved here (zero rows
                                # resolve): catalog.claim_write_floor_locked.
                                await asyncio.to_thread(
                                    store.adopt_machine_write_floor, control,
                                    tuple(sorted(
                                        txid for origin, txid in left_open
                                        if origin == control.get("origin"))),
                                )
                            else:
                                if scope_org is None:
                                    # No org channel names this scope's
                                    # organization (a store this node created
                                    # from the fleet org roster and has not
                                    # joined): the organization is the genesis
                                    # the store holds, once the ledger events
                                    # have landed — the rows before this frame
                                    # were flushed above, so a genesis served
                                    # in this very pull counts. Its org label
                                    # must be the roster's org id for the
                                    # slug, or the floor is for another
                                    # organization.
                                    scope_org = await asyncio.to_thread(
                                        self._scope_org_from_store, scope, store,
                                    )
                                if scope_org is None:
                                    # Nothing to verify against yet: the genesis
                                    # has not landed. Skip the floor this round;
                                    # the server re-sends its floors on every
                                    # pull. Failing the scope here left a
                                    # roster-created stub unable to take its
                                    # first pull at all (SJC-2, boatlore,
                                    # 2026-09-30 01:21Z).
                                    logger.info(
                                        "fleet sync pull %s scope %r: persona write floor "
                                        "held back, the store holds no organization "
                                        "genesis yet", machine_pub[:12], scope,
                                    )
                                    continue
                                moved = await asyncio.to_thread(
                                    store.adopt_persona_write_floor, control, scope_org,
                                    int(time.time()),
                                )
                                if moved:
                                    await asyncio.to_thread(self._frontier_changed, scope)
                        except WriteFloorError as exc:
                            raise FleetSyncProtocolError(
                                f"peer sent a write floor that does not verify: {exc}"
                            ) from exc
                        continue
                    if kind == "retired":
                        # The server skipped these origins for this pull
                        # (its retained history starts above our watermark).
                        # Our watermark for them does not move; another
                        # holder supplies the prefix. Outside the digest.
                        origins = control.get("origins") or []
                        logger.info(
                            "fleet sync peer %s scope %r: %d origin(s) not "
                            "served here (history retired above our "
                            "watermark): %s",
                            machine_pub[:12], scope, len(origins),
                            ",".join(str(a)[:12] for a in origins),
                        )
                        continue
                    raise FleetSyncProtocolError(
                        "unknown fleet stream control frame"
                    )
                raise FleetSyncProtocolError("unknown fleet stream frame")
            if not saw_done:
                raise FleetSyncProtocolError("fleet stream ended without summary")

            # Bootstrap completes HERE and nowhere earlier. Reaching this line
            # means the summary arrived, its message count and digest matched
            # what this receiver independently computed frame by frame, and
            # every pending batch was flushed to the store. An interruption
            # anywhere above leaves the phase where it was, so the frontier
            # stays suppressed and the next pull resumes against the SAME F.
            #
            # Deliberately not a timestamp, and not the caller's word: those
            # would let a store declare itself finished while missing rows and
            # start advertising a frontier it never earned -- the exact failure
            # the gate exists to prevent.
            # The seed belongs to bootstrap completion only: a sweep-built
            # store's cursors are unset until now. Run after every pull it
            # rewrote every cursor to the newest recorded transaction, which
            # took a claimed write floor back to the last row and moved a
            # cursor past an unresolved transaction (found 2026-09-20 by the
            # corrected write floor rules, whose watermark is the cursor).
            swept = await asyncio.to_thread(store.record_bootstrap_complete)
            if swept:
                await asyncio.to_thread(store.seed_cursors_from_newest, but=tuple(own_origins))
            await asyncio.to_thread(store.record_from_members, machine_pub, given_to)
            if served_host_sets is not None:
                # A set this host's sweeps never covered (one made
                # host-readable after its watermark passed the set's rows)
                # asks for a sweep on the next pull (host_coverage). A pull
                # from zero covers what it was served: a small store is
                # answered with a delta from zero rather than a sweep, and
                # counting only sweeps re-asked for one on every pull, so a
                # newly joined organization never settled (a newly joined organization on
                # SJC-3, 2026-11-29).
                if from_zero:
                    await asyncio.to_thread(store.clear_host_resweep)
                missing = await asyncio.to_thread(
                    store.settle_host_coverage, served_host_sets,
                    swept=swept or from_zero,
                )
                if missing:
                    logger.warning(
                        "fleet sync pull %s scope %r: the server serves host-readable "
                        "set(s) no sweep here covered (%s); the next pull sweeps",
                        machine_pub[:12], scope, ", ".join(sorted(missing)),
                    )

            logger.warning(
                "fleet sync pull %s scope %r: got %d transaction(s), %d "
                "frame(s), %dB in%s",
                machine_pub[:12], scope, transactions, mutation_frames, received,
                "  <- EMPTY: server had nothing past the claim above"
                if transactions == 0 and mutation_frames == 0 else "",
            )
            await asyncio.to_thread(
                store.record_peer,
                machine_pub,
                state_epoch,
                online=False,
                bytes_sent=sent,
                bytes_received=received,
                deltas_received=1,
                acknowledgements=1,
                peer_watermark=peer_watermark,
                success=True,
            )
            self._failures.pop(machine_pub, None)
            self._next_attempt.pop(machine_pub, None)
            await record(
                "success",
                acknowledged_transaction_ref=through_transaction_ref,
                acknowledged_breadcrumb=through_breadcrumb,
            )
            # Best-effort: a drain failure never fails the pull that
            # preceded it, but it is logged rather than swallowed.
            try:
                await self._drain_attachment_backlog(
                    machine_pub, addresses, scope, authenticator=authenticator,
                    relay_slot=relay_slot, relay_connector=relay_connector,
                )
            except Exception:
                logger.warning(
                    "fleet attachment drain failed", exc_info=True
                )
            try:
                scope_store = await asyncio.to_thread(self._store_for, scope)
                cleared = await asyncio.to_thread(
                    scope_store.drain_pending_signatures
                )
                if cleared:
                    logger.info(
                        "fleet sync scope %r: %d parked signed row(s) landed on "
                        "re-judgement (genesis or signer authority arrived)", scope, cleared,
                    )
                    # Rows that landed here were parked when they arrived, so
                    # the apply that received them named nothing.
                    _emit_settings_materialized(gap=True)
            except Exception:
                logger.warning(
                    "fleet signature drain failed", exc_info=True
                )
            try:
                scope_store = await asyncio.to_thread(self._store_for, scope)
                cleared, retried = await asyncio.to_thread(
                    scope_store.drain_unrealized_rows
                )
                if cleared or retried:
                    logger.info(
                        "fleet sync scope %r: quarantine drain landed %d row(s), "
                        "%d still held", scope, cleared, retried,
                    )
                if cleared:
                    _emit_settings_materialized(gap=True)
            except Exception:
                logger.warning(
                    "fleet quarantine drain failed", exc_info=True
                )
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(
                    store.record_peer,
                    machine_pub,
                    state_epoch,
                    online=False,
                    bytes_sent=sent,
                    bytes_received=received,
                )
            await record("cancelled")
            raise
        except Exception as exc:
            # Complete transaction groups received before the failure
            # are verified units; commit them so a round write floor short
            # keeps its progress instead of repeating identically
            # (SJC-2 autonomy: 35 identical failed rounds, 2026-09-07).
            try:
                if batch and flush_batch is not None:
                    await flush_batch()
            except Exception:
                logger.warning(
                    "fleet sync: could not commit the groups received "
                    "before the failure", exc_info=True,
                )
            # There is one wire version and no downgrade: a peer on another
            # one refuses with a typed error and the scope pauses until both
            # sides match (graph://6ad52a52-f75 principle 3).
            failures = self._failures.get(machine_pub, 0) + 1
            self._failures[machine_pub] = failures
            if self.config.on_peer_failure is not None and not isinstance(
                exc, (FleetSyncSchemaMismatch,)
            ):
                with contextlib.suppress(Exception):
                    self.config.on_peer_failure(machine_pub)
            delay = self._backoff_delay(failures)
            transient = isinstance(exc, (
                ConnectionError, OSError,
            )) or type(exc).__name__.startswith("ConnectionClosed")
            self._next_attempt[machine_pub] = (
                asyncio.get_running_loop().time() + delay
            )
            with contextlib.suppress(Exception):
                await asyncio.to_thread(
                    store.record_peer,
                    machine_pub,
                    state_epoch,
                    online=False,
                    bytes_sent=sent,
                    bytes_received=received,
                    retries=1,
                    error=type(exc).__name__,
                )
            await record("failed", type(exc).__name__)
            logger.warning(
                # The MESSAGE, not just the class. "failed
                # (MaterializationError)" names a category and hides the one
                # fact that identifies the row -- which table had no
                # materializer, which address orphaned. Live 2026-09-08: an
                # org scope failed every 24s for an hour and the log never
                # said on what.
                "fleet sync peer %s scope %r failed (%s: %s)",
                machine_pub[:12],
                scope,
                type(exc).__name__,
                exc,
            )
            # Re-raise so the scope loop distinguishes a per-scope schema
            # pause (continue with the other scopes) from a transport
            # failure (back off the whole peer). Recording and backoff
            # already happened above.
            raise
        finally:
            if channel is not None:
                await channel.close()


class DashboardFleetSyncService:
    """Lifecycle-owned scheduler that remains healthy before unlock/config."""

    def __init__(self):
        self._config: FleetSyncRuntimeConfig | None = None
        self._scheduler: FleetSyncScheduler | None = None
        self._task: asyncio.Task | None = None
        self._changed = asyncio.Event()
        self._stopping = False
        self._transition = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def scheduler(self) -> FleetSyncScheduler | None:
        return self._scheduler

    def configure(self, config: FleetSyncRuntimeConfig | None) -> None:
        """Install *config*. Callable from a worker thread: runtime activation
        runs off the event loop (auto-kd6tl), and asyncio.Event.set() from
        another thread would not wake the loop, so the set is handed to the
        service's own loop."""
        self._config = config
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        loop = self._loop
        if loop is not None and running is not loop and not loop.is_closed():
            loop.call_soon_threadsafe(self._changed.set)
        else:
            self._changed.set()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        self._task = asyncio.create_task(
            self._run(), name="dashboard-fleet-sync-service"
        )

    async def stop(self) -> None:
        self._stopping = True
        self._changed.set()
        task = self._task
        self._task = None
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _run(self) -> None:
        current: FleetSyncRuntimeConfig | None = None
        while not self._stopping:
            self._changed.clear()
            desired = self._config
            if desired is not current:
                async with self._transition:
                    if self._scheduler is not None:
                        await self._scheduler.stop()
                        self._scheduler = None
                    current = desired
                    if desired is not None:
                        self._scheduler = FleetSyncScheduler(desired)
                        await self._scheduler.start()
            await self._changed.wait()
        async with self._transition:
            if self._scheduler is not None:
                await self._scheduler.stop()
                self._scheduler = None


dashboard_fleet_sync_service = DashboardFleetSyncService()


def configure_dashboard_fleet_sync(config: FleetSyncRuntimeConfig | None) -> None:
    """Install/clear unlocked runtime material without persisting key bytes."""
    dashboard_fleet_sync_service.configure(config)
