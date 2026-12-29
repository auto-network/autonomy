"""Operator Dashboard API for machine-neutral fleet enrollment.

The browser owns every personal-root signature.  These routes register its
signed invitation, display pending public requests, and verify the two signed
approval records.  They never accept a root seed or signing key.  Approval and
decline require the human Dashboard session cookie; a session bearer can
authenticate an API caller but cannot exercise personal-root authority.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sqlite3
import time

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import (
    api_auth,
    fleet_enrollment_service,
    identity_routes,
    link_serving,
    link_serving_supervisor,
    org_storage_delegate,
    removed_computers,
    unlock_routes,
)
from tools.graph.db import _org_db_path
from tools.network import (
    fleet_descriptor,
    fleet_invite,
    fleet_relay_sync,
    fleet_runtime,
    fleet_roster,
    fleet_sync_scheduler,
    fleet_tunnel_server,
    machine_boot,
)
from tools.network.fleet_enrollment_client import FleetJoinStateStore

logger = logging.getLogger(__name__)


def _operator_required(request: Request) -> JSONResponse | None:
    if unlock_routes.session_from_request(request) is None:
        return JSONResponse(
            {
                "ok": False,
                "error": (
                    "fleet enrollment approval requires an unlocked human "
                    "Dashboard session"
                ),
            },
            status_code=401,
        )
    return None


async def register_invite(request: Request) -> JSONResponse:
    denied = _operator_required(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    expected = {"org", "target_uuid", "grant_token", "invite"}
    if not isinstance(body, dict) or set(body) != expected:
        return JSONResponse(
            {"ok": False, "error": f"body must carry exactly {sorted(expected)}"},
            status_code=400,
        )
    org = body["org"]
    token = body["grant_token"]
    if not isinstance(org, str) or not org:
        return JSONResponse({"ok": False, "error": "org must be a non-empty slug"}, status_code=400)
    try:
        invite = fleet_invite.FleetInvite.from_dict(body["invite"])
        fleet_invite.verify(invite)
        personal = identity_routes._personal_member()
        anchor = (personal.payload if personal is not None else {}).get("root_pub")
        if not isinstance(anchor, str) or invite.personal_root_pub != anchor:
            raise ValueError("invite is not anchored to the stored personal identity")
        grant = link_serving.check_grant(token, org=org, now=time.time())
        if (
            grant is None
            or grant.get("target_type") != "fleet:join"
            or grant.get("target_uuid") != body["target_uuid"]
        ):
            raise ValueError("grant is unavailable or is not this fleet invitation")
        fleet_enrollment_service.FleetEnrollmentStore().register_invite(
            target_uuid=body["target_uuid"],
            grant_token=token,
            invite=invite,
        )
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({
        "ok": True,
        "target_uuid": body["target_uuid"],
        "invite_id": invite.invite_id,
        "rendezvous": invite.rendezvous,
    })


async def pending_requests(request: Request) -> JSONResponse:
    denied = _operator_required(request)
    if denied is not None:
        return denied
    target_uuid = request.query_params.get("target_uuid")
    try:
        rows = fleet_enrollment_service.FleetEnrollmentStore().list_pending(
            target_uuid
        )
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({
        "ok": True,
        "requests": [
            {
                "request_id": row.request_id,
                "target_uuid": row.target_uuid,
                "request": row.request.to_dict(),
                "channel_binding": row.channel_binding,
                "verification_code": row.verification_code,
                "status": row.status,
                "source_approval_id": row.source_approval_id,
                "last_error_code": row.last_error_code,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }
            for row in rows
        ],
    })


def _local_completion_state():
    state = FleetJoinStateStore()
    recovery = state.latest_any()
    if recovery is None:
        return state, None, None
    return state, recovery, state.load_delivery(recovery.request_id)


def _runtime_context() -> tuple[str, fleet_roster.RosterEntry] | None:
    machine_id_value = machine_boot.machine_id(org="machine")
    root_pub = fleet_tunnel_server._personal_root_pub()
    if machine_id_value is None or root_pub is None:
        return None
    entry = fleet_roster.own_entry(
        machine_id_value, anchor_root_pub=root_pub, org=None
    )
    if entry is None:
        return None
    return root_pub, entry


def drop_spent_requests(state: FleetJoinStateStore) -> None:
    """Remove unanswered requests of a computer that has joined already.

    It has joined when it holds its own machine id and that id stands, signed
    by the person of this computer and not revoked, on the roster. Anything
    less, or anything unreadable, leaves every request where it is; one that
    holds a delivery stays in any case."""
    try:
        joined = _runtime_context() is not None
    except Exception:
        logger.warning("whether this computer has joined is unknown; its requests stay", exc_info=True)
        return
    if joined and (gone := state.clear(undelivered_only=True)):
        logger.info("removed %d unanswered request(s): this computer has joined", gone)


def _ensure_fleet_catalog(machine_pub: str) -> None:
    """Activate authored personal-DB capture under the durable machine id."""
    from tools.graph.db import GraphDB
    from tools.network.fleet_sync.compaction import WatermarkError

    path = _org_db_path("personal")
    GraphDB.close_pooled_path(path)
    db = GraphDB(path, attach_fleet_sync=False)
    try:
        already_active = db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='trigger' "
            "AND name LIKE 'fleet_sync_%' LIMIT 1"
        ).fetchone() is not None
        if not already_active:
            try:
                db.migrate_fleet_sync_catalog(machine_pub)
            except WatermarkError as exc:
                if "capture triggers present" not in str(exc):
                    raise
        db.activate_fleet_sync_writers(machine_pub)
    finally:
        db.close()


def _reachability_binding():
    """The personal org's registry binding (registry_url + org_uuid), or None.

    None until the personal org has published/registered on auto.network; then
    reachability discovery is available and the browser mints a reachability cert.
    """
    try:
        from tools.dashboard import registration_choice
        from tools.dashboard.link_approvals import _load_binding

        # A person who declined registering announces nothing to the
        # registry, binding or not (auto-m2op1).
        if not registration_choice.registry_enabled():
            return None
        binding, _err = _load_binding(None)
        return binding
    except Exception:
        return None


def reachability_signer():
    """What this machine asks the registry with (``ReachabilityCache.signer``),
    or None before the first unlock."""
    return _reachability_cache.signer() if _reachability_cache is not None else None


def _fleet_advertise_addrs():
    """This machine's externally-reachable sync-listener URLs.

    The ``autonomy.machine.fleet-direct`` row is the durable source; the
    ``AUTONOMY_FLEET_ADVERTISE_ADDRS`` environment variable (comma-separated
    ws/wss URLs) is still unioned in. Read fresh on every reachability
    refresh, so a row written after unlock is announced within one interval.
    """
    from tools.network import fleet_direct_config

    return fleet_direct_config.advertise_addrs()


#: The live ReachabilityCache of the most recent runtime activation, kept so
#: the fleet verdict can report announce/discovery state without forcing a
#: registry round trip.
_reachability_cache = None

#: Monotonic count of runtime activations in THIS dashboard process
#: (auto-e38g4). Contract graph://7ed8a519-356 §5 orders the startup: cache the
#: latest desired generation, arm the connector, wait for its hello, then
#: publish the descriptor built from the slot it reports -- and "a late
#: acknowledgment for an older generation cannot publish its descriptor".
#:
#: The connector's own instance token cannot be that fence: it is 128 random
#: bits per process, an identity with no order, so it can say "different" but
#: never "older". This counter is the ordered thing, and it is the dashboard's
#: because the dashboard is what decides a new runtime is desired.
_runtime_generation = 0
#: Scope and expiry of each process delegation the last activation installed
#: (public facts only; no key material). Reported by GET /api/fleet/runtime.
_active_delegations: list[dict] = []


def _serving_slot_locator():
    """This machine's relay locator from the LIVE connector, or None.

    Called by the ReachabilityCache on each refresh, off the event loop. The
    four semantic fields come from the connector process that is actually
    connected -- not from this dashboard's registry binding, which may have
    been re-pointed since that connector was launched.

    Returns None, never raises, on every one of: no connector provisioned, a
    connector whose tunnel hello has not completed, a reply missing a field,
    and a stale generation. None means the descriptor carries no locator, which
    per contract §6 makes the relay and pre-ICE paths unavailable and leaves
    direct addresses untouched. A locator is never fabricated to fill the gap.
    """
    from tools.network import fleet_personal_reachability

    desired = _runtime_generation
    try:
        reply = link_serving_supervisor.control(
            "personal", "connector-status", {}, timeout=5.0
        )
    except Exception:
        return None
    if not (isinstance(reply, dict) and reply.get("ok") and reply.get("serving")):
        # `serving` is the connector's own `connected` event: the tunnel hello
        # has completed and the relay has filed this slot. Publishing before
        # that would advertise a slot no peer can pair with.
        return None
    if _runtime_generation != desired:
        # A newer activation started while this round trip was in flight, so
        # this reply describes the connector of a superseded generation. Its
        # slot may already be gone; publishing it would mint a NEWER descriptor
        # generation carrying an OLDER slot, and peers fence by generation --
        # they would take the dead slot and have no way to be corrected until
        # the content changed again.
        return None
    slot = reply.get("serving_slot") or {}
    persona_pub, serving_machine_pub = slot.get("persona_pub"), slot.get("machine")
    relay_base, org_uuid = reply.get("relay_base"), reply.get("org_uuid")
    if not (persona_pub and serving_machine_pub and relay_base and org_uuid):
        return None
    try:
        # Canonicalize the origin HERE, at the build input, and never in the
        # verifier: normalizing untrusted bytes before checking a signature
        # verifies a body the signer never produced
        # (fleet_personal_reachability's rule, stated in its module docstring).
        relay_base = fleet_personal_reachability.canonical_relay_origin(relay_base)
    except Exception:
        return None
    caps = [c for c in (reply.get("accepted_caps") or []) if isinstance(c, str) and c]
    return {
        "relay_base": relay_base,
        "org_uuid": org_uuid,
        "persona_pub": persona_pub,
        "serving_machine_pub": serving_machine_pub,
        "capabilities": caps[:fleet_descriptor.MAX_CAPABILITIES],
    }


def _fleet_env_peers():
    """Manual peer map from ``AUTONOMY_FLEET_PEERS`` (machine_pub -> ws urls).

    Supplements/overrides registry discovery, so peers can be supplied before the
    personal org registers and stay operator-overridable.
    """
    raw = os.environ.get("AUTONOMY_FLEET_PEERS")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for pub, urls in data.items():
        if isinstance(pub, str) and isinstance(urls, (list, tuple)):
            cand = [u for u in urls if isinstance(u, str) and u]
            if cand:
                out[pub] = cand
    return out


def _reachability_peer_addresses(credential, root_pub, *, pull_direct=True):
    """Build the scheduler's peer_addresses: registry discovery + env override.

    ``pull_direct=False`` keeps the cache refreshing (this machine still
    announces itself and still discovers peers for the verdict) but hands
    the scheduler no addresses, so this dashboard never pulls over direct.

    A throttled ReachabilityCache announces this machine and resolves roster
    peers via node:announce/node:lookup (using the credential's machine key +
    reachability cert). When those are absent (org unregistered) the cache yields
    {}; AUTONOMY_FLEET_PEERS is unioned on top either way.
    """
    global _reachability_cache
    from tools.network import fleet_direct_config, fleet_reachability

    cache = fleet_reachability.ReachabilityCache(
        binding_getter=_reachability_binding,
        machine_key_getter=lambda: credential.machine_key,
        cert_getter=lambda: credential.reachability_cert,
        roster_getter=lambda: list(
            fleet_roster.resolve(
                fleet_roster.load_entries(org=None), anchor_root_pub=root_pub
            ).keys()
        ),
        advertise_addrs=_fleet_advertise_addrs,
        # The serving slot this machine's connector actually holds, read
        # fresh each refresh (auto-e38g4). A connector that completes its
        # hello minutes after this activation fills the descriptor's relay
        # locator on the next announce with no re-arm.
        relay_locator=_serving_slot_locator,
        # Off the event loop: a due refresh runs on its own thread and the
        # scheduler gets the last map at once (auto-8dw0w).
        background=True,
    )
    _reachability_cache = cache

    def peers():
        merged = dict(cache.peers())
        merged.update(_fleet_env_peers())
        # RE-READ the row, do not close over the value. The scheduler calls
        # this every iteration, so the only reason a pull_direct change needed
        # a re-arm was that the answer was frozen at arm time.
        #
        # Live on home 2026-09-10: the operator authorized the flip to True,
        # host-0906-222509 wrote the row at 02:00:25Z, and nothing dialled —
        # every armed process had captured False seconds to minutes earlier
        # (connectors 02:00:03, the dashboard puller 01:39:25). No failed dial,
        # no candidate error: the scheduler simply held an empty address list
        # and no amount of polling could change it. A durable Setting the
        # operator changes and that silently does not apply is the same defect
        # class as the rest of tonight, and it is worse here because the
        # symptom is silence.
        #
        # The read is a local Settings lookup on a ~13s cycle. A failure to
        # read must not strand the tier either way, so it falls back to the
        # value captured at arm time.
        try:
            allow_direct = fleet_direct_config.load().pull_direct
        except Exception:
            allow_direct = pull_direct
        if not allow_direct:
            return {}
        return merged

    return peers


def _relay_pull_delegate(poll_interval: float = 2.0, **bounds):
    """The dashboard's half of the relay fallback (auto-ew9wf):
    ``fleet_relay_carrier.relay_pull_delegate`` over this dashboard's
    connector control socket, with peers' verified relay locators from the
    reachability cache (auto-e38g4)."""
    from tools.dashboard import link_serving_supervisor
    from tools.network.fleet_relay_carrier import relay_pull_delegate

    def control(org, op, args, timeout=30.0):
        return link_serving_supervisor.control(org, op, args, timeout=timeout)

    def locator_for(peer_machine_pub):
        if _reachability_cache is None:
            return None
        return _reachability_cache.relay_locators().get(peer_machine_pub)

    delegate = relay_pull_delegate(control, locator_for=locator_for,
                                   poll_interval=poll_interval, **bounds)

    async def personal_relay_follows_choice(**kwargs):
        # The personal relay is the registry's: a person who declined
        # registering gets no personal relay fallback and no failure for it
        # (None is "no relay outcome" to the scheduler). An organization's
        # relay belongs to that organization's registration (auto-m2op1).
        from tools.dashboard import registration_choice

        if kwargs.get("org", "personal") == "personal" \
                and not await asyncio.to_thread(registration_choice.registry_enabled):
            return None
        return await delegate(**kwargs)

    personal_relay_follows_choice.running = delegate.running
    return personal_relay_follows_choice


def _store_runtime_credential(complete: dict) -> None:
    """Seal the COMPLETE runtime credential into this machine's audited vault
    (graph://67d0aa5f-885 D3): row ``fleet-runtime`` of
    ``autonomy.machine.vault.audited``, one canonical JSON string, sealed
    cold to the operator's audited delegate recipient and opened unattended
    once the vault is warm. Replaces the hand-carried
    ``fleet-dashboard-runtime.<uuid>.json`` ramfs file (auto-5er0n): the
    vault's own warmth already crosses a hot reload in ramfs, so a second
    carrier for this one credential bought nothing. A write failure logs and
    never fails an activation that otherwise succeeded."""
    from tools.graph import settings_ops
    from tools.graph.schemas.machine_vault import (
        MACHINE_VAULT_AUDITED_REVISION, MACHINE_VAULT_AUDITED_SET_ID,
        RUNTIME_CREDENTIAL_KEY,
    )

    try:
        settings_ops.write_by_key(
            MACHINE_VAULT_AUDITED_SET_ID, MACHINE_VAULT_AUDITED_REVISION,
            RUNTIME_CREDENTIAL_KEY,
            {"value": json.dumps(complete, sort_keys=True)}, org="machine",
        )
    except Exception:
        logging.getLogger(__name__).warning(
            "the runtime credential could not be sealed into the machine vault; "
            "this activation stands, but a restart of this process will not "
            "re-arm without a new activation", exc_info=True,
        )


def _load_runtime_credential() -> "tuple[dict | None, str | None]":
    """``(payload, None)`` when the vaulted credential opened; ``(None,
    reason)`` otherwise, with *reason* one of ``"absent"`` (no row: this
    machine has never activated) or the vault's own refusal text (the row
    exists but this process cannot open it yet)."""
    from tools.graph import settings_ops
    from tools.graph.schemas.machine_vault import (
        MACHINE_VAULT_AUDITED_SET_ID, RUNTIME_CREDENTIAL_KEY,
    )

    rows = {
        s.key: s for s in settings_ops.read_set(
            MACHINE_VAULT_AUDITED_SET_ID, org="machine",
            key_equals=RUNTIME_CREDENTIAL_KEY,
        )
    }
    row = rows.get(RUNTIME_CREDENTIAL_KEY)
    if row is None:
        return None, "absent"
    if row.vault_error is not None or row.payload is None:
        return None, (row.vault_error.message if row.vault_error else "no payload")
    return json.loads(row.payload["value"]), None


def _sync_org_targets() -> list:
    """The organizations the browser mints a ``fleet:sync`` persona
    certificate for at sign-on (org sync's membership half)."""
    from tools.dashboard import org_sync_channels

    try:
        return org_sync_channels.sync_org_targets()
    except Exception:
        return []


def serving_org_targets() -> list:
    """Every ORG scope this machine is provisioned to serve, with the two ids
    the browser needs to derive that org's serving machine key (auto-e2ufw):
    the registry ``org_uuid`` and the org's ledger ``genesis_id``.

    Only orgs. The personal scope keeps the fleet machine key as its hello
    identity: its org is the operator's own, so binding it to the operator's
    own fleet key discloses nothing that the roster does not already say, and
    re-keying the one connector that currently carries Fleet sync would be a
    real risk for no gain. Collaborative orgs are the whole point — without
    this, the same physical machine shows one and the same key to every org's
    relay.

    Every failure mode is a skip, not a raise: this list decides what the
    browser is ASKED to derive, and an org that cannot answer here simply
    keeps the behaviour it has today.
    """
    from tools.dashboard import link_serving_supervisor as _sup
    from tools.dashboard.link_approvals import _load_binding
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    targets = []
    try:
        scopes = _sup._discover_startup_orgs()
    except Exception:
        return targets
    for scope in scopes:
        if scope == "personal":
            continue
        try:
            state = _sup.serve_cert_state(scope)
            if state.get("status", "missing") == "missing" and not _sup._is_member_scope(scope):
                continue          # never provisioned to serve — not a fault
            # A member's machine serves every organization it belongs to
            # (link_serving_supervisor._is_member_scope): this same sign-on
            # mints its serving certificate, so its serving seed is minted
            # alongside and the org connector can start armed.
            binding, _err = _load_binding(scope)
            org_uuid = binding.get("org_uuid") if binding else None
            if not org_uuid:
                continue
            path = org_ledger_db_path(scope)
            if not path.exists():
                continue
            with LedgerStore(path) as store:
                genesis_id = store.ledger.genesis_id
            if not genesis_id:
                continue
        except Exception:
            continue
        targets.append({
            "scope": scope,
            "org_uuid": org_uuid,
            "genesis_id": genesis_id,
        })
    return targets


#: The two fields of the complete payload that a CONNECTOR never receives
#: whole: the per-org seed map (each connector gets exactly its own seed,
#: custody ruling 2026-09-02, graph://9cb7d4f4-3a4 comment 65bf2e88-527) and,
#: for the personal connector, nothing per-org at all.
_CONNECTOR_TRIMMED_FIELDS = ("serving_machine_private_seeds", "org_sync_certs")


def connector_cache_payload(complete: dict, *, org_uuid: str | None) -> dict | None:
    """The exact payload ONE connector's warm cache receives, derived from the
    one complete payload the dashboard caches (item 1, 2026-09-20).

    ``org_uuid=None``: the personal connector. Base credential plus the org
    sync certificates. No serving seed of any org.
    ``org_uuid=<registry uuid>``: that org's connector. Base credential plus
    THAT org's serving seed under ``serving_machine_private_seed`` plus the
    org sync certificates. None when the complete payload carries no seed for
    the org (never provisioned to serve it). Never the seed map, never
    another org's seed. Every connector's ``delegation_cert`` is the one
    process delegation, so it carries ``session:control`` beside
    ``fleet:sync`` (graph://7eb29bc8-31a §6.3): a scope cannot be removed
    from one certificate. Only the personal connector installs the
    session-control offer handler and the ctl bridge (link_serving), so an
    org connector holds the scope but never serves or sends session control.

    This is the only place a connector payload is derived; the field set is
    pinned by test_serving_org_arming.py.
    """
    base = {k: v for k, v in dict(complete).items() if k not in _CONNECTOR_TRIMMED_FIELDS}
    certs = complete.get("org_sync_certs") or {}
    if certs:
        base["org_sync_certs"] = certs
    if org_uuid is None:
        return base
    seed = (complete.get("serving_machine_private_seeds") or {}).get(org_uuid)
    if not isinstance(seed, str) or not seed:
        return None
    base["serving_machine_private_seed"] = seed
    return base


def _arm_connector_caches(
    complete: dict, *, personal_org_uuid: str | None, arm_personal: bool,
) -> None:
    """ONE writer for every connector's warm cache, from the ONE complete
    payload (operator ruling 2026-09-20, item 3 of the credential fixes).

    Until 2026-09-20 two functions trimmed the payload independently, and
    the trims were the bugs: the personal connector was never pre-armed
    (30 h without the direct listener, 2026-09-16/17, graph://1418ca10-588)
    and the dashboard's own copy dropped the seeds. Now every cache is
    derived by connector_cache_payload from the same complete dict the
    dashboard caches for itself.

    Why the cache is written before any socket publish: since bc79dc9a a
    keyless connector exits before it opens its control socket, so the file
    the launch path reads is the only thing that can arm a connector that is
    not up (graph://1418ca10-588 D1, D4). The per-org socket publish that
    follows is the live-rotation fast path for a connector already running
    and is best-effort. The personal connector's publish stays in
    _activate_runtime with its own error handling.

    ``arm_personal``: the personal connector runs only where serving is
    permitted; org connectors arm regardless, because the org tunnels are a
    different question from who carries Fleet sync. A cache write failure
    logs and never fails the activation; one org's failure never strands
    the next.
    """
    logger = logging.getLogger(__name__)
    if arm_personal and personal_org_uuid:
        personal = connector_cache_payload(complete, org_uuid=None)
        try:
            cache = fleet_relay_sync.FleetRuntimeWarmCache(personal_org_uuid)
            cache.store(personal)
            # WARNING like the connector's own "re-armed from the warm cache":
            # the file is what the next launch reads, and a node whose log
            # shows connectors exiting UNARMED must show whether this ran.
            logger.warning("personal serving connector cache armed at %s", cache.path)
        except Exception:
            logger.warning(
                "could not arm the warm cache for the personal serving connector "
                "(%s); it will only arm over the control socket if it is already up",
                personal_org_uuid, exc_info=True,
            )
    for target in serving_org_targets():
        org_payload = connector_cache_payload(complete, org_uuid=target["org_uuid"])
        if org_payload is None:
            continue
        try:
            fleet_relay_sync.FleetRuntimeWarmCache(target["org_uuid"]).store(org_payload)
        except Exception:
            logger.warning(
                "could not arm the warm cache for serving org %s",
                target["scope"], exc_info=True,
            )
            continue
        try:
            fleet_relay_sync.publish_connector_runtime(org_payload, org=target["scope"])
        except Exception as exc:
            logger.info(
                "serving org %s is not running yet; it will arm from the warm "
                "cache on its next launch (%s)", target["scope"], exc,
            )


def rearm_local_runtime_from_vault() -> bool:
    """Replay the Dashboard's Fleet runtime credential from this machine's
    audited vault (graph://67d0aa5f-885 D3).

    Returns ``False`` when no credential is vaulted (this machine has never
    activated), when the row exists but this process cannot open it yet (the
    delegate is not warm: run again after the vault restore, which is why the
    startup and activation paths both call this AFTER
    ``restore_vault_across_hot_reload``), or when the replay itself fails (a
    stale credential). Otherwise replays the RAW browser payload through
    :func:`_activate_runtime` and returns ``True``.

    Replaying the raw payload rather than a reconstructed credential is
    deliberate: ``_activate_runtime`` re-runs ``from_browser_payload``, which
    verifies the payload against the current ``personal_root_pub`` and the live
    roster entries, so a stale or de-rostered payload fails to activate instead
    of arming the machine with a credential the fleet no longer accepts. The
    replay does not re-seal what it just opened (``persist_credential=False``).
    Every outcome is logged at WARNING so an unarmed machine is diagnosable.
    """
    log = logging.getLogger(__name__)
    try:
        payload, reason = _load_runtime_credential()
    except Exception:
        log.warning(
            "fleet runtime replay: the machine vault could not be READ; this "
            "machine stays unarmed until a new activation", exc_info=True)
        return False
    if payload is None:
        if reason == "absent":
            log.warning(
                "fleet runtime replay: NO vaulted credential — this machine has "
                "never activated. Connectors start UNARMED until a sign-on "
                "activates it")
        else:
            log.warning(
                "fleet runtime replay: the vaulted credential cannot be opened "
                "in this process yet (%s); retried after the vault restore",
                reason)
        return False
    try:
        _activate_runtime(payload, persist_credential=False)
    except Exception:
        # THE PATH THAT ACTUALLY HAPPENED (2026-09-09). Home activated at
        # 13:54:07Z and every connector generation after it started cold. The
        # caller wraps this whole function in contextlib.suppress(Exception),
        # so a replay that threw — a delegation cert that has since expired,
        # a de-rostered machine — was indistinguishable from one that was
        # never attempted. Four connector restarts, no explanation anywhere.
        log.warning(
            "fleet runtime replay FAILED from the vaulted credential; it is "
            "stale (expired cert or de-rostered machine) and a fresh sign-on "
            "is required. Connectors start UNARMED until then",
            exc_info=True)
        return False
    log.warning(
        "fleet runtime replayed from the machine vault — Fleet sync re-armed "
        "with nobody present")
    return True


def _wake_frontier_advert(scope: str) -> None:
    """Best effort: the org connector may not be up; then its next hello
    advertises anyway."""
    import contextlib as _contextlib
    with _contextlib.suppress(Exception):
        link_serving_supervisor.control(scope, "advertise", {}, timeout=3.0)


def _activate_runtime(
    payload: object,
    *,
    root_pub: str | None = None,
    expected_entry: fleet_roster.RosterEntry | None = None,
    publish_connector: bool | None = None,
    persist_credential: bool = True,
) -> fleet_runtime.FleetRuntimeCredential:
    from tools.network import fleet_sync_telemetry

    # The per-org serving seeds ride ALONGSIDE the credential, not inside it:
    # FleetRuntimeCredential.from_browser_payload takes exactly one scope's
    # material (it accepts the singular serving_machine_private_seed) and
    # rejects unknown keys, so the map is peeled here and each org gets its
    # own single-seed payload built from the same base.
    serving_seeds = {}
    if isinstance(payload, dict) and "serving_machine_private_seeds" in payload:
        payload = dict(payload)
        serving_seeds = payload.pop("serving_machine_private_seeds") or {}

    # §5.1: cache the latest desired generation BEFORE anything is armed, so a
    # locator read that is already in flight for the previous one is fenced out
    # rather than racing this activation's connector.
    global _runtime_generation
    _runtime_generation += 1

    context = _runtime_context() if root_pub is None or expected_entry is None else None
    if context is None and (root_pub is None or expected_entry is None):
        raise fleet_runtime.FleetRuntimeError(
            "this Dashboard has no active Fleet roster identity"
        )
    if context is not None:
        root_pub, expected_entry = context
    assert root_pub is not None and expected_entry is not None
    entries = tuple(fleet_roster.load_entries(org=None))
    binding = _reachability_binding()
    org_uuid = binding.get("org_uuid") if binding else None
    # Per-org ``fleet:sync`` persona certificates (org sync, auto-coea3's
    # membership half) ride alongside the credential too: peeled here for
    # from_browser_payload, kept in the cached copy so a restart re-arms them,
    # and handed to the connector with its copy so its inbound listener can
    # admit co-members.
    from tools.dashboard import org_sync_channels
    org_sync_certs = {}
    if isinstance(payload, dict) and "org_sync_certs" in payload:
        payload = dict(payload)
        org_sync_certs = payload.pop("org_sync_certs") or {}
    if org_uuid is None and isinstance(payload, dict) and (
        "reachability_cert" in payload or "machine_private_seed" in payload
    ):
        # The sign-on mints reachability material under the personal org
        # uuid it registers in the same submission (signon-phases.js); when
        # that registration did not land (registry unreachable), the material
        # cannot be verified against a binding. Activate sync-only rather
        # than refuse the whole credential: the binding step reports its own
        # failure, and the next sign-on re-mints once the org is registered.
        payload = {k: v for k, v in payload.items()
                   if k not in ("reachability_cert", "machine_private_seed")}
        logging.getLogger(__name__).warning(
            "activate_local_runtime: reachability credential delivered before the "
            "personal org binding is registered; activating sync-only (the serving "
            "connector stays UNARMED until a sign-on with the binding registered)",
        )
    credential = fleet_runtime.FleetRuntimeCredential.from_browser_payload(
        payload,
        personal_root_pub=root_pub,
        roster_entries=entries,
        org_uuid=org_uuid,
    )
    org_sync_channels.install(
        org_sync_certs, org_sync_channels.keys_for_serving_seeds(serving_seeds),
    )
    if credential.machine_id != expected_entry.machine_id:
        raise fleet_runtime.FleetRuntimeError(
            "fleet runtime credential names a different local machine"
        )
    global _active_delegations
    _active_delegations = credential.delegations()
    # Carry the Dashboard's OWN copy of this credential across a restart
    # (auto-5er0n). It is held only in process memory otherwise, so every
    # Dashboard restart left the machine unable to pull Fleet sync until a human
    # unlocked again. The raw browser payload is sealed into this machine's
    # audited vault (graph://67d0aa5f-885 D3) and replayed at startup, after
    # the vault restore, by rearm_local_runtime_from_vault(). A write failure
    # must never fail an activation that otherwise succeeded.
    # The cached copy carries EVERYTHING the browser delivered: the base
    # credential plus the per-org serving seeds and the org sync certificates
    # that were peeled above for from_browser_payload. A replay re-runs this
    # function, which peels them again. Until 2026-09-20 the seeds were
    # peeled BEFORE this store, so every dashboard restart re-armed with the
    # certificates and no serving key, no org channel was built, and the
    # persona seal declined every round (operator-ruled fix, session
    # auto-0919-212441).
    cached = dict(payload)
    if org_sync_certs:
        cached["org_sync_certs"] = org_sync_certs
    if serving_seeds:
        cached["serving_machine_private_seeds"] = serving_seeds
    if persist_credential:
        _store_runtime_credential(cached)
    _ensure_fleet_catalog(credential.machine_pub)
    from tools.network import fleet_direct_config

    # The direct tier binds where the machine-local fleet-direct row says.
    # Default (no row) is the historical loopback ephemeral listener, which
    # no peer can dial; a fixed port on a reachable interface plus advertised
    # URLs is what makes direct pulls happen instead of relay pulls.
    direct = fleet_direct_config.load()
    listen_host, listen_port = fleet_direct_config.listener_bind(direct, "dashboard")
    fleet_sync_scheduler.configure_dashboard_fleet_sync(
        fleet_sync_scheduler.FleetSyncRuntimeConfig(
            machine_key=credential.process_key,
            roster_machine_pub=credential.machine_pub,
            delegation_cert=credential.delegation_cert,
            # This computer's own machine key: every organization scope seals
            # its write floor with it, as its own origin and without a
            # certificate.
            own_machine_key=credential.machine_key,
            require_delegation=True,
            personal_root_pub=root_pub,
            roster_entries=lambda: fleet_roster.load_entries(org=None),
            listen_host=listen_host,
            listen_port=listen_port,
            # Relay-discovered peer channels: a throttled ReachabilityCache
            # announces this machine (its reachability cert + machine key) and
            # resolves roster peers via node:announce/node:lookup. When the
            # personal org is not registered the credential carries no
            # reachability material, the cache yields {}, and this is byte-
            # identical to the sync-only path.
            peer_addresses=_reachability_peer_addresses(
                credential, root_pub, pull_direct=direct.pull_direct,
            ),
            # When every direct address for a peer fails, delegate that one
            # scope pull to the connector, which is where the relay adapter
            # lives (auto-ew9wf). Direct stays first; this never runs while a
            # direct address works.
            relay_pull=_relay_pull_delegate(),
            # Peers with a verified serving-slot locator (auto-e38g4). Used
            # for ONE decision: a rostered peer with no direct address at all
            # -- behind NAT, publishing nothing -- is still worth attempting,
            # because the relay is exactly what it is reachable through. It
            # never reorders or displaces a direct address.
            # None, NOT {}, when there is no cache to ask: "I consulted
            # nothing" and "I consulted a source and this peer has no locator"
            # are different facts, and only the second lets the scheduler's
            # discovery record assert relay_absent.
            peer_relay_locators=lambda: (
                _reachability_cache.relay_locators()
                if _reachability_cache is not None else None
            ),
            # A failed pull re-looks that peer up before the next interval.
            on_peer_failure=lambda pub: (
                _reachability_cache.note_failed(pub)
                if _reachability_cache is not None else None
            ),
            personal_db_path=_org_db_path("personal"),
            telemetry_recorder=fleet_sync_telemetry.record_iteration,
            resume_cursor=(
                lambda peer, scope="personal":
                    fleet_sync_telemetry.read_resume_breadcrumbs(
                        peer, scope=scope
                    )
            ),
            # Every organization database on this machine synchronizes
            # across the personal fleet beside the personal one.
            sync_scopes=fleet_sync_scheduler.discover_org_sync_scopes,
            # A persona write floor moved for an org scope: wake that org's
            # connector so it advertises its frontier now (O-C), instead of
            # a poll finding it later.
            frontier_changed=_wake_frontier_advert,
            # ... and across the organization's OTHER members' machines
            # (auto-coea3): the org hello per org this machine holds a
            # persona certificate for, this machine's advertised addresses
            # for its reachability row, and first-contact peers learned over
            # the join channel until their rows have replicated.
            org_channels=org_sync_channels.provider(_fleet_advertise_addrs),
            # A host's admission is served the ledger only (auto-yhsbs.4).
            is_host=org_sync_channels.is_host,
            org_channel_report=org_sync_channels.report,
            advertised_addresses=_fleet_advertise_addrs,
            org_relay_slots=org_sync_channels.relay_slots_provider(),
        )
    )
    if publish_connector is None:
        # THIRD designation gate. This one is machine-local — it only decides
        # whether the LOCAL serving subprocess is handed its process credential
        # over the control socket (no fleet-wide row is written) — so a
        # non-designated machine could launch a connector and then never feed
        # it. Same predicate as the other two so the three cannot disagree.
        publish_connector = fleet_tunnel_server.tunnel_serving_permitted()[0]
    # Every connector cache, personal and per org, derived from the ONE
    # complete payload cached above, written BEFORE any socket publish
    # (graph://1418ca10-588 D1, D4). Org caches arm regardless of
    # publish_connector; the personal one only where serving is permitted.
    # The personal connector's cache is keyed by the personal org uuid, which
    # is derived from the personal root and never needs the binding row: on a
    # fresh node the first activation runs before the personal binding exists
    # (sign-on maintenance renews it a moment later), and keying off the
    # binding left the personal connector UNARMED at every launch until an
    # org founding re-armed it (Windows run 5 and the compose simulation,
    # 2026-09-27: no control listener for eight minutes behind a live
    # publication).
    _arm_connector_caches(
        cached,
        personal_org_uuid=org_uuid or fleet_runtime.personal_org_uuid(root_pub),
        arm_personal=bool(publish_connector),
    )
    if publish_connector:
        # Serve the fleet connector on the PERSONAL tunnel (the "personal"
        # store), never a shared org's: the fleet is anchored on the personal
        # root — its roster, delegation cert, and this binding (loaded above
        # via _reachability_binding → _load_binding(None)) all live in the
        # personal store — so a virgin system with zero collaborative orgs
        # still has exactly one tunnel to serve on, its own. Left implicit,
        # publish_connector_runtime would fall back to shell_default_org() (a
        # UI/attribution default) and notify whatever org is cosmetically
        # first. The supervisor names the personal scope "personal" and
        # refuses None (live 2026-09-15: a None here aborted every re-arm
        # after the dashboard side was configured, so connectors came up
        # UNARMED and every viewer dial closed 1000).
        # Arm the cache FIRST (graph://1418ca10-588 D4): the launch path reads
        # it, and the socket publish that follows is only the live-rotation
        # fast path for a connector that is already up.
        try:
            fleet_relay_sync.publish_connector_runtime(
                connector_cache_payload(cached, org_uuid=None), org="personal",
            )
        except (
            link_serving_supervisor.TunnelUnavailable,
            fleet_relay_sync.FleetRelaySyncError,
        ) as exc:
            # The credential above is already configured and valid; only
            # the "tell the already-running connector" step failed, most
            # commonly because no connector has been provisioned for this
            # scope yet. Log it rather than raising -- failing this request
            # would also discard the credential setup that already
            # succeeded, for a step that's a notification, not a
            # precondition.
            logging.getLogger(__name__).warning(
                "activate_local_runtime: could not notify the personal "
                "serving connector (%s) -- credential is still configured",
                exc,
            )
    return credential


def _local_sync_phase() -> str:
    """Return the compact first-sync phase from durable local evidence.

    Require a successful pull from an active remote member in the current
    roster epoch and no unfinished bootstrap. Journal synchronization does
    not create a sweep record; when a sweep was started it must finish.
    """
    local_id = machine_boot.machine_id(org="machine")
    root_pub = fleet_tunnel_server._personal_root_pub()
    if local_id is None or root_pub is None:
        return "synchronizing"
    try:
        entries = tuple(fleet_roster.load_entries(org=None))
        active = fleet_roster.resolve(entries, anchor_root_pub=root_pub)
        local_entry = next(
            (entry for entry in active.values() if entry.machine_id == local_id),
            None,
        )
        if local_entry is None or len(active) < 2:
            return "synchronizing"
        epoch = fleet_sync_scheduler.roster_epoch(entries, root_pub)
    except Exception:
        return "synchronizing"

    path = _org_db_path("personal")
    if not path.exists():
        return "synchronizing"
    remote_keys = tuple(sorted(set(active) - {local_entry.machine_pub}))
    if not remote_keys:
        return "synchronizing"
    placeholders = ",".join("?" for _ in remote_keys)
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='fleet_sync_peer_state'"
        ).fetchone()
        if exists is None:
            return "synchronizing"
        row = conn.execute(
            "SELECT 1 FROM fleet_sync_peer_state "
            f"WHERE roster_epoch=? AND machine_public_key IN ({placeholders}) "
            "AND last_success_ns IS NOT NULL LIMIT 1",
            (epoch, *remote_keys),
        ).fetchone()
        if row is None:
            return "synchronizing"
        # Use the transport's existing durable frontier gate: no sweep is
        # required for journal sync, but an incomplete sweep blocks completion.
        from tools.network.fleet_sync.sweep_receive import may_advertise_frontier

        if not may_advertise_frontier(conn):
            return "synchronizing"
        return "complete"
    except sqlite3.Error:
        return "synchronizing"
    finally:
        if "conn" in locals():
            conn.close()


async def local_sync_status(request: Request) -> JSONResponse:
    """Binary first-sync status for the post-enrollment welcome screen."""
    denied = _operator_required(request)
    if denied is not None:
        return denied
    phase = await asyncio.to_thread(_local_sync_phase)
    if phase == "complete":
        try:
            from tools.dashboard import onboarding_state
            await asyncio.to_thread(onboarding_state.fleet_waiting, lambda: phase)
        except Exception:
            logging.getLogger(__name__).exception("could not finish the set-up of a joined computer")
    return JSONResponse({"ok": True, "status": phase})


#: The other computer said no to these install codes: this process doesn't ask
#: again with them. (The request is deleted then, so nothing else remembers.)
_DECLINED: set[str] = set()
_ASKING = asyncio.Lock()


async def _use_install_code(client) -> dict:
    """What came of the code this computer was started with and hasn't used
    yet; ``{"status": "none"}`` when there is nothing to do."""
    from tools.network import install_code

    async with _ASKING:                         # two open pages are one request
        code = await asyncio.to_thread(install_code.waiting)
        if code is None:
            return {"status": "none"}
        if code in _DECLINED:
            return {"status": "declined"}
        return await install_code.ask(code, client)


async def pass_over_install_code(request: Request) -> JSONResponse:
    """The person's own choice on a computer that was started with an install
    code: set it up as a new person instead. Until there is one, this stands
    behind the same gate as making the identity (first_setup, before every
    route); afterwards, or once the other computer has said yes, it is
    refused."""
    from tools.network import install_code

    if not await asyncio.to_thread(install_code.pass_over):
        return JSONResponse({"ok": False, "error": "this computer has a person already"}, status_code=409)
    return JSONResponse({"ok": True})


async def resume_local_enrollment(request: Request) -> JSONResponse:
    """Advance a fresh install's request without a node restart.

    It accepts no caller-supplied identity or code.  It sends the request of
    the install code this node was started with, where that couldn't be done
    before, and otherwise can only exercise the resume credential already
    stored in machine.db, then persist the parent-delivered encrypted armor and public evidence.  The
    browser still performs the password/root ceremony and machine-key proof.
    """
    from tools.init.first_run import _store_fleet_personal_armor
    from tools.network import install_code
    from tools.network.fleet_enrollment_client import (
        FleetEnrollmentClient,
        FleetEnrollmentClientError,
    )

    state = FleetJoinStateStore()
    try:
        recovery = state.latest_any()
        if recovery is None or await asyncio.to_thread(install_code.waiting, state):
            return JSONResponse({"ok": True, **await _use_install_code(
                FleetEnrollmentClient(state_store=state))})
        if state.load_delivery(recovery.request_id) is not None:
            return JSONResponse({"ok": True, "status": "approved"})
        result = await FleetEnrollmentClient(state_store=state).resume(recovery)
        if result.status == "declined":
            _DECLINED.add(install_code.given())
            state.delete(recovery.request_id)
            return JSONResponse({"ok": True, "status": "declined"})
        if result.status == "expired":
            return JSONResponse({"ok": True, "status": "expired"})
        if result.status == "unavailable":
            # The home dashboard reached us and named a specific invitation
            # fault. Give the joiner the exact cause + fix, not a generic 502.
            messages = {
                "invite_inactive": "Your invitation link was deactivated on "
                    "the home dashboard. Reactivate it there to finish setup.",
                "invite_expired": "Your invitation link has expired. Create a "
                    "new invite on the home dashboard and install again.",
                "invite_unknown": "The home dashboard no longer recognizes "
                    "this invitation link. Create a new invite there.",
            }
            reason = result.reason or "invite_inactive"
            return JSONResponse({
                "ok": False, "status": "unavailable", "reason": reason,
                "message": messages.get(
                    reason,
                    "This invitation link is not currently active on the home "
                    "dashboard. Reactivate it there to finish setup.",
                ),
            })
        if result.status == "approved":
            if (
                result.delivery is None
                or result.personal_root_armor is None
                or result.personal_root_created_at is None
                or result.personal_root_updated_at is None
                or result.delegate_audited_public_key is None
            ):
                raise FleetEnrollmentClientError(
                    "approved fleet enrollment returned incomplete delivery"
                )
            _store_fleet_personal_armor(
                result.personal_root_armor,
                expected_root_pub=recovery.invite.personal_root_pub,
                source_created_at=result.personal_root_created_at,
                source_updated_at=result.personal_root_updated_at,
                delegate_audited_public_key=result.delegate_audited_public_key,
                identity=result.personal_identity,
            )
            state.save_delivery(recovery.request_id, result.delivery)
            unlock_routes.bust_enforce_cache()
            return JSONResponse({"ok": True, "status": "approved"})
        return JSONResponse({"ok": True, "status": "pending"})
    except (FleetEnrollmentClientError, ValueError, TypeError) as exc:
        return JSONResponse(
            {"ok": False, "status": "error", "error": str(exc)},
            status_code=502,
        )


async def local_completion_context(request: Request) -> JSONResponse:
    denied = _operator_required(request)
    if denied is not None:
        return denied
    try:
        _state, recovery, delivery = _local_completion_state()
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    if recovery is None or delivery is None:
        return JSONResponse({"ok": True, "pending": False})
    return JSONResponse({
        "ok": True,
        "pending": True,
        "request_id": recovery.request_id,
        "request": recovery.request.to_dict(),
        "invite": recovery.invite.to_dict(),
        "channel_binding": recovery.channel_binding,
        "approval": delivery.approval.to_dict(),
        "roster_entry": delivery.roster_entry.to_dict(),
        "origin_entry": (
            delivery.origin_entry.to_dict()
            if delivery.origin_entry is not None else None
        ),
    })


async def relay_probe(request: Request) -> JSONResponse:
    """Prove the relay carrier end to end from this machine (auto-fh2nv):
    the personal connector pairs with every other slot of the org the relay
    reports and runs the real fleet handshake. Body: optional ``targets``
    (list of {persona_pub, machine}) and ``timeout`` seconds."""
    denied = _operator_required(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    args = {k: v for k, v in body.items() if k in ("targets", "timeout")}
    # The locators come from THIS dashboard's reachability cache, never from
    # the request body: they are peers' own signed descriptors as this machine
    # verified them, and an operator must not be able to hand the probe a slot
    # mapping. Absent cache -> absent key -> the probe's roster scan, unchanged.
    if _reachability_cache is not None:
        with contextlib.suppress(Exception):
            locators = _reachability_cache.relay_locators()
            if locators:
                args["locators"] = locators
    try:
        reply = link_serving_supervisor.control(
            "personal", "fleet-relay-probe", args,
            timeout=float(body.get("timeout") or 10.0) + 5.0,
        )
    except link_serving_supervisor.TunnelUnavailable as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=503)
    return JSONResponse(reply, status_code=200 if reply.get("ok") else 502)


async def fleet_status(request: Request) -> JSONResponse:
    """One decisive verdict for "is fleet-sync working, and if not, why" --
    the HTTP face of fleet_doctor's top line (tools/network/fleet_verdict.py).
    Same probes either way: an operator SSH'd into a box and a browser
    hitting this endpoint see the same answer, no log-grepping required.

    Operator-only like the other global APIs: the dashboard cookie OR a host
    bearer, so fleet_doctor run inside the container can read the worker's
    own discovery state instead of guessing it from a cold process."""
    denied = api_auth.require_global_api_authority(request)
    if denied is not None:
        return denied
    from tools.network.fleet_verdict import compute_verdict

    org = request.query_params.get("org")
    return JSONResponse(compute_verdict(org))


async def local_runtime_context(request: Request) -> JSONResponse:
    denied = _operator_required(request)
    if denied is not None:
        return denied
    return await asyncio.to_thread(runtime_preparation)


def _personal_persona_pub() -> str | None:
    """The persona the personal scope publishes under (the root), or None."""
    from tools.dashboard import link_serving_supervisor

    return link_serving_supervisor.personal_persona_pub()


def runtime_preparation() -> JSONResponse:
    """Public derivation inputs, also consumed by encrypted sign-in preparation."""
    try:
        context = _runtime_context()
    except (ValueError, TypeError, fleet_roster.FleetRosterError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    if context is None:
        return JSONResponse({"ok": True, "enabled": False})
    root_pub, entry = context
    binding = _reachability_binding()
    return JSONResponse({
        "ok": True,
        "enabled": True,
        "personal_root_pub": root_pub,
        "machine_id": entry.machine_id,
        "machine_pub": entry.machine_pub,
        # Present once the personal org is registered on auto.network. The
        # browser mints the reachability cert with org=org_uuid; null means
        # discovery stays off and only the sync credential is delivered.
        "org_uuid": binding.get("org_uuid") if binding else None,
        # The deterministic org_uuid the personal identity registers itself
        # under (the "personal tunnel"). Stable per personal root, so the browser
        # can register it at unlock — idempotently — whenever org_uuid is still
        # null, and every machine derives the same value.
        "personal_org_uuid": fleet_runtime.personal_org_uuid(root_pub),
        # Scope and expiry of the process delegations currently armed; empty
        # until an activation. One delegation; its scope lists session:control
        # beside fleet:sync once the browser grants it (graph://7eb29bc8-31a §9.3).
        "delegations": list(_active_delegations),
        # The persona personal Services are reserved under, and therefore the
        # subject the personal serving delegate must name so the registry lets
        # this tunnel register their hosts (auto-8sdrr): the personal root
        # itself (decision 2026-09-27). None before an identity exists.
        "personal_persona_pub": _personal_persona_pub(),
        # Whether THIS machine may serve, and therefore whether the browser
        # mints it a personal serving delegate at unlock.
        #
        # This is the SECOND designation gate, and the one that actually strands
        # a machine. The supervisor's gate only decides whether to launch a
        # connector; this one decides whether the serving CERTIFICATE is ever
        # minted, and the key material for that mint exists only in the
        # operator's browser during unlock. A non-designated machine answered
        # False here forever, so it never acquired a personal serve-cert — and
        # relaxing the supervisor alone would leave it launching nothing,
        # because there is no credential to launch with. Observed on SJC
        # (fleet_doctor: personal serving cert missing, no local serve artifact).
        #
        # The joiner property the old expression protected is preserved by the
        # predicate itself, not by designation: a mid-join machine fails closed
        # (`fleet-member-provisioning`), as does one absent from the roster.
        "serves": fleet_tunnel_server.tunnel_serving_permitted()[0],
        # The orgs this machine serves, each with the ids the browser needs to
        # derive its per-org serving machine key. The root never leaves the
        # browser, so this list is the only way those keys can exist at all.
        "serving_orgs": serving_org_targets(),
        # The orgs this machine syncs with co-members, each with the ids the
        # browser needs to mint that org's fleet:sync persona certificate.
        "sync_orgs": _sync_org_targets(),
    })


async def activate_local_runtime(request: Request) -> JSONResponse:
    denied = _operator_required(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
        credential = await asyncio.to_thread(_activate_runtime, body)
    except (
        ValueError,
        TypeError,
        fleet_runtime.FleetRuntimeError,
        fleet_roster.FleetRosterError,
    ) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "machine_id": credential.machine_id})


async def complete_local_enrollment(request: Request) -> JSONResponse:
    denied = _operator_required(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    expected = {"request_id", "machine_id", "proof", "runtime"}
    if not isinstance(body, dict) or set(body) != expected:
        return JSONResponse(
            {"ok": False, "error": f"body must carry exactly {sorted(expected)}"},
            status_code=400,
        )
    try:
        state, recovery, delivery = _local_completion_state()
        if recovery is None or delivery is None:
            raise ValueError("no approved local fleet enrollment is awaiting completion")
        if body["request_id"] != recovery.request_id:
            raise ValueError("completion is for a different enrollment request")
        existing = machine_boot.machine_id(org="machine")
        if existing is None:
            machine_boot.accept_browser_completion(
                delivery,
                recovery.request,
                invite=recovery.invite,
                channel_binding=recovery.channel_binding,
                request_id=recovery.request_id,
                machine_id_value=body["machine_id"],
                proof=body["proof"],
                org="machine",
            )
        elif existing != body["machine_id"]:
            raise ValueError("this Dashboard already has a different Fleet identity")
        await asyncio.to_thread(_activate_runtime, body["runtime"])
        # Of every code that was tried here, not only this one: the computer
        # has joined, and no other request can lead anywhere any more.
        state.clear()
        try:
            from tools.dashboard import onboarding_state
            await asyncio.to_thread(onboarding_state.note_fleet_joined)
        except Exception:   # the joining stands; only the waiting page is lost
            logging.getLogger(__name__).exception("could not record that this computer joined")
    except (
        ValueError,
        TypeError,
        machine_boot.MachineBootError,
        fleet_runtime.FleetRuntimeError,
    ) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "machine_id": body["machine_id"]})


#: One restore at a time, and a count of finished ones: a page whose own line
#: ran through a connector the restore ended can't see the answer, so it asks
#: GET /api/fleet/restore until a round newer than the one it saw is over.
_RESTORE_STATE = {"running": False, "generation": 0, "last": None}
_RESTORE_TASK = None   # the round under way; kept so it isn't collected mid-round


async def fleet_restore_state(request: Request) -> JSONResponse:
    """Whether a restore is under way, and how many have finished."""
    denied = _operator_required(request)
    if denied is not None:
        return denied
    return JSONResponse({"ok": True, **_RESTORE_STATE},
                        headers={"Cache-Control": "no-store"})


async def restore_fleet_serving(request: Request) -> JSONResponse:
    """Restart every serving connector — the server half of the tray's restart
    button (bead auto-sdrsa).

    A connector holds its Fleet serving credential ONLY in memory and keeps
    running whatever code it imported at launch, so a restart is what clears a
    stale-code process and is the precondition for re-arming an unarmed one: the
    browser re-mints the credential and POSTs it to /api/fleet/runtime once the
    fresh processes are back up, in that order (arming before the restart would
    just be thrown away). Operator-gated because it restarts real background
    processes. Never raises for one scope's failure — the others still restart."""
    denied = _operator_required(request)
    if denied is not None:
        return denied
    if _RESTORE_STATE["running"]:
        # A second press starts no second round; the page waits for this one.
        return JSONResponse({"ok": False, "error": "restore_running", **_RESTORE_STATE},
                            status_code=409)
    _RESTORE_STATE["running"] = True
    # The round runs as a task of its own: a page whose request ends (its own
    # 5 s limit, or a line the restart cuts) must not stop it halfway, and
    # the count changes only when every organization is through.
    global _RESTORE_TASK
    _RESTORE_TASK = asyncio.create_task(_restore_round())
    return await asyncio.shield(_RESTORE_TASK)


async def _restore_round() -> JSONResponse:
    last = {"ok": False, "restarted": [], "failed": []}
    try:
        response = await _restore_all()
        body = json.loads(response.body)
        restarted = list(body.get("restarted") or [])
        failed = list(body.get("failed") or [])
        # Each organization stands for itself: the round worked when it ran
        # through and restarted any (or there was none to restart); the ones
        # that didn't are named, and the others are armed all the same.
        last = {"ok": bool(body.get("ok")) and (bool(restarted) or not failed),
                "restarted": restarted, "failed": failed}
        return response
    finally:
        # Counted when the round is over: a page waiting for it sends only
        # after it, never in the middle.
        _RESTORE_STATE["last"] = last
        _RESTORE_STATE["running"] = False
        _RESTORE_STATE["generation"] += 1


async def _restore_all() -> JSONResponse:
    try:
        supervisor = link_serving_supervisor.get_supervisor()
        scopes = link_serving_supervisor._discover_startup_orgs()
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    restarted: list = []
    failed: list = []
    for scope in scopes:
        label = scope or "personal"
        try:
            # Only restart scopes actually set up to serve — a scope with no
            # cert row was never a serving process to begin with.
            if link_serving_supervisor.serve_cert_state(scope).get(
                "status"
            ) == "missing":
                continue
            result = await asyncio.to_thread(supervisor.restart, scope)
            if (
                result.get("running") is not True
                or result.get("reason") == "owned-by-other-dashboard"
            ):
                failed.append({
                    "scope": label,
                    "error": str(result.get("reason") or "connector-not-running"),
                })
                continue
            restarted.append(label)
        except Exception as exc:  # noqa: BLE001 - one scope must not stall the rest
            failed.append({"scope": label, "error": str(exc)})
    return JSONResponse({"ok": True, "restarted": restarted, "failed": failed})


async def kick_machine(request: Request) -> JSONResponse:
    """Remove one machine from the fleet with a browser-signed tombstone.

    The browser mints the KICK RosterEntry under the personal root (fleet-
    kick.js); this route never sees a seed. It verifies the entry against the
    stored personal root, then refuses anything the operator should not be able
    to do from a single tap: kicking the machine they are on, kicking a machine
    that is not active, or a stale tombstone that does not beat the entry it
    revokes. The machine that was chosen for the fleet's shared duties can be
    removed like any other; the one in use takes them over. Persisted via
    the same raw settings store enrollment commits to; roster-epoch consumers
    (the sync scheduler) drop the peer on their next re-resolve.
    """
    denied = _operator_required(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict) or not {"roster_entry"} <= set(body) <= {"roster_entry", "delegates", "ended"}:
        return JSONResponse(
            {"ok": False, "error": "body must carry roster_entry and optionally delegates and ended"},
            status_code=400,
        )
    try:
        entry = fleet_roster.RosterEntry.from_dict(body["roster_entry"])
        personal = identity_routes._personal_member()
        anchor = (personal.payload if personal is not None else {}).get("root_pub")
        if not isinstance(anchor, str) or not anchor:
            raise ValueError("no personal root is enrolled to anchor this fleet")
        fleet_roster.verify(entry, anchor_root_pub=anchor)
        if entry.kind != fleet_roster.EntryKind.KICK:
            raise ValueError("this route accepts only a kick tombstone")

        entries = tuple(fleet_roster.load_entries(org=None))
        active = fleet_roster.resolve(entries, anchor_root_pub=anchor)
        target = active.get(entry.machine_pub)
        if target is None:
            raise ValueError("target machine is not currently active in the fleet")
        # The tombstone must name the machine it revokes consistently — resolve
        # binds the true machine_id to the public key, and the local/serving
        # refusals below trust that id, not the entry's self-report.
        if entry.machine_id != target.machine_id:
            raise ValueError("kick machine_id does not match the active roster entry")
        if entry.seq <= target.seq:
            raise ValueError(
                "kick seq does not beat the target's current roster entry"
            )
        if target.machine_id == machine_boot.machine_id(org="machine"):
            raise ValueError("refusing to kick the machine you are using")
        # The kicked machine holds each organization's storage delegate (the
        # personal vault replicated it): the browser revoked and re-minted
        # them under the open root; the kick is stored only once all rotated
        # (N4).
        org_storage_delegate.rotate_all(body.get("delegates") or [])
        fleet_roster.store_entry(entry, org=None)
    except (ValueError, TypeError, fleet_roster.FleetRosterError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    await asyncio.to_thread(_take_over_duties, entry.machine_id)
    # The computer is out of the fleet, whatever becomes of the network's part.
    await _end_connections(entry.machine_id, body.get("ended"))
    return JSONResponse({
        "ok": True,
        "machine_id": entry.machine_id,
        "entry_id": entry.entry_id,
    })


async def end_computer(request: Request) -> JSONResponse:
    """POST /api/fleet/machines/ended: tell the person's organizations that a
    computer of theirs is out (tools/dashboard/ended_in_organizations.py).

    ``{}`` answers the organizations whose key for that computer the browser
    derives; ``{machine_id, keys: {scope: key}}`` the records the persona
    signs; ``{signed: [{setting_id, signature}]}`` stores them. An organization
    that failed is named, for the page to say."""
    from tools.dashboard import ended_in_organizations as ended

    denied = _operator_required(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        body = None
    try:
        if body == {}:
            said = await asyncio.to_thread(ended.organizations)
        elif isinstance(body, dict) and set(body) == {"machine_id", "keys"}:
            said = await asyncio.to_thread(ended.records, body["machine_id"], body["keys"])
        elif isinstance(body, dict) and set(body) == {"signed"}:
            said = await asyncio.to_thread(ended.store, body["signed"])
        else:
            raise ValueError("body must be empty, or carry machine_id and keys, or signed")
    except (ValueError, TypeError, KeyError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, **said})


def _take_over_duties(removed: str) -> None:
    """The fleet's shared duties (fleet_tunnel_server) go to the machine in use
    when the removed one had them. Every machine serves by itself, so nothing
    else changes hands. Not written, the roster decides (fleet_tunnel_server.state)."""
    try:
        if fleet_tunnel_server.selected() == removed:
            fleet_tunnel_server.select(machine_boot.machine_id(org="machine"))
    except Exception:
        logger.exception("the removed computer's duties were not taken over")


async def _end_connections(machine_id: str, ended: object) -> None:
    try:
        await asyncio.to_thread(removed_computers.store_ended, machine_id, ended)
    except Exception:
        logger.exception("a removed computer's connections were not ended")
    removed_computers.look_now()


async def get_removed(request: Request) -> JSONResponse:
    """The removed computers and how far the network's part is
    (removed_computers.state)."""
    denied = _operator_required(request)
    if denied is not None:
        return denied
    return JSONResponse({"ok": True, "removed": await asyncio.to_thread(removed_computers.state)},
                        headers={"Cache-Control": "no-store"})


async def machine_connections(request: Request) -> JSONResponse:
    """GET: the keys of one computer's connections a removal has to end.
    POST ``{ended: [{record, cert}]}``: the signed ends of a computer that was
    removed before (a certificate of it became known later)."""
    denied = _operator_required(request)
    if denied is not None:
        return denied
    machine_id = request.path_params["machine_id"]
    if request.method == "GET":
        return JSONResponse({"ok": True, **await asyncio.to_thread(
            removed_computers.connections, machine_id)}, headers={"Cache-Control": "no-store"})
    body = await request.json()
    removed = {row["machine_id"] for row in await asyncio.to_thread(removed_computers.state)}
    if machine_id not in removed:
        return JSONResponse({"ok": False, "error": "this computer was not removed"}, status_code=409)
    await _end_connections(machine_id, body.get("ended") if isinstance(body, dict) else None)
    return JSONResponse({"ok": True})


async def deactivate_invite(request: Request) -> JSONResponse:
    """Disable an invitation locally so no new admission request can arrive,
    and name its published link: ``{ok, org, token}``. The caller then revokes
    that link (link_operations), which the operator signs. ``token`` is null
    when no such link stands. Asked again it answers the same, so a revoke that
    failed can be tried again."""
    denied = _operator_required(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict) or set(body) != {"target_uuid"} \
            or not isinstance(body.get("target_uuid"), str):
        return JSONResponse(
            {"ok": False, "error": "body must carry exactly ['target_uuid']"},
            status_code=400,
        )
    store = fleet_enrollment_service.FleetEnrollmentStore()
    target = body["target_uuid"]
    if not store.deactivate_invitation(target) and not store.knows_invitation(target):
        return JSONResponse(
            {"ok": False, "error": "no active invitation matches that target"},
            status_code=404,
        )
    from tools.dashboard import link_approvals
    org = fleet_enrollment_service.PUBLISHING_ORG
    try:
        token = await asyncio.to_thread(link_approvals.published_token,
                                        fleet_enrollment_service.FLEET_JOIN_TARGET_TYPE, target, org)
    except Exception:       # it is deactivated here whatever the list says
        logger.warning("the link of a deactivated invitation could not be looked up", exc_info=True)
        token = None
    return JSONResponse({"ok": True, "org": org, "token": token})


async def reactivate_invite(request: Request) -> JSONResponse:
    """Honour a previously deactivated invitation again by flipping the SAME
    stored invite active. This never re-mints: the machine's in-flight join is
    pinned to this invitation's id, so only the original invite can readmit it.
    The rendezvous route is untouched here (deactivate's local flag is what the
    enrollment endpoints consult); a route torn down by ``link_revoke`` is a
    separate, terminal action and would be re-published on its own path."""
    denied = _operator_required(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if not isinstance(body, dict) or set(body) != {"target_uuid"} \
            or not isinstance(body.get("target_uuid"), str):
        return JSONResponse(
            {"ok": False, "error": "body must carry exactly ['target_uuid']"},
            status_code=400,
        )
    store = fleet_enrollment_service.FleetEnrollmentStore()
    reactivated = store.reactivate_invitation(body["target_uuid"])
    if not reactivated:
        return JSONResponse(
            {"ok": False, "error": "no deactivated invitation matches that target"},
            status_code=404,
        )
    return JSONResponse({"ok": True})


ROUTES = [
    Route("/api/fleet/invitations/register", register_invite, methods=["POST"]),
    Route("/api/fleet/machines/kick", kick_machine, methods=["POST"]),
    Route("/api/fleet/machines/ended", end_computer, methods=["POST"]),
    Route("/api/fleet/machines/removed", get_removed, methods=["GET"]),
    Route("/api/fleet/machines/{machine_id}/connections", machine_connections, methods=["GET", "POST"]),
    Route(
        "/api/fleet/invitations/deactivate", deactivate_invite, methods=["POST"]
    ),
    Route(
        "/api/fleet/invitations/reactivate", reactivate_invite, methods=["POST"]
    ),
    Route("/api/fleet/enrollment/requests", pending_requests, methods=["GET"]),
    Route(
        "/api/fleet/enrollment/local-resume",
        resume_local_enrollment,
        methods=["POST"],
    ),
    Route(
        "/api/fleet/enrollment/set-aside",
        pass_over_install_code,
        methods=["POST"],
    ),
    Route(
        "/api/fleet/enrollment/local-completion",
        local_completion_context,
        methods=["GET"],
    ),
    Route(
        "/api/fleet/enrollment/local-completion",
        complete_local_enrollment,
        methods=["POST"],
    ),
    Route(
        "/api/fleet/enrollment/local-sync-status",
        local_sync_status,
        methods=["GET"],
    ),
    Route(
        "/api/fleet/runtime",
        local_runtime_context,
        methods=["GET"],
    ),
    Route(
        "/api/fleet/runtime",
        activate_local_runtime,
        methods=["POST"],
    ),
    Route("/api/fleet/status", fleet_status, methods=["GET"]),
    Route("/api/fleet/relay-probe", relay_probe, methods=["POST"]),
    Route("/api/fleet/restore", restore_fleet_serving, methods=["POST"]),
    Route("/api/fleet/restore", fleet_restore_state, methods=["GET"]),
]
