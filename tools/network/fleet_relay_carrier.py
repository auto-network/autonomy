"""The dashboard's use of fleet-directed-stream/1 (auto-fh2nv wiring).

Two halves, both consuming the connector's :class:`FleetStreamAdapter`
unchanged and the fleet runtime's existing responder unchanged:

* RESPONDER — :func:`fleet_stream_offer_handler` accepts an inbound pair
  offer only while this process is armed (``runtime.scheduler`` exists) and
  serves it with exactly what the direct listener serves: the scheduler's
  ``_handle``, its ``FleetAuthenticator`` and its org-channel resolver,
  through ``serve_fleet_transport``. Telemetry records the channel as
  ``relay`` so the fleet card can tell the two paths apart.

* INITIATOR — :func:`fleet_relay_connect` is the carrier analogue of
  ``fleet_direct_connect``: open a pair to an exact serving slot, run the
  fleet handshake pinned to the expected DURABLE peer key, return the same
  ``ViewerChannel`` the pull path already consumes. :func:`relay_probe`
  drives it against every other slot of this org the relay reports, which
  is the operator's end-to-end proof that two dial-out-only dashboards
  reach each other through the relay with real identities.

The slot → durable-key mapping is the descriptor's job (auto-ekwbp /
auto-ieh3l). The probe does not have it yet, so it tries each OTHER active
roster machine as the expected peer; a wrong guess is a refused handshake,
never a false success, because ``verify_server`` pins the key.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Awaitable, Callable, Mapping, Optional

from tools.network.fleet_roster import resolve as resolve_roster
from tools.network.fleet_sync_channel import (
    authenticate_fleet_transport,
    serve_fleet_transport,
)
from tools.network.fleet_sync_scheduler import FleetSyncScopeRefused
from tools.network.relaykit.fleet_stream import (
    FleetStreamClosed,
    FleetStreamEndpoint,
    FleetStreamRefused,
)

logger = logging.getLogger("fleet.relay_carrier")

#: Telemetry channel name for pulls carried by the relay pair.
RELAY_CHANNEL = "relay"


def fleet_stream_offer_handler(runtime) -> Callable[[FleetStreamEndpoint], Awaitable[bool]]:
    """The connector's ``fleet_stream_offer`` for a process whose fleet
    runtime is *runtime* (``fleet_relay_sync.connector_runtime``)."""
    tasks: set = set()

    async def on_offer(endpoint: FleetStreamEndpoint) -> bool:
        scheduler = getattr(runtime, "scheduler", None)
        if scheduler is None:
            # Unarmed: refusing here is the same posture as the direct
            # listener refusing a pull while locked, and it is counted the
            # same way so the profile flag can say so.
            with contextlib.suppress(Exception):
                runtime.locked_refusals += 1
                if runtime.first_locked_refusal_at is None:
                    runtime.first_locked_refusal_at = time.time()
            return False
        task = asyncio.create_task(_serve_offer(endpoint, scheduler))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return True

    return on_offer


async def _serve_offer(endpoint: FleetStreamEndpoint, scheduler) -> None:
    await endpoint.ready.wait()
    if endpoint.closed.is_set():
        return

    async def handler(channel_token, message, client_pub, **extra):
        return await scheduler._handle(
            channel_token, message, client_pub,
            telemetry_channel=RELAY_CHANNEL, **extra,
        )

    async def close(**kwargs):
        await endpoint.close()

    try:
        await serve_fleet_transport(
            token=endpoint.session, recv=endpoint.recv, send=endpoint.send,
            handler=handler, close=close,
            authenticator=scheduler.authenticator,
            org_channel_for=getattr(scheduler, "_org_channel_for_genesis", None),
        )
    except (FleetStreamClosed, ConnectionError):
        pass
    except FleetSyncScopeRefused:
        pass                # said once, where it was refused
    except Exception:
        logger.warning(
            "relay pair %s: responder ended with an error",
            endpoint.pair_id[:8], exc_info=True,
        )
    finally:
        with contextlib.suppress(Exception):
            await endpoint.close()


async def fleet_relay_connect(
    connector, persona_pub: str, machine: str, *,
    authenticator, expected_machine_pub: str,
    claimed_machine_pub: Optional[str] = None,
    operation_id: Optional[str] = None,
    timeout: float = 10.0,
):
    """Open one mutually authenticated fleet channel through the relay to
    the exact serving slot ``(persona_pub, machine)``. The carrier decides
    WHERE; the handshake decides WHO.

    ``operation_id`` is the CALLER'S. The relay arbitrates one pair per
    (source tunnel, destination tunnel, operation_id) and refuses a duplicate
    with `operation-already-open`; if the id is minted here instead, that
    arbitration is keyed on a value the caller's controller never saw, and the
    relay-level guarantee stops guarding the caller's actual operation. Found
    by auto-0909-161758 reviewing auto-ew9wf.
    """
    adapter = getattr(connector, "fleet_streams", None)
    if adapter is None:
        raise ConnectionError(
            "no live tunnel negotiated fleet-directed-stream/1 on this connector")
    endpoint = await adapter.open(
        persona_pub, machine, claimed_machine_pub=claimed_machine_pub,
        operation_id=operation_id, timeout=timeout,
    )
    return await asyncio.wait_for(authenticate_fleet_transport(
        endpoint, authenticator=authenticator,
        expected_machine_pub=expected_machine_pub, session=endpoint.session,
    ), timeout)


async def list_org_slots(connector, *, timeout: float = 10.0) -> list:
    """The relay's live serving slots for this tunnel's org (the
    ``fleet-slots`` control op): ``[{persona_pub, machine, caps, version}]``."""
    reply = await connector.control("fleet-slots", {}, timeout=timeout)
    if not (isinstance(reply, dict) and reply.get("ok") is True):
        raise ConnectionError(
            f"fleet-slots refused: {reply.get('error') if isinstance(reply, dict) else reply!r}")
    return list(reply.get("slots") or [])


async def relay_probe(connector, runtime, *, targets: Optional[list] = None,
                      locators: Optional[Mapping] = None,
                      timeout: float = 10.0) -> dict:
    """Prove the carrier end to end from THIS machine: for every other slot
    of this org on the relay (or the given *targets*), open a pair and run
    the fleet handshake against the roster's other machines. Returns one
    record per slot with what was exercised and what was seen; never raises
    for a peer's refusal.

    ``locators`` is ``{durable machine_pub: relay locator}`` from peers'
    VERIFIED reachability descriptors (auto-e38g4). A slot named by one is
    proven against that peer's durable key and nothing else, and the record
    says ``source="descriptor"``. Without one the probe falls back to trying
    each roster machine in turn until the handshake proves one --
    ``source="roster"`` -- which is a guess that costs a connect and a
    handshake round trip per wrong answer.

    The locator decides nothing about membership. It selects WHICH durable key
    to prove; ``FleetAuthenticator`` still proves it, so a locator naming the
    wrong peer makes the probe fail and can never make it admit.
    """
    scheduler = getattr(runtime, "scheduler", None)
    if scheduler is None:
        return {"ok": False, "error": "this process is not armed for fleet sync"}
    authenticator = scheduler.authenticator
    own_durable = authenticator.machine_pub
    active = resolve_roster(
        authenticator._roster_entries(), anchor_root_pub=authenticator.root_pub)
    candidates = [pub for pub in active if pub != own_durable]
    own_slot = getattr(connector, "serving_slot", None) or {}
    # Invert the locators: a slot a peer PUBLISHED maps to the durable key of
    # the machine that signed it. Only roster candidates are admitted, so a
    # locator for a machine that has left the roster resolves to nothing and
    # the slot falls back to the roster scan rather than to a stale identity.
    slot_owner = {}
    for durable, locator in (locators or {}).items():
        if durable not in candidates or not isinstance(locator, Mapping):
            continue
        persona, machine = locator.get("persona_pub"), locator.get("serving_machine_pub")
        if persona and machine:
            slot_owner[(persona, machine)] = durable
    try:
        slots = targets if targets is not None else await list_org_slots(
            connector, timeout=timeout)
    except ConnectionError as exc:
        return {"ok": False, "error": str(exc)}
    results = []
    for slot in slots:
        persona_pub, machine = slot.get("persona_pub"), slot.get("machine")
        if not persona_pub or not machine:
            continue
        if (persona_pub, machine) == (own_slot.get("persona_pub"), own_slot.get("machine")):
            continue
        owner = slot_owner.get((persona_pub, machine))
        expected_keys = [owner] if owner is not None else candidates
        record = {"persona_pub": persona_pub, "machine": machine,
                  "ok": False, "attempts": [],
                  "source": "descriptor" if owner is not None else "roster"}
        for expected in expected_keys:
            started = time.monotonic()
            try:
                channel = await fleet_relay_connect(
                    connector, persona_pub, machine,
                    authenticator=authenticator, expected_machine_pub=expected,
                    claimed_machine_pub=own_durable, timeout=timeout,
                )
            except FleetStreamRefused as exc:
                record["attempts"].append({"expected": expected, "refused": exc.reason})
                break                          # the relay refused the slot itself
            except Exception as exc:
                record["attempts"].append(
                    {"expected": expected, "error": f"{type(exc).__name__}: {exc}"[:200]})
                continue
            rtt_ms = int((time.monotonic() - started) * 1000)
            with contextlib.suppress(Exception):
                await channel.close()
            record.update(ok=True, durable_peer=expected, handshake_ms=rtt_ms)
            break
        results.append(record)
    return {"ok": all(r["ok"] for r in results) and bool(results),
            "own_slot": own_slot, "own_durable": own_durable,
            "slots": len(slots), "locators": len(slot_owner),
            "results": results}

#: Delegated relay pulls, by operation id (auto-ew9wf). In memory and
#: process-local by design: the DASHBOARD owns the controller and mints the
#: id, this process only executes what it was told. Nothing here decides which
#: peer to pull, so this map is never a second peer selector.
_RELAY_PULLS: dict = {}

#: Finished jobs are kept this long so a poller that arrives late still learns
#: the outcome rather than "unknown operation", which is indistinguishable
#: from "never started".
RELAY_PULL_RETENTION_S = 300.0


def _reap_relay_pulls(now: float) -> None:
    for operation_id, job in list(_RELAY_PULLS.items()):
        done_at = job.get("done_at")
        if done_at is not None and (now - done_at) > RELAY_PULL_RETENTION_S:
            _RELAY_PULLS.pop(operation_id, None)


class PeerSlotError(ConnectionError):
    """Why :func:`resolve_peer_slot` found no slot, as a typed ``reason``:
    ``unarmed`` (this process holds no fleet runtime), ``peer-not-in-roster``
    or ``destination-slot-absent`` (the relay lists no slot for the peer).
    A ConnectionError still, so every existing caller reads it unchanged."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


async def resolve_peer_slot(connector, runtime, peer_machine_pub: str, *,
                            locator: Optional[Mapping] = None,
                            timeout: float = 10.0) -> tuple:
    """The peer's exact serving slot, and where the answer came from.

    Returns ``((persona_pub, machine), source)``. Slot resolution belongs on
    THIS side of the socket: the relay connection is here, and the dashboard
    knows a peer by its durable roster key, not by which slot that peer
    happens to be serving under right now.

    Two sources, and the source is RETURNED rather than assumed so the
    telemetry row records which one answered:

    ``descriptor`` -- the peer's own signed relay locator (auto-e38g4), which
    is the only source that can name an ORG-scope slot, where the serving key
    is a distinct per-org key and the durable-key equality below is false.

    ``org-slots`` -- the relay's live slot list matched by durable key.
    Correct for personal scope, where the serving key IS the durable key.

    A locator is a HINT and is checked against the live list rather than
    trusted in place of it. The list is being fetched on this path anyway, so
    the check costs nothing, and it means a locator left over from a connector
    that has since moved slots falls back to the equality instead of sending a
    pull at a slot the relay no longer has.

    Neither source is authority and neither pretends to be: they only narrow
    which slot to dial. The fleet handshake still proves WHO, exactly as on
    the direct path.
    """
    scheduler = getattr(runtime, "scheduler", None)
    if scheduler is None:
        raise PeerSlotError("unarmed", "this process is not armed for fleet sync")
    authenticator = scheduler.authenticator
    active = resolve_roster(
        authenticator._roster_entries(), anchor_root_pub=authenticator.root_pub)
    if peer_machine_pub not in active:
        # The roster says who is a peer (contract §1). A slot for a machine
        # the roster does not carry is not a peer's slot.
        raise PeerSlotError(
            "peer-not-in-roster",
            f"peer {peer_machine_pub[:12]} is not in the active roster")
    slots = await list_org_slots(connector, timeout=timeout)
    own = (getattr(connector, "serving_slot", None) or {}).get("machine")
    wanted = None
    if isinstance(locator, Mapping):
        persona, named = (
            locator.get("persona_pub"), locator.get("serving_machine_pub"))
        if persona and named and named != own:
            wanted = (persona, named)
    for slot in slots:
        machine = slot.get("machine")
        if not machine or machine == own:
            continue
        if wanted is not None and (slot.get("persona_pub"), machine) == wanted:
            return wanted, "descriptor"
    for slot in slots:
        machine = slot.get("machine")
        if not machine or machine == own:
            continue
        if machine == peer_machine_pub:
            # PERSONAL-SCOPE IDENTITY: the serving key equals the durable
            # roster key here, so a slot can be matched by durable key. That
            # stops being true for org scopes, which carry distinct per-org
            # serving keys since 76d61b5 — there the slot must come from the
            # peer's descriptor locator (auto-e38g4), not from this equality.
            # Correct today, invisible tomorrow, so it is named.
            return (slot.get("persona_pub"), machine), "org-slots"
    # A peer whose slot the relay does not report is not reachable by relay
    # right now. Say which peer, rather than returning an empty slot that
    # would fail later as a confusing handshake mismatch.
    raise PeerSlotError(
        "destination-slot-absent",
        f"the relay reports no serving slot for peer {peer_machine_pub[:12]}")


#: A pull is given up only when it stands still: no frame arrived and nothing
#: was applied for this long. Above the longest silence its own stream allows
#: (FleetSyncRuntimeConfig.pull_first_frame_allowance_s), which ends it first.
#: How long it has run says nothing: a first copy may take hours.
PULL_STALLED_S = 960.0
#: The dashboard follows a pull this long, then leaves it running and goes on
#: with its other organizations; it looks in on it every round.
PULL_FOLLOW_S = 60.0
#: How long the connector may leave the question how a pull stands unanswered.
STATUS_UNANSWERED_S = 120.0


async def start_relay_pull(connector, runtime, *, peer_machine_pub: str,
                           scope: str, operation_id: str,
                           persona_pub: str | None = None,
                           machine: str | None = None,
                           locator: Optional[Mapping] = None,
                           org_scope: str | None = None,
                           timeout: float = 10.0,
                           body: str = "pull-scope",
                           job_args: Optional[Mapping] = None) -> dict:
    """Begin one delegated scope pull over the relay; return immediately.

    *body* ``"fetch-object"`` runs a shared-folder object job on the same
    operation instead (``fleet_transfer.relay_object_job``: ask the holder
    and/or fetch the object over this operation's one channel), with
    *job_args* from the dashboard; its progress and result are read back
    through :func:`relay_pull_status` like a pull's state.

    A pull runs for minutes and the control protocol is one request/reply, so
    holding the loopback connection open for the duration would tie the
    dashboard's control socket to the transfer. The op returns a job id and
    the caller polls :func:`relay_pull_status`.

    The operation id is the DASHBOARD's, minted by the peer path controller
    that decided to fall back. Re-submitting a live id returns the existing
    job rather than starting a second one: that is the one-open-per-operation
    promise auto-ieh3l made auto-fh2nv, enforced here as well as at the relay,
    so a retry storm cannot be created by a caller that lost its reply.
    """
    scheduler = getattr(runtime, "scheduler", None)
    if scheduler is None:
        return {"ok": False, "error_kind": "not-armed",
                "error": "this process is not armed for fleet sync"}
    now = time.monotonic()
    _reap_relay_pulls(now)
    existing = _RELAY_PULLS.get(operation_id)
    if existing is not None:
        return {"ok": True, "operation_id": operation_id,
                "state": existing["state"], "duplicate": True}

    org_channel = None
    if org_scope:
        # An org co-member: the slot is the caller's (the relay listed it)
        # and the hello is the org's. The personal roster has no say here.
        org_channel = scheduler._org_channels().get(org_scope)
        if org_channel is None:
            return {"ok": False, "error_kind": "no-org-channel",
                    "error": f"this process holds no org sync channel for {org_scope}"}
        if persona_pub is None or machine is None:
            return {"ok": False, "error_kind": "no-slot",
                    "error": "an org pull names the slot the relay listed"}
    slot_source = "caller"
    if persona_pub is None or machine is None:
        try:
            (persona_pub, machine), slot_source = await resolve_peer_slot(
                connector, runtime, peer_machine_pub,
                locator=locator, timeout=timeout,
            )
        except Exception as exc:
            return {"ok": False, "error_kind": "no-slot",
                    "error": f"{type(exc).__name__}: {exc}"}

    if body not in ("pull-scope", "fetch-object"):
        return {"ok": False, "error_kind": "invalid-args",
                "error": f"unknown relay job body {body!r}"}
    # ONE PULL PER COMPUTER AND ORGANIZATION. A first copy runs for hours, and
    # a dashboard that restarts asks again under a new id. A second pull would
    # load the same stretch beside the first, so the caller is given the
    # running one to follow. One that is dead ends itself, by the bound on its
    # stream's silence; one that stands still in any other way is ended here
    # and leaves the place. Nothing waits between this and the job below.
    asked_for = (peer_machine_pub, scope, org_scope)
    if body == "pull-scope":
        for running_id, running in _RELAY_PULLS.items():
            if running["done_at"] is None and running.get("asked_for") == asked_for:
                if now - running["moved_at"] > PULL_STALLED_S:
                    running["task"].cancel()
                    continue
                return {"ok": True, "operation_id": running_id,
                        "state": "running", "duplicate": True}
    job: dict = {"state": "running", "started_at": now, "done_at": None, "moved_at": now,
                 "scope": scope, "peer": peer_machine_pub,
                 "slot_source": slot_source, "body": body,
                 "asked_for": asked_for if body == "pull-scope" else None}
    _RELAY_PULLS[operation_id] = job

    def moved(received: int) -> None:
        job["moved_at"] = time.monotonic()
        job["progress"] = {"done": received}

    async def _run() -> None:
        try:
            if body == "fetch-object":
                from tools.network.fleet_transfer import relay_object_job

                await relay_object_job(
                    scheduler, connector, peer_machine_pub,
                    org_channel=org_channel,
                    relay_slot=(persona_pub, machine),
                    operation_id=operation_id,
                    args=dict(job_args or {}), job=job,
                )
            else:
                await scheduler._pull_scope(
                    peer_machine_pub, (), scope,
                    org_channel=org_channel,
                    relay_slot=(persona_pub, machine),
                    relay_connector=connector,
                    relay_operation_id=operation_id,
                    on_progress=moved,
                )
        except asyncio.CancelledError:
            job["state"], job["error"] = "failed", "the pull was ended"
            raise
        except Exception as exc:
            job["state"] = "failed"
            job["error"] = f"{type(exc).__name__}: {exc}"[:400]
            # Carry the carrier's own taxonomy through untouched when it is
            # there: the dashboard's controller decides stand-down vs retry vs
            # stop from these, and flattening them here would make that
            # decision impossible on the far side of the socket.
            for field in ("reason", "pair_id", "code"):
                value = getattr(exc, field, None)
                if value is not None:
                    job[field] = value
        else:
            job["state"] = "done"
        finally:
            job["done_at"] = time.monotonic()

    job["task"] = asyncio.create_task(_run())
    return {"ok": True, "operation_id": operation_id, "state": "running"}


def relay_pull_status(operation_id: str) -> dict:
    """What became of a delegated pull. Unknown ids are reported as unknown
    rather than as failure: they are different facts and the caller responds
    to them differently."""
    _reap_relay_pulls(time.monotonic())
    job = _RELAY_PULLS.get(operation_id)
    if job is None:
        return {"ok": False, "error_kind": "unknown-operation",
                "error": "no such relay pull on this connector"}
    reply = {"ok": True, "operation_id": operation_id, "state": job["state"],
             "scope": job["scope"], "slot_source": job.get("slot_source")}
    for field in ("error", "reason", "pair_id", "code", "progress", "result"):
        if field in job:
            reply[field] = job[field]
    if job["state"] == "running" and job["body"] == "pull-scope":
        reply["idle_s"] = time.monotonic() - job["moved_at"]
    return reply


def relay_pull_delegate(control, *, locator_for=None, poll_interval: float = 2.0,
                        deadline: float = PULL_STALLED_S, follow_for: float = PULL_FOLLOW_S):
    """The dashboard's half of the relay fallback (auto-ew9wf).

    Returns an async callable the scheduler invokes when every direct address
    for a peer has failed. It does not dial: `fleet_relay_connect` needs the
    adapter in the CONNECTOR process, so this sends the personal connector an
    operation and polls for its outcome.

    The controller stays here. This side decided the peer and minted the
    operation id; the connector is told, never choosing — so there is still
    exactly one opener per peer on this machine.

    A failure is RAISED with the carrier's own fields attached rather than
    returned flat, because the caller maps reason/pair_id/code onto three
    different decisions. Flattening would turn losing a race into a retry.

    *deadline* is how long a pull may stand still, never how long it may run.
    One that still moves after *follow_for* is left to the connector:
    ``{"outcome": "running", "operation_id": …}``, and ``delegate.running``
    says later whether it still does.

    *control* ``(org, op, args, timeout=) -> reply`` reaches the process that
    holds the connector: the dashboard's connector control socket
    (fleet_enrollment_routes), or the host service's own connectors
    (tools/fleet/hostsvc/fleet_runtime.py). *locator_for(peer_machine_pub)*
    is the peer's verified relay locator, or None.
    """

    class RelayPullFailed(Exception):
        def __init__(self, message, *, reason=None, pair_id=None, code=None):
            super().__init__(message)
            self.reason = reason
            self.pair_id = pair_id
            self.code = code

    async def delegate(*, peer_machine_pub: str, scope: str,
                       operation_id: str, org: str = "personal",
                       slot: "tuple[str, str] | None" = None,
                       job: "dict | None" = None, on_progress=None):
        # *job*: a shared-folder object body for the same operation
        # (fleet_transfer: ask a holder and/or fetch the object) instead of
        # a scope pull. Same job table, same status poll; its progress goes
        # to *on_progress*, and while bytes keep arriving the deadline is a
        # silence bound rather than a total (a large object over one relay
        # channel takes longer than any scope pull).
        # A personal peer is reached through the personal connector; an org
        # co-member through THAT org's connector, whose tunnel is on the
        # org's relay. Same op, same job, same engine on the far side.
        def _control(op, args, timeout=30.0):
            return control(org, op, args, timeout=timeout)

        args = {"peer_machine_pub": peer_machine_pub, "scope": scope,
                "operation_id": operation_id}
        # No organization's channel lies between a person's own computers.
        if org != "personal":
            args["org_scope"] = org
            if slot is not None:
                args["persona_pub"], args["machine"] = slot[0], slot[1]
        # The peer's verified relay locator, when this machine has one
        # (auto-e38g4). Absent, the connector resolves the slot from the
        # relay's live list exactly as before.
        if locator_for is not None:
            with contextlib.suppress(Exception):
                locator = locator_for(peer_machine_pub)
                if locator:
                    args["locator"] = locator
        if job is not None:
            args["job"] = job
        started = await asyncio.to_thread(
            _control, "fleet-relay-fetch" if job is not None else "fleet-relay-pull",
            args,
        )
        if not (isinstance(started, dict) and started.get("ok") is True):
            detail = (started or {}).get("error") if isinstance(started, dict) else started
            raise RelayPullFailed(f"relay pull refused: {detail!r}")
        # The connector's answer names the operation to follow: another than
        # ours when the same pull is running already.
        operation_id = str(started.get("operation_id") or operation_id)

        loop = asyncio.get_running_loop()
        stop_at = loop.time() + deadline
        leave_at = loop.time() + follow_for
        seen_done = None
        answered_at = loop.time()
        while True:
            await asyncio.sleep(poll_interval if job is None
                                else min(poll_interval, 0.5))
            try:
                status = await asyncio.to_thread(
                    _control, "fleet-relay-pull-status",
                    {"operation_id": operation_id},
                )
            except Exception as exc:
                # A busy connector answers late; the pull goes on meanwhile.
                if loop.time() - answered_at > STATUS_UNANSWERED_S:
                    raise RelayPullFailed(
                        f"the connector no longer says how the relay pull stands: {exc}") from exc
                continue
            answered_at = loop.time()
            if not isinstance(status, dict):
                raise RelayPullFailed(f"relay pull status unreadable: {status!r}")
            progress = status.get("progress")
            if job is not None and isinstance(progress, dict):
                if progress.get("done") != seen_done:
                    seen_done = progress.get("done")
                    stop_at = loop.time() + deadline
                if on_progress is not None:
                    with contextlib.suppress(Exception):
                        on_progress(progress)
            state = status.get("state")
            if state == "done":
                done = {"outcome": "ok", "channel": "relay",
                        "slot_source": status.get("slot_source")}
                if job is not None:
                    done["result"] = status.get("result")
                return done
            if state == "failed":
                raise RelayPullFailed(
                    status.get("error") or "relay pull failed",
                    reason=status.get("reason"),
                    pair_id=status.get("pair_id"),
                    code=status.get("code"),
                )
            if status.get("ok") is False:
                # Unknown operation: the connector restarted mid-pull, or
                # retention expired. Distinct from failure and not retried
                # under the same id — the controller mints a fresh one.
                raise RelayPullFailed(
                    f"relay pull is not known to the connector: "
                    f"{status.get('error_kind')}")
            if job is None and "idle_s" in status:
                if status["idle_s"] > deadline:
                    raise RelayPullFailed(
                        f"relay pull stood still for {deadline:.0f}s")
                if loop.time() >= leave_at:
                    return {"outcome": "running", "channel": "relay",
                            "operation_id": operation_id}
            elif loop.time() >= stop_at:
                raise RelayPullFailed(
                    f"relay {'pull' if job is None else 'fetch'} made no progress for {deadline:.0f}s")

    async def running(org: str, operation_id: str) -> bool:
        """Whether a pull left to the connector still runs and moves."""
        try:
            status = await asyncio.to_thread(
                control, org, "fleet-relay-pull-status",
                {"operation_id": operation_id}, timeout=30.0)
        except Exception:
            return False            # asking for the pull anew joins it if it runs
        return (isinstance(status, dict) and status.get("state") == "running"
                and status.get("idle_s", deadline) < deadline)

    delegate.running = running
    return delegate
