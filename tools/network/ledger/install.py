"""Verifying the material an admitted member installs an organization from.

The join channel's ``bootstrap`` request serves every ledger event, the
organization's registry binding and a checkpoint hint to a persona the fold
admits (``tools/dashboard/claim_service.bootstrap``). The receiver trusts none
of it on arrival: :func:`verify_bootstrap` folds the events from genesis in an
isolated store and checks them against what the invitation named. The
dashboard's install route (``network_routes.post_join_outcome``) and the host
service's join (``tools/fleet/hostsvc/join.py``) both install only what this
returns.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from .events import Event
from .store import LedgerStore

_ORG_ID = re.compile(r"[0-9a-f-]{32,36}")
#: Domain of the statement a persona signs to ask for bootstrap material.
BOOTSTRAP_DOMAIN = b"autonomy.org-join.bootstrap.v1\n"


def bootstrap_statement(genesis_id: str, invite_ref: str, persona_pub: str) -> bytes:
    """The bytes a persona signs to prove itself to the bootstrap request."""
    from tools.network.idkit import canonical_json

    return BOOTSTRAP_DOMAIN + canonical_json({
        "genesis_id": genesis_id, "invite_ref": invite_ref, "persona_pub": persona_pub,
    })


@dataclass(frozen=True)
class VerifiedBootstrap:
    """The events in installable order, and the facts checked from them."""

    events: list
    stable_id: str          # the genesis's organization id (the founder's org row)
    registry_url: str
    root_pub: str
    state: object           # the fold of exactly these events


class BindingRootDisagrees(ValueError):
    """The registry binding names a different root than the ledger's current
    root (auto-1k1rf). A named refusal: the fold is the authority and the
    registry must agree with it; neither side is silently followed."""

    code = "binding-root-disagrees-with-ledger"


def verify_bootstrap(wires, *, org_uuid: str, genesis_id: str, persona_pub: str,
                     binding: dict, require_member: bool = True) -> VerifiedBootstrap:
    """The verified material, or ``ValueError`` (or a ``LedgerError``) naming
    the first check that failed.

    Two identifiers are deliberately distinct: the invitation and the registry
    binding name the organization by its REGISTRY uuid (*org_uuid*); the
    genesis names it by its stable database id. The binding links them: its
    uuid must be the invitation's and its root key must be the ledger's
    current root (the genesis root after any verified rotations).

    *require_member*: the ledger must admit *persona_pub* (a join, a catch-up).
    A host that learns of its own removal (graph://ab78ce59-8f5 task 1) passes
    False: the events are verified the same way, and it reads its membership
    from the returned fold.
    """
    events = [Event.from_json(wire.encode("utf-8")) for wire in wires]
    # The organization serves its events as a set; order them like a sync
    # bundle (genesis first, then whatever's parents are present), never by
    # trusting the wire order.
    genesis_events = [e for e in events if e.type == "genesis" and not e.parents]
    if len(genesis_events) != 1:
        raise ValueError("the material must carry exactly one genesis")
    events = genesis_events + [e for e in events if e is not genesis_events[0]]
    stable_id = events[0].payload.get("org")
    if not isinstance(stable_id, str) or not _ORG_ID.fullmatch(stable_id):
        raise ValueError("genesis carries no organization id")
    root_pub = events[0].payload.get("root_pub")
    if events[0].event_id != genesis_id:
        raise ValueError("genesis does not match the invitation's genesis id")
    if binding.get("org_uuid") != org_uuid:
        raise ValueError("the registry binding names a different organization than the invitation")
    registry_url = binding.get("registry_url")
    if not isinstance(registry_url, str) or not registry_url.startswith(("https://", "http://")):
        raise ValueError("the registry binding carries no registry url")
    with LedgerStore() as candidate:
        candidate.append_bundle(events)
        state = candidate.fold(now=int(time.time() * 1000))
    # The binding must name the ledger's CURRENT root: the genesis root
    # advanced by every verified key.rotate (auto-1k1rf), not the genesis root.
    root_pub = state.root
    if binding.get("root_pub") != root_pub:
        raise BindingRootDisagrees(
            "the registry binding's root key is not the ledger's current root key")
    member = state.members.get(persona_pub)
    if require_member and (member is None or state.valid.get(member.claim_id) is not True):
        raise ValueError("the ledger does not admit this persona")
    if state.genesis_id != genesis_id:
        raise ValueError("fold genesis mismatch")
    return VerifiedBootstrap(events=events, stable_id=stable_id, registry_url=registry_url,
                             root_pub=root_pub, state=state)
