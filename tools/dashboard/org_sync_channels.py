"""The membership half of org-scope sync (design graph://c2baad48-0a3,
comment 30969266-a55): what this machine hands ``OrgFleetAuthenticator``
for every organization it is a member of, plus first contact.

Per organization, admission on the org hello needs two local facts and
one credential:

* the persona this node holds in the org (``autonomy.network.persona``);
* the member list of this node's own ledger
  (``org_member_channel.member_list``), from which the hello decides
  whether a peer's persona is a member;
* a persona certificate over this machine's per-organization SERVING
  machine key (auto-e2ufw: derived from the root, the genesis and the
  machine id, a different key in each organization, the relay's name for the
  machine) with scope ``fleet:sync`` and ``org`` = the genesis id, minted in
  the operator's browser at sign-on and delivered alongside the fleet
  runtime credential as ``org_sync_certs`` {slug: cert}. The personal
  fleet's process key is never used on the org path.

The member list is re-read whenever the ledger's depth changes, so an
admission written by any process is honoured at the next hello. The
authenticators themselves are cached per process because they hold admitted
peers and replay state.

First contact: org discovery is the organization's replicated reachability
rows for direct addresses, and the org's LIVE serving slots at its relay
(``relay_slots_provider``) for everything else -- the same relay fallback
the personal fleet uses, reached through this machine's own connector for
that org. Nothing is stored for it.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Mapping


logger = logging.getLogger(__name__)

_lock = threading.Lock()
#: slug -> DelegationCert dict, as delivered with the runtime credential.
_certs: dict[str, dict] = {}
#: slug -> this machine's per-organization SERVING machine key for that org
#: (auto-e2ufw): the key the certificate names, the org hello's signer, the
#: reachability row's key, and the relay's name for this machine.
_keys: dict[str, Any] = {}
#: slug -> OrgFleetAuthenticator built for the installed key.
_channels: dict[str, Any] = {}


def _org_slugs() -> list[str]:
    from tools.graph import org_ops

    try:
        # A followed mirror (orgs.type='followed') is a read-only cache of
        # another org's public surface (design of record graph://5f2f5a49-00d
        # §10.4): this node holds no persona in it and mints no fleet:sync
        # certificate for it, so it is not an org-sync target. Skipping it here
        # also skips it in sync_org_targets, which iterates this list.
        return [ref.slug for ref in org_ops.list_orgs()
                if ref.slug not in ("personal", "machine")
                and ref.type != "followed"]
    except Exception:
        return []


def _genesis_id(slug: str) -> str | None:
    from tools.network.ledger.store import open_org_ledger

    try:
        with open_org_ledger(slug) as store:
            return store.ledger.genesis_id
    except Exception:
        return None


def _founding_id(slug: str) -> str | None:
    """The id in the organization's founding record. It is the one it
    registers with, so it holds before a registration too."""
    from tools.network.ledger.store import open_org_ledger

    try:
        with open_org_ledger(slug) as store:
            value = store.get(store.ledger.genesis_id).payload.get("org")
            return value if isinstance(value, str) and value else None
    except Exception:
        return None


def _org_uuid(slug: str) -> str | None:
    from tools.dashboard.network_routes import _first_member
    from tools.graph.schemas.network_identity import NETWORK_BINDING_SET_ID

    try:
        member = _first_member(NETWORK_BINDING_SET_ID, slug)
        value = (member.payload or {}).get("org_uuid") if member is not None else None
        return value if isinstance(value, str) and value else None
    except Exception:
        return None


def sync_org_targets() -> list[dict]:
    """The organizations the browser should mint a ``fleet:sync`` persona
    certificate for at sign-on: every local org with a genesis this node
    holds a persona in. The certificate names no registration: an
    organization that isn't registered gets one too, and with it its rows
    that only its members' machines write (which sessions run). Its serving
    machine seed is delivered keyed by the org uuid, once it is registered.
    Every failure is a skip, never a raise."""
    from tools.graph import org_ops

    targets = []
    for slug in _org_slugs():
        genesis_id = _genesis_id(slug)
        if not genesis_id:
            continue
        try:
            persona_pub = org_ops.persona_pub_for_org(genesis_id)
        except Exception:
            persona_pub = None
        org_uuid = _org_uuid(slug) or _founding_id(slug)
        if not persona_pub or not org_uuid:
            continue
        targets.append({"scope": slug, "genesis_id": genesis_id,
                        "persona_pub": persona_pub, "org_uuid": org_uuid})
    return targets


def without_certificate(now: float | None = None) -> list[str]:
    """The person's organizations that this computer holds no valid
    certificate for, although somebody has signed in here: they came after
    that sign-in. Exactly what a sign-in makes certificates for
    (sync_org_targets), so one always ends it. Empty before the first sign-in
    and while the vault is locked, and whenever it can't be told."""
    try:
        from tools.dashboard import fleet_enrollment_routes

        credential = fleet_enrollment_routes._load_runtime_credential()[0]
        if credential is None:
            return []
        now = time.time() if now is None else now
        # The kept credential carries them too: after a restart it can be read a
        # moment before install() has put them into this process.
        with _lock:
            held = [*(credential.get("org_sync_certs") or {}).items(), *_certs.items()]
            valid = {slug for slug, cert in held
                     if not isinstance(cert.get("not_after"), (int, float)) or cert["not_after"] > now}
        return [t["scope"] for t in sync_org_targets() if t["scope"] not in valid]
    except Exception:  # noqa: BLE001 -- a wrong line on the page is worse than none
        logger.debug("which organizations wait for a sign-in can't be told", exc_info=True)
        return []


def waiting_for_sign_in(now: float | None = None) -> list[str]:
    """Those of without_certificate() on a computer of a person who has
    another: that one doesn't see this one's sessions, and this one answers no
    invitations, until the person's key is open here once more."""
    try:
        from tools.dashboard import session_presence

        return without_certificate(now) if len(session_presence._active_roster() or {}) > 1 else []
    except Exception:  # noqa: BLE001 -- as above
        logger.debug("which organizations wait for a sign-in can't be told", exc_info=True)
        return []


def install(certs: object, keys: Mapping[str, Any]) -> int:
    """Keep the browser-minted certificates and this machine's per-org
    serving keys for this process, by org slug. A slug needs both to get a
    channel. Returns how many certificates were kept."""
    kept: dict[str, dict] = {}
    if isinstance(certs, dict):
        for slug, cert in certs.items():
            if isinstance(slug, str) and slug and isinstance(cert, dict) and cert.get("child_pub"):
                kept[slug] = dict(cert)
    with _lock:
        _certs.clear()
        _certs.update(kept)
        _keys.clear()
        _keys.update({k: v for k, v in dict(keys).items() if v is not None})
        _channels.clear()
    # The organization rosters exist from here (auto-qrmlg.8): write this
    # machine's live sessions into each org sink now rather than at the
    # next roster event.
    try:
        from tools.dashboard import session_presence

        session_presence.wake()
    except Exception:  # noqa: BLE001 — best-effort nudge
        pass
    return len(kept)


def keys_for_serving_seeds(serving_seeds: Mapping[str, str]) -> dict[str, Any]:
    """slug -> KeyPair from the sign-on's ``serving_machine_private_seeds``
    (keyed by registry org uuid), for the dashboard process."""
    from tools.network.idkit import KeyPair

    by_uuid = {t["org_uuid"]: t["scope"] for t in sync_org_targets()}
    out: dict[str, Any] = {}
    for org_uuid, seed_hex in dict(serving_seeds or {}).items():
        slug = by_uuid.get(org_uuid)
        if slug is None or not isinstance(seed_hex, str):
            continue
        try:
            out[slug] = KeyPair.from_private_hex(seed_hex)
        except Exception:
            continue
    return out


def keys_for_connector(certs: object, serving_machine_key) -> dict[str, Any]:
    """The one slug an org connector serves, matched by the certificate that
    names its serving machine key."""
    if serving_machine_key is None or not isinstance(certs, dict):
        return {}
    return {
        slug: serving_machine_key for slug, cert in certs.items()
        if isinstance(cert, dict) and cert.get("child_pub") == serving_machine_key.public_hex
    }


# -- membership callables (all local, no network) ------------------------------


def _adopted(slug: str) -> dict | None:
    from tools.dashboard import membership_checkpoint as cp

    record = cp._cached_adopted(slug)
    return record if isinstance(record, dict) and "seq" in record else None


def _history(slug: str) -> dict[int, dict]:
    from tools.dashboard import membership_checkpoint as cp

    return {seq: rec for seq, rec in cp.adopted_history(slug).items() if "seq" in rec}


#: The own-fold memo, shared with org_member_channel (the same dict).
from tools.network.org_member_channel import _own_fold_cache  # noqa: E402,F401


def is_host(genesis: str, persona_pub: str) -> bool:
    """The sync scheduler's host check (FleetSyncRuntimeConfig.is_host,
    auto-yhsbs.4): whether *persona_pub* holds the host role in the fold of
    the organization whose genesis is *genesis*, read now
    (org_authority.is_host). An organization this process holds no store for
    raises, and that peer's sync fails."""
    from tools.dashboard import member_message_client, org_authority

    # The armed channels name their genesis: found there, the slug costs no
    # store open (this runs per served request, _host_admission).
    with _lock:
        slug = next((s for s, ch in _channels.items()
                     if getattr(ch, "org", None) == genesis), None)
    if slug is None:
        slug = member_message_client.slug_of(genesis)
    if slug is None:
        raise LookupError(f"no local store for the organization {genesis[:12]}")
    return org_authority.is_host(slug, persona_pub)


class _SlugSource:
    """This dashboard's membership facts for one organization slug: the
    Settings checkpoint cache's adopted history and the slug's LedgerStore
    (org_member_channel.MembershipSource)."""

    def __init__(self, slug: str):
        self.slug = slug
        self.key = slug

    @property
    def ledger_path(self) -> str:
        from tools.network.ledger.store import org_ledger_db_path

        return str(org_ledger_db_path(self.slug))

    def history(self) -> dict[int, dict]:
        return _history(self.slug)

    def open_ledger(self):
        # Never creates the org's file: a forgotten org's ledger is absent,
        # not empty (auto-ozhzm).
        from tools.network.ledger.store import open_org_ledger

        return open_org_ledger(self.slug)


def _members_at(slug: str, record: dict) -> tuple[str, ...]:
    from tools.network import org_member_channel

    return org_member_channel.members_at(_SlugSource(slug), record)


def _own_fold_roots(slug: str, persona_pub: str) -> list[tuple[str, tuple[str, ...]]]:
    """(members_root, members) of this node's own fold
    (org_member_channel.own_fold_roots)."""
    from tools.network import org_member_channel

    return org_member_channel.own_fold_roots(_SlugSource(slug), persona_pub)


def _claim_id_at(slug: str, record: dict | None, persona_pub: str) -> str | None:
    """The claim that admits *persona_pub* at *record*'s head
    (org_member_channel.claim_id_at)."""
    from tools.network import org_member_channel

    return org_member_channel.claim_id_at(_SlugSource(slug), record, persona_pub)


def _callables(slug: str) -> dict[str, Callable]:
    """What the organization's hello asks of this dashboard's *slug*: the
    member list of its own ledger (org_member_channel.member_list, cached by
    ledger depth), and which computers their members have removed."""
    from tools.network import org_member_channel
    from tools.network.ledger.store import org_ledger_db_path

    return {"ledger_members": lambda: org_member_channel.member_list(org_ledger_db_path(slug)),
            "ended": lambda machine, persona: org_member_channel.ended_computer(
                org_ledger_db_path(slug), machine, persona)}


def _build(slug: str, cert_dict: dict, machine_key, advertised) -> Any | None:
    from tools.network.fleet_org_channel import OrgFleetAuthenticator
    from tools.network.idkit import DelegationCert

    try:
        cert = DelegationCert.from_dict(cert_dict)
    except Exception:
        logger.warning("org sync: certificate for %s does not parse", slug)
        return None
    if cert.child_pub != machine_key.public_hex:
        logger.info("org sync: certificate for %s names another serving key; skipped", slug)
        return None
    if cert.subject.kind != "persona":
        return None
    callables = _callables(slug)
    try:
        return OrgFleetAuthenticator(
            machine_key, org=str(cert.org), persona_cert=cert,
            advertised_addresses=advertised, **callables,
        )
    except Exception:
        logger.warning("org sync: authenticator for %s could not be built", slug, exc_info=True)
        return None


def _drop_forgotten() -> None:
    """Drop every slug whose organization file is gone; call under _lock.

    The armed set is this process's memory, refreshed only at a sign-on's
    install(). A Forget in another process (the connector's sync-path
    forget, or the DELETE route in another worker) cannot disarm it here, so
    session_presence kept reconciling the forgotten org and failing with
    GraphDBMissing every few seconds (auto-xlzsu, auto-2rqvu). An org with no
    file is not one this process can serve or sync."""
    from tools.network.ledger.store import org_ledger_db_path

    for slug in set(_certs) | set(_keys) | set(_channels):
        if not org_ledger_db_path(slug).exists():
            _certs.pop(slug, None)
            _keys.pop(slug, None)
            _channels.pop(slug, None)


def disarm(slug: str) -> None:
    """Drop *slug*'s certificate, key and built channel from this process
    (auto-ozhzm). Forget calls it before removing the org's file, so no
    round can reach the org afterwards (its channel's ledger reads would
    re-create the file) and :func:`provider` cannot rebuild it. The next
    sign-on's :func:`install` names only the orgs that still exist."""
    with _lock:
        _certs.pop(slug, None)
        _keys.pop(slug, None)
        _channels.pop(slug, None)


def report() -> dict[str, dict]:
    """What this process holds per org slug, for the status surfaces
    (auto-mmwgu observability): the fleet:sync certificate's child key, the
    persona it names and its expiry, whether the matching serving key is
    held, and whether the channel has been built. A slug absent here has
    no certificate installed in this process, so its persona cut can never
    seal here."""
    with _lock:
        _drop_forgotten()
        slugs = set(_certs) | set(_keys)
        out: dict[str, dict] = {}
        for slug in sorted(slugs):
            cert = _certs.get(slug)
            entry: dict = {
                "certificate": None,
                "key_held": slug in _keys,
                "channel": slug in _channels,
            }
            channel = _channels.get(slug)
            if channel is not None:
                try:
                    entry["hello"] = channel.hello_state()
                except Exception:  # noqa: BLE001
                    entry["hello"] = None
            if isinstance(cert, dict):
                subject = cert.get("subject") if isinstance(cert.get("subject"), dict) else {}
                entry["certificate"] = {
                    "child_pub": cert.get("child_pub"),
                    "persona": subject.get("id"),
                    "org": cert.get("org"),
                    "not_after": cert.get("not_after"),
                }
            out[slug] = entry
        return out


def provider(advertised_addresses: Callable[[], Any] | None = None):
    """The scheduler's ``org_channels`` provider: slug -> authenticator for
    every org with an installed certificate over an installed key. Built
    once per install and reused across rounds (admitted peers live there)."""

    def resolve() -> dict[str, Any]:
        with _lock:
            _drop_forgotten()
            for slug, cert in _certs.items():
                key = _keys.get(slug)
                if slug in _channels or key is None:
                    continue
                channel = _build(slug, cert, key, advertised_addresses)
                if channel is not None:
                    _channels[slug] = channel
            return dict(_channels)

    return resolve


# -- relay slots (first contact through the org's own relay) ------------------

_SLOTS_TTL_S = 15.0
_slots_cache: dict[str, tuple[float, list]] = {}


def relay_slots_provider() -> Callable[[], Mapping[str, list]]:
    """The scheduler's ``org_relay_slots`` provider: for every org this
    machine holds a sync certificate for, the org's live serving slots at its
    relay, read through this machine's own connector for that org (its
    tunnel is on that relay). Cached briefly; a connector that is not up
    yields no slots for that org rather than an error."""
    import time as _time
    from tools.dashboard import link_serving_supervisor

    def resolve() -> dict[str, list]:
        out: dict[str, list] = {}
        with _lock:
            slugs = list(_certs)
        now = _time.monotonic()
        for slug in slugs:
            cached = _slots_cache.get(slug)
            if cached is not None and now - cached[0] < _SLOTS_TTL_S:
                out[slug] = cached[1]
                continue
            try:
                reply = link_serving_supervisor.control(slug, "fleet-org-slots", {}, timeout=8.0)
                slots = list(reply.get("slots") or []) if isinstance(reply, dict) and reply.get("ok") else []
            except Exception:
                slots = []
            _slots_cache[slug] = (now, slots)
            out[slug] = slots
        return out

    return resolve
