"""Transport-neutral member-claim protocol service.

The dashboard HTTP adapter and the org:join ViewerChannel adapter call these
byte-identical functions. Expected protocol outcomes are discriminated
``{"status": ...}`` envelopes; malformed input and internal faults raise.
"""

from __future__ import annotations

import time

from tools.network.idkit import verify_signature
from tools.network.idkit.errors import IdkitError
from tools.network.ledger import (
    Event,
    INVITE_CLAIMED,
    INVITE_EXHAUSTED,
    INVITE_EXPIRED,
    INVITE_LIVE,
    LedgerStore,
    SignatureError,
    approval_signing_input,
    org_ledger_db_path,
)
from tools.network.ledger.fold import (
    INVITE_DEAD,
    INVITE_REVOKED,
    R_APPROVAL_MISSING,
    claim_requirement_status,
)

_TERMINAL_PENDING_REASONS = frozenset({"claim-expired", "legacy-staging"})


def _require_hex(value: str, name: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise ValueError(f"{name} must be 64 lowercase hex chars")
    return value


def _require_approval(approval: dict) -> dict:
    if not isinstance(approval, dict) or set(approval) != {"key", "sig"}:
        raise ValueError("approval must be exactly {key, sig}")
    _require_hex(approval["key"], "approval key")
    signature = approval["sig"]
    if (
        not isinstance(signature, str)
        or len(signature) != 128
        or any(ch not in "0123456789abcdef" for ch in signature)
    ):
        raise ValueError("approval sig must be 128 lowercase hex chars")
    return approval


def _open(org: str) -> LedgerStore:
    if not isinstance(org, str) or not org:
        raise ValueError("org must be a non-empty local slug")
    path = org_ledger_db_path(org)
    if not path.exists():
        raise FileNotFoundError("organization ledger is not founded")
    return LedgerStore(path)


#: Invitation states in which a waiting request can no longer be approved.
_ENDED_INVITES = {
    INVITE_CLAIMED: "invite-already-claimed",
    INVITE_EXHAUSTED: "invite-exhausted",
    INVITE_REVOKED: "invite-withdrawn",
    INVITE_DEAD: "invite-withdrawn",
}


def _terminal_pending(readiness: dict) -> dict | None:
    reason = readiness.get("reason")
    if reason in _TERMINAL_PENDING_REASONS:
        return {"status": "rejected", "reason": reason}
    return None


def context(org: str, invite_ref: str) -> dict:
    """Minting context for one invitation."""
    _require_hex(invite_ref, "invite_ref")
    with _open(org) as store:
        try:
            invite = store.get(invite_ref)
        except KeyError:
            return {"status": "gone", "reason": "invite-not-found"}
        if invite.type != "invite":
            return {"status": "gone", "reason": "invite-not-found"}
        heads = store.heads()
        max_hlc = max(
            (store.get(head).hlc for head in heads),
            default=invite.hlc,
        )
        invite_state = store.fold(now=int(time.time() * 1000)).invites.get(invite_ref)
        if invite_state != INVITE_LIVE:
            if invite_state == INVITE_EXPIRED:
                reason = "invite-expired"
            elif invite_state == INVITE_CLAIMED:
                reason = "invite-already-claimed"
            elif invite_state == INVITE_EXHAUSTED:
                # A multi-use invitation at its bound: the join page resumes
                # on this reason, as on a claimed single-use one.
                reason = "invite-exhausted"
            else:
                reason = "invite-not-found"
            # A consumed invitation still names its ledger: the genesis id is
            # in every event the joiner will fold, so it reveals nothing, and
            # it is what a member who was admitted but whose join page never
            # installed the organization needs to re-derive their persona and
            # finish over the same link (``status`` then ``bootstrap``).
            return {
                "status": "gone",
                "reason": reason,
                "genesis_id": store.ledger.genesis_id,
            }
        return {
            "status": "ok",
            "genesis_id": store.ledger.genesis_id,
            "heads": list(heads),
            "max_hlc": max_hlc.to_list(),
            "granted_role": invite.payload["granted_role"],
            "binding": "key" if "invite_pub" in invite.payload else "token",
            "invite_expiry": invite.payload["expiry"],
            # r7kk4: the sponsor persona public key, copied EXACTLY from the
            # live invite event's own payload — the ledger is the sole source.
            # Never accepted from the request or grant, and never used for
            # authority beyond the fold checks already performed above. It lets
            # the org resolve the inviter's presentation from its member
            # directory, and remains a secondary provenance detail downstream.
            "sponsor_pub": invite.payload["sponsor"],
        }


def submit(org: str, event_wire) -> dict:
    """The invitee's one submit: appended when the fold admits it now (a
    key-bound self-admitting role), staged for approval otherwise. Under an
    approval role the APPROVER admits it later with an admission event
    (:func:`admit`) that carries this signed claim unchanged; the invitee
    never signs again (OrgAdmission.tla admission event, auto-qrmlg.12)."""
    event = Event.from_json(event_wire)
    if event.type != "member.claim":
        raise ValueError("event type must be member.claim")
    with _open(org) as store:
        claim_key = store.claim_key(
            event.payload["invite_ref"],
            event.payload["persona_pub"],
        )
        try:
            invite = store.get(event.payload["invite_ref"])
        except KeyError:
            return {"status": "rejected", "reason": "invite-not-in-ancestry"}
        if invite.type != "invite":
            return {"status": "rejected", "reason": "invite-not-in-ancestry"}

        # Primary TTL enforcement is the org node's online wall clock and
        # deliberately precedes the deterministic event-HLC trial fold.
        if int(time.time() * 1000) > invite.payload["expiry"]:
            return {"status": "rejected", "reason": "invite-expired"}
        if event.parents != store.heads():
            return {"status": "rejected", "reason": "stale-heads"}

        reason = store.evaluate_claim(event)
        if reason is None:
            store.append(event)
            store.drop_pending_claim(claim_key)
            store.refresh_projections()
            _project_member(org, event.payload)
            # The step that admits publishes the checkpoint that includes the
            # member (OrgAdmission.tla P2), signed by this node's hot delegate.
            from tools.dashboard import membership_checkpoint as cp
            return {
                "status": "admitted",
                "kem_credential": event.payload.get("kem_credential"),
                "checkpoint": cp.publish_after_membership_change(org),
            }
        if reason == R_APPROVAL_MISSING:
            store.stage_pending_claim(event)
            readiness = store.evaluate_pending_claim(claim_key)
            terminal = _terminal_pending(readiness)
            if terminal is not None:
                return terminal
            # Heard in Central on every computer of whoever may approve.
            from tools.dashboard import org_join_central
            org_join_central.announce(org, event)
            return {
                "status": "pending",
                "have": readiness["have"],
                "need": readiness["need"],
            }
        return {"status": "rejected", "reason": reason}


def may_answer(org: str, invite_ref: str) -> bool:
    """Whether this computer may answer *invite_ref*: its person could approve
    the request that comes in. A request is kept on the computer that answered
    it, so one kept where nobody may approve is seen by nobody who can say
    yes; the relay then tries the organization's next computer. Judged by the
    fold's own acceptance rule. What can't be read is answered as before."""
    try:
        with _open(org) as store:
            invite = store.get(invite_ref)
            persona = _own_persona(store.ledger.genesis_id)
            if persona is None:
                return True
            state = store.fold(now=int(time.time() * 1000))
            role = invite.payload["granted_role"]
            view = state.role_defs[role]
            member = state.members.get(persona)
            have, need = claim_requirement_status(
                requires=view.claim_requires,
                key_bound="invite_pub" in invite.payload,
                approver_keys={persona, member.current_key if member else persona},
                threshold=view.approver_threshold,
                root=state.root,
                sponsor=invite.payload["sponsor"],
                role=role,
                holds=state.holds,
            )
            return need == 0 or have > 0
    except Exception:
        return True


def _project_member(org: str, claim_payload: dict) -> None:
    try:
        from tools.dashboard import member_directory
        member_directory.project_claim(
            org, claim_payload["persona_pub"], claim_payload.get("profile"),
        )
    except Exception:
        pass  # the admission stands; the directory row is presentation only


def _admission_material(store, pending: dict, readiness: dict, author_key: str) -> dict:
    """What the approver's browser signs into a ``member.admission`` event:
    the invitee's signed claim wire, unchanged; the need-sized admitting
    subset of the gathered approvals plus the authoring approver's own (the
    fold requires the author to be a carried approver); and the current
    heads as parents."""
    carried = set(readiness.get("admitting") or []) | {author_key}
    return {
        "claim": pending["wire"],
        "approvals": [e for e in pending["approvals"] if e["key"] in carried],
        "parents": list(store.heads()),
        "genesis_id": store.ledger.genesis_id,
    }


def admit(org: str, event_wire) -> dict:
    """The approver's admission: append a ``member.admission`` event that
    carries the staged claim, let the fold admit it, then publish the
    checkpoint that includes the member (P2). Refusals are the fold's,
    named; a staged row for that claim is dropped on success."""
    event = Event.from_json(event_wire)
    if event.type != "member.admission":
        raise ValueError("event type must be member.admission")
    claim = Event.from_json(event.payload["claim"])
    with _open(org) as store:
        if event.parents != store.heads():
            return {"status": "rejected", "reason": "stale-heads"}
        # The staging window is the org node's policy, not the fold's: an
        # expired or pre-wire staged row is terminal here, never admitted.
        claim_key = store.claim_key(claim.payload["invite_ref"], claim.payload["persona_pub"])
        if store.get_pending_claim(claim_key) is not None:
            terminal = _terminal_pending(store.evaluate_pending_claim(claim_key))
            if terminal is not None:
                return terminal
        from tools.network.ledger import Ledger
        from tools.network.ledger.fold import fold as _fold
        scratch = Ledger()
        scratch.ingest(store.ledger.events())
        scratch.add(event)
        verdict = _fold(scratch)
        if not verdict.valid.get(event.event_id, False):
            return {"status": "rejected", "reason": verdict.reasons.get(event.event_id, "invalid")}
        store.append(event)
        store.drop_pending_claim(claim_key)
        store.refresh_projections()
        _project_member(org, claim.payload)
        genesis_id = store.ledger.genesis_id
    # Admission grants the newcomer the organization's existing generations
    # (graph://52d41773-fb9 §5.5); without a delegate here, sign-in repairs it.
    from tools.dashboard.unlock_routes import provision_organization_members
    provision_organization_members(org)
    from tools.dashboard import org_join_central
    org_join_central.settle(org)
    from tools.dashboard import membership_checkpoint as cp
    checkpoint = cp.publish_after_membership_change(org)
    out = {
        "status": "admitted",
        "persona_pub": claim.payload["persona_pub"],
        "kem_credential": claim.payload.get("kem_credential"),
        "checkpoint": checkpoint,
    }
    if checkpoint.get("action") == "skipped":
        # No checkpoint-scoped delegate here: the approver's persona is open
        # in this very window, so hand its browser the persona-form record
        # to sign and post (OrgAdmissionEvent.tla ApprovalPublishesCheckpoint;
        # reviewer A2(a) on 8038f999).
        work = _persona_checkpoint_work(org, event.author_key, genesis_id)
        if work is not None:
            out["checkpoint_work"] = work
    return out


def _persona_checkpoint_work(org: str, persona_pub: str, genesis_id: str) -> dict | None:
    """The advancing checkpoint record for *persona_pub* to sign in the
    browser, when it is an eligible checkpointer; None otherwise."""
    from tools.dashboard import membership_checkpoint as cp
    from tools.dashboard.network_routes import NETWORK_BINDING_SET_ID, _first_member

    try:
        binding_member = _first_member(NETWORK_BINDING_SET_ID, org)
        org_uuid = binding_member.payload.get("org_uuid") if binding_member else None
        decision = cp.checkpoint_due(org, persona_pub, ts=int(time.time()),
                                     genesis_id=genesis_id, org_uuid=org_uuid)
        if decision.action == "chain-missing":
            # Adopted by fold without the signed bytes: one registry read
            # attaches them, then decide again (as the sign-on route does).
            from tools.dashboard.network_routes import _adopt_registry_checkpoint
            _adopt_registry_checkpoint(org)
            decision = cp.checkpoint_due(org, persona_pub, ts=int(time.time()),
                                         genesis_id=genesis_id, org_uuid=org_uuid)
    except Exception:
        return None
    if decision.action != "assemble" or decision.sign_with != cp.SIGN_WITH_PERSONA:
        return None
    return {"record": decision.record, "sign_with": decision.sign_with}


#: Ledger events per bootstrap page (~600 B each: ~2.5 MB a page, well under
#: the join channel's per-message backstop). The joiner asks again with
#: ``after`` while ``more`` is set; events() is id-sorted, so index pages
#: are deterministic, and the joiner's append_bundle orders by parents.
BOOTSTRAP_EVENT_PAGE = 4096


#: Domain of the persona's bootstrap proof (ceremony/claim.js signBootstrapProof).
from tools.network.ledger.install import BOOTSTRAP_DOMAIN, bootstrap_statement  # noqa: E402,F401


def _bootstrap_proof_ok(genesis_id, invite_ref: str, persona_pub: str, proof) -> bool:
    """Whether *proof* is *persona_pub*'s signature over this organization and
    invitation: holding the link and naming a member key proves nothing (N6),
    as _h_delegate requires the child's signature for the same reason."""
    from tools.network.idkit import verify_signature

    if not isinstance(proof, str) or not isinstance(genesis_id, str):
        return False
    try:
        verify_signature(persona_pub, proof, bootstrap_statement(genesis_id, invite_ref, persona_pub))
    except Exception:
        return False
    return True


def bootstrap(
    org: str, invite_ref: str, persona_pub: str, after: int = 0, proof=None,
) -> dict:
    """What an ADMITTED member needs to install the organization locally.

    Served over the org:join channel only once the fold shows *persona_pub*
    as a valid member: every ledger event as canonical wire (the joiner
    re-folds from genesis and verifies for itself), the org's registry
    binding (org uuid, root key, registry url — the joiner checks them
    against the genesis event before storing), and the org's presentation.
    A persona the fold does not admit, or a request without the persona's
    signed *proof*, gets ``pending``, never the ledger.
    """
    _require_hex(invite_ref, "invite_ref")
    _require_hex(persona_pub, "persona_pub")
    # The sponsor's adopted record is read BEFORE the events: its ledger_head
    # is an event of this sponsor's append-only ledger, so every event set
    # served after this read contains it, and the joiner's fold at that head
    # succeeds (OrgAdmission.tla: Bootstrap adopts atomically with the
    # snapshot; reviewer deviation D1 on b01b938e).
    checkpoint = _current_checkpoint(org)
    with _open(org) as store:
        if not _bootstrap_proof_ok(store.ledger.genesis_id, invite_ref, persona_pub, proof):
            return {"status": "pending"}
        state = store.fold(now=int(time.time() * 1000))
        member = state.members.get(persona_pub)
        if member is None or not state.valid.get(getattr(member, "claim_id", ""), True):
            return {"status": "pending"}
        after = max(0, int(after))
        page = store.events()[after:after + BOOTSTRAP_EVENT_PAGE]
        events = [event.to_json().decode("utf-8") for event in page]
        more = after + len(page) < len(store.ledger)
        genesis_id = store.ledger.genesis_id
    from tools.graph import settings_ops
    from tools.graph.schemas.network_identity import NETWORK_BINDING_SET_ID
    binding = None
    try:
        rows = settings_ops.read_owned_set(NETWORK_BINDING_SET_ID, org=org).members
        if rows and isinstance(rows[0].payload, dict):
            binding = dict(rows[0].payload)
    except Exception:
        binding = None  # served without a binding; the joiner refuses to install
    own_persona = _own_persona(genesis_id)
    reachability = _reachability_rows(org, own_persona)
    return {"status": "ok", "events": events, "more": more, "binding": binding,
            "member_profiles": _member_profiles(org, reachability, own_persona),
            "reachability_rows": reachability,
            "checkpoint": checkpoint}


def _current_checkpoint(org: str):
    """The sponsor's currently adopted membership checkpoint record, served
    with the bundle so the joiner adopts it by folding the bundled events at
    its ledger_head (OrgAdmission.tla, rule bundle_adopt). The record is a
    hint the joiner recomputes, never trusted: a record whose members_root the
    joiner's own fold does not reproduce is refused at install. None when this
    sponsor has adopted nothing yet (the joiner then installs without a
    checkpoint and reports it)."""
    try:
        from tools.dashboard import membership_checkpoint as cp
        record = cp._cached_adopted(org)
    except Exception:
        return None
    return dict(record) if isinstance(record, dict) else None


#: Bound on the rows a bootstrap reply seeds a joiner with. The reply is one
#: message over the org:join channel; a 5,000-member directory with photos
#: would be ~60 MB of JSON, and the fleet engine replicates the same rows to
#: the joiner on its first pull anyway. A joiner needs SOME peers to dial,
#: not every peer: the sponsor's own row first, then the machines this node
#: has most recently synced with (the scheduler's per-peer success stamps,
#: keyed by the same serving machine key the reachability row is).
BOOTSTRAP_ROW_CAP = 1024


def _own_persona(genesis_id: object) -> str | None:
    """The serving operator's persona in this org, so their own rows lead."""
    try:
        from tools.graph import org_ops

        return org_ops.persona_pub_for_org(genesis_id)
    except Exception:
        return None


def _peer_recency(path) -> dict[str, int]:
    """Serving machine pub -> newest successful pull from it, from the org
    scope's own fleet-sync peer state. Empty when nothing has synced."""
    try:
        from tools.network.fleet_sync_scheduler import SQLiteFleetSyncStore

        return dict(SQLiteFleetSyncStore(path).peer_last_success())
    except Exception:
        return {}


def _reachability_rows(org: str, own_persona: str | None = None,
                       cap: int = BOOTSTRAP_ROW_CAP) -> list:
    """The org's replicated reachability rows (auto-mldvv), so a joiner's
    first pull has somewhere to dial before its own rows have crossed.
    Bounded to *cap*: own rows first, then most recently synced with."""
    try:
        from tools.graph.db import _org_db_path
        from tools.network.fleet_org_reachability import read_rows

        path = _org_db_path(org)
        rows = [{"key": key, **payload} for key, payload in read_rows(path).items()
                if isinstance(payload, dict)]
    except Exception:
        return []
    if len(rows) <= cap:
        recency = {}
    else:
        recency = _peer_recency(path)

    def rank(row: dict) -> tuple:
        own = 0 if own_persona and row.get("persona_pub") == own_persona else 1
        synced = -int(recency.get(str(row.get("key")), 0) or 0)
        published = -int(row.get("updated_at") or 0)
        return (own, synced, published, str(row.get("key")))

    rows.sort(key=rank)
    return rows[:cap]


def _member_profiles(org: str, reachability: list, own_persona: str | None,
                     cap: int = BOOTSTRAP_ROW_CAP) -> list:
    """Directory rows for the joiner's first render: name and byline only
    (the photo replicates with the row on the first org pull; the listing
    shows initials until then), for the personas the reachability rows name
    plus the sponsor, then the rest of the directory up to *cap*."""
    from tools.dashboard import member_directory

    profiles = {row["persona_pub"]: row for row in member_directory.rows(org)}
    order: list[str] = []
    if own_persona and own_persona in profiles:
        order.append(own_persona)
    for row in reachability:
        persona = row.get("persona_pub")
        if isinstance(persona, str) and persona in profiles and persona not in order:
            order.append(persona)
    for persona in profiles:
        if persona not in order:
            order.append(persona)
    out = []
    for persona in order[:cap]:
        row = dict(profiles[persona])
        row.pop("avatar", None)
        out.append(row)
    return out


def status(org: str, invite_ref: str, persona_pub: str) -> dict:
    """Pending/admitted/absent status derived from staging plus the fold."""
    _require_hex(invite_ref, "invite_ref")
    _require_hex(persona_pub, "persona_pub")
    with _open(org) as store:
        claim_key = store.claim_key(invite_ref, persona_pub)
        state = store.fold(now=int(time.time() * 1000))
        # The ledger before the staged row: a request that reached two
        # computers and was approved on the other one stays staged here.
        member = state.members.get(persona_pub)
        if member is not None and member.invite_id == invite_ref:
            return {"status": "admitted"}
        pending = store.get_pending_claim(claim_key)
        if pending is not None:
            readiness = store.evaluate_pending_claim(claim_key)
            terminal = _terminal_pending(readiness)
            if terminal is not None:
                return terminal
            # Nobody can approve it any more: the waiting page is told so.
            ended = _ENDED_INVITES.get(state.invites.get(invite_ref))
            if ended is not None:
                return {"status": "rejected", "reason": ended}
            invite = store.get(invite_ref)
            return {
                "status": "pending",
                # Derived from the staged claim and its ledger, never
                # accepted from the client.
                "genesis_id": store.ledger.genesis_id,
                "granted_role": invite.payload["granted_role"],
                "have": readiness["have"],
                "need": readiness["need"],
                "approvals": pending["approvals"],
                # The verdict-computed, need-sized subset the approver's
                # admission event will carry.
                "admitting": readiness["admitting"],
            }
        return {"status": "absent"}


def countersign(
    org: str,
    invite_ref: str,
    persona_pub: str,
    approval: dict,
) -> dict:
    """Gate one countersignature through the fold's single authority core."""
    _require_hex(invite_ref, "invite_ref")
    _require_hex(persona_pub, "persona_pub")
    _require_approval(approval)
    with _open(org) as store:
        claim_key = store.claim_key(invite_ref, persona_pub)
        pending = store.get_pending_claim(claim_key)
        if pending is None:
            return {"status": "absent"}
        if pending["invite_ref"] != invite_ref or pending["persona_pub"] != persona_pub:
            return {"status": "absent"}
        readiness = store.evaluate_pending_claim(claim_key)
        terminal = _terminal_pending(readiness)
        if terminal is not None:
            return terminal

        # Verify before authority feedback. add_pending_approval re-verifies
        # at the persistence boundary, preserving the store's fail-closed
        # contract even though the service must gate before merge.
        try:
            verify_signature(
                approval["key"],
                approval["sig"],
                approval_signing_input("member.claim", pending["body"]),
            )
        except IdkitError:
            return {"status": "rejected", "reason": "bad-signature"}

        invite = store.get(invite_ref)
        role = invite.payload["granted_role"]
        authority = store.fold(now=pending["hlc_ts"])
        role_view = authority.role_defs[role]
        have, _need = claim_requirement_status(
            requires=role_view.claim_requires,
            key_bound="invite_pub" in invite.payload,
            approver_keys=[approval["key"]],
            threshold=role_view.approver_threshold,
            root=authority.root,
            sponsor=invite.payload["sponsor"],
            role=role,
            holds=authority.holds,
        )
        if have == 0:
            return {
                "status": "rejected",
                "reason": "approver-not-authorized",
            }

        try:
            store.add_pending_approval(claim_key, approval)
        except SignatureError:
            return {"status": "rejected", "reason": "bad-signature"}
        readiness = store.evaluate_pending_claim(claim_key)
        terminal = _terminal_pending(readiness)
        if terminal is not None:
            return terminal
        if readiness["ready"]:
            # This approver completes the threshold: hand back what its
            # browser signs into the admission event (the invitee's claim
            # unchanged plus the counted approvals), re-read so the row's
            # merged approvals are what is carried.
            pending = store.get_pending_claim(claim_key)
            return {
                "status": "ready",
                "have": readiness["have"],
                "need": readiness["need"],
                "kem_credential": pending["body"].get("kem_credential"),
                "admitting": readiness["admitting"],
                "admission": _admission_material(store, pending, readiness, approval["key"]),
            }
        return {
            "status": "pending",
            "have": readiness["have"],
            "need": readiness["need"],
        }
