"""The membership claim flow, end to end over the org:join channel path.

The acceptance the claim protocol actually needs, with no web page: a
REAL founded org (found_org_ledger), a REAL bearer invite, a REAL
org:join link-grant Setting (so check_grant's I9 gate is the actual
gate), the REAL connector handler, and the REAL claim_service. The only
double is the transport — the test calls ``handler(token, message)``
with exactly the bytes the connector hands it, because the relay routes
opaque frames and is provably outside the trust path.

Covers the full protocol walk, the negative walks through that same
real path, and the bearer-safety invariant end to end (a token-bound
claim never admits on submit alone — proven here through the shipped
service and dispatch, not only at the fold).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import time
import json
import os

import pytest

from tools.dashboard import claim_service, link_serving
from tools.graph import settings_ops
from tools.graph.schemas.network_identity import (
    NETWORK_LINK_GRANT_REVISION,
    NETWORK_LINK_GRANT_SET_ID,
)
from tools.network.idkit import KeyPair, derive_persona, generate_token
from tools.network.ledger import HLC, LedgerStore, make_event, org_ledger_db_path, sign_approval, sign_delegate_proof
from tools.network.ledger.claims import make_admission, mint_member_claim
from tools.network.ledger.found import found_org_ledger

ORG = "claimorg"
ORG_ID = "018f6b2a-7c4d-7e11-8a3b-9d5c1e2f4a6b"
TOKEN = "ab" * 16  # relay link tokens are 32 hex chars
T0 = 1_800_000_000_000
FAR = T0 + 10**9

# A bounded portable org icon: the shape the icon routes write into
# autonomy.org.icon_data_uri (auto-j1y0z). Byte content is arbitrary here — the
# serving edge re-checks only the prefix, the char bound, and the decoded byte
# bound, not the WebP internals.
ICON_WEBP = "data:image/webp;base64," + base64.b64encode(b"RIFFxxxxWEBP-bytes").decode()


class World:
    """A founded org with a bearer invite and a live org:join grant."""

    def __init__(self, tmp_path, *, base_ts=T0, expiry=FAR):
        self.expiry = expiry
        from tools.graph.db import GraphDB

        GraphDB.create_org_db(ORG, root=tmp_path).close()
        self.store = LedgerStore(org_ledger_db_path(ORG))
        self.root = KeyPair.generate()
        self.owner_seed = os.urandom(32)
        self.founded = found_org_ledger(
            self.store, org_id=ORG_ID, org_root=self.root,
            personal_root_seed=self.owner_seed, now=base_ts,
        )
        self._ts = base_ts + 10_000
        # An admin-ack role with threshold 1, and a delegated approver.
        self._emit(self.root, {
            "type": "role.define", "name": "member", "scope_set": ["link:publish"],
            "claim_requires": "admin-ack", "version": 1,
        })
        self.admin = KeyPair.generate()
        self._emit(self.root, {
            "type": "delegate", "child_pub": self.admin.public_hex,
            "scope": ["role:grant:member"], "can_redelegate": False,
            "grant_nonce": "36" * 32,
            "proof": sign_delegate_proof(
                self.admin, self.founded.genesis_id,
                self.root.public_hex, ["role:grant:member"], grant_nonce="36" * 32,
            ),
        })
        self.token = generate_token()
        self.invite_ref = self._emit(self.root, {
            "type": "invite", "granted_role": "member", "expiry": self.expiry,
            "sponsor": self.root.public_hex,
            "token_hash": hashlib.sha256(self.token.encode()).hexdigest(),
        })
        self.store.close()
        self._publish_grant()
        # r7kk4: op:context now REQUIRES the org's own autonomy.org identity
        # row (a valid name+color) — without it the org presentation is
        # unavailable and no ledger/role/sponsor material is served. The invite
        # sponsor is the org root persona; expose it for the member-directory
        # tests below.
        self.sponsor_pub = self.root.public_hex
        self.publish_org_identity()
        self.invitee_seed = os.urandom(32)
        self.persona = derive_persona(self.invitee_seed, self.founded.genesis_id)

    def publish_org_identity(self, **overrides):
        """Write the org's OWN autonomy.org#3 identity row (name/color/byline/
        icon). Overrides replace fields; a field set to ``None`` is omitted."""
        from tools.graph.schemas.org import ORG_REVISION, ORG_SET_ID

        payload = {
            "name": "Claim Org", "color": "#123456",
            "byline": "secure by default", "icon_data_uri": ICON_WEBP,
        }
        payload.update(overrides)
        payload = {k: v for k, v in payload.items() if v is not None}
        settings_ops.add_setting(
            ORG_SET_ID, ORG_REVISION, ORG, payload, org=ORG, state="raw",
        )

    def publish_member_profile(self, persona_pub, **fields):
        """Write one autonomy.org.member-profile#1 row keyed by *persona_pub*."""
        from tools.graph.schemas.org_member_profile import (
            MEMBER_PROFILE_REVISION,
            MEMBER_PROFILE_SET_ID,
        )

        payload = {"display_name": "Ada Founder"}
        payload.update(fields)
        settings_ops.add_setting(
            MEMBER_PROFILE_SET_ID, MEMBER_PROFILE_REVISION, persona_pub, payload,
            org=ORG, state="raw",
        )

    def attach(self, path, *, mime, org=ORG):
        """Insert a raw attachment row in *org*'s graph DB; return its id."""
        from tools.graph.db import GraphDB
        from tools.graph.models import Attachment

        db = GraphDB.for_org(org)
        try:
            att = Attachment(
                filename=os.path.basename(str(path)), mime_type=mime,
                file_path=str(path),
            )
            db.insert_attachment(att)
        finally:
            db.close()
        return att.id

    def _emit(self, author, payload):
        self._ts += 1_000
        return self.store.append(
            make_event(author, payload, sorted(self.store.heads()), HLC(self._ts))
        )

    def _publish_grant(self):
        """The REAL local grant row the I9 gate reads (never a stub)."""
        settings_ops.add_setting(
            NETWORK_LINK_GRANT_SET_ID, NETWORK_LINK_GRANT_REVISION, TOKEN,
            {
                "token": TOKEN,
                "target_uuid": ORG_ID,
                "target_type": "org:join",
                "invite_ref": self.invite_ref,
                "subject": {"kind": "operator", "id": "join-issuer"},
                "url": f"https://relay.auto.network/l/{TOKEN}",
                "issued_at": "2026-07-26T00:00:00Z",
                "meta": {},
            },
            org=ORG, state="raw",
        )

    # -- the transport seam: exactly the bytes the connector hands over ----

    def channel(self, request: dict, token: str = TOKEN) -> dict | bytes:
        handler = link_serving.make_grant_handler(ORG)
        raw = asyncio.run(handler(token, json.dumps(request).encode()))
        if raw in (link_serving.REFUSED, link_serving.BAD_REQUEST):
            return raw
        return json.loads(raw.split(b"\n", 1)[0])

    def mint(self, context: dict, approvals=()):
        """Mint as claim.js does: once, at the current heads."""
        heads = context["heads"]
        ts, count = context["max_hlc"]
        hlc = HLC(ts + 1_000, 0) if count is not None else HLC(ts + 1_000)
        event, _ = mint_member_claim(
            self.invitee_seed, context["genesis_id"],
            invite_ref=self.invite_ref, heads=heads, hlc=hlc,
            token=self.token, approvals=approvals,
        )
        return event

    def advance_heads_past_invite_expiry(self):
        """Make current-frontier finalization late without expiring wall time."""
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            filler = KeyPair.generate()
            store.append(make_event(
                self.root,
                {
                    "type": "delegate",
                    "child_pub": filler.public_hex,
                    "scope": ["link:publish"],
                    "can_redelegate": False,
                    "grant_nonce": "37" * 32,
                    "proof": sign_delegate_proof(
                        filler, store.ledger.genesis_id,
                        self.root.public_hex, ["link:publish"], grant_nonce="37" * 32,
                    ),
                },
                store.heads(),
                HLC(FAR + 1_000),
            ))

    def members(self):
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            return store.fold().members


@pytest.fixture
def world(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path))
    monkeypatch.delenv("GRAPH_DB", raising=False)  # real per-org settings stores
    # personal is a LOCAL store: it resolves BESIDE the orgs dir (i.e. under the
    # worker-shared tmp parent), not inside this test's tmp_path. Under a
    # loadfile/loadscope xdist distribution every test in this module runs in
    # one worker, so the row survives between tests — create it only when it is
    # not already there, or the second test in the worker hits FileExistsError.
    from tools.graph.db import _org_db_path
    if not _org_db_path("personal", tmp_path).exists():
        GraphDB.create_org_db("personal", type_="personal", root=tmp_path).close()
    yield World(tmp_path)
    GraphDB.close_all_pooled()


# -- the full protocol walk -------------------------------------------------------


def test_full_claim_flow_over_the_join_channel(world):
    # 1. context — the invitee learns where and what to mint against.
    context = world.channel({"v": 1, "op": "context"})
    assert context["status"] == "ok"
    assert context["genesis_id"] == world.founded.genesis_id
    assert context["granted_role"] == "member"
    assert context["binding"] == "token"
    assert context["invite_expiry"] == FAR

    # 2. submit — bearer safety: a token-bound claim STAGES, never admits.
    claim = world.mint(context)
    pending = world.channel({
        "v": 1, "op": "submit", "event": claim.to_json().decode("utf-8"),
    })
    assert pending["status"] == "pending"
    assert (pending["have"], pending["need"]) == (0, 1)
    assert world.persona.public_hex not in world.members()

    # It is a STAGING row, not a ledger event.
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        claim_key = store.claim_key(world.invite_ref, world.persona.public_hex)
        assert store.get_pending_claim(claim_key) is not None
        assert claim.event_id not in store.ledger

    # 3. status — pending, over the channel.
    status = world.channel({
        "v": 1, "op": "status", "persona_pub": world.persona.public_hex,
    })
    assert (status["status"], status["have"], status["need"]) == ("pending", 0, 1)

    # 4. countersign — the org-internal approver path (not a channel op).
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        body = store.get_pending_claim(claim_key)["body"]
    ready = claim_service.countersign(
        ORG, world.invite_ref, world.persona.public_hex,
        sign_approval(world.admin, "member.claim", body),
    )
    assert ready["status"] == "ready"
    assert (ready["have"], ready["need"]) == (1, 1)
    assert ready["admitting"] == [world.admin.public_hex]

    # Approval latency advances the org beyond the invite's causal expiry.
    # A current-frontier re-mint remains rejected; only the approver's
    # admission event, carrying the staged claim, admits.
    world.advance_heads_past_invite_expiry()
    current_context = world.channel({"v": 1, "op": "context"})

    # 5. the APPROVER admits with an admission event carrying the staged
    # claim unchanged plus the counted approvals (OrgAdmission.tla admission
    # event); the invitee never submits again. A fresh invitee submit at the
    # current frontier is still refused: the invite expired.
    current_frontier = world.mint(current_context)
    assert world.channel({
        "v": 1, "op": "submit",
        "event": current_frontier.to_json().decode("utf-8"),
    }) == {"v": 1, "status": "rejected", "reason": "invite-expired"}
    assert ready["admission"]["claim"] == claim.to_json().decode("utf-8")
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        heads = list(store.heads())
        max_ts = max(store.get(h).hlc.ts for h in heads)
    admission = make_admission(
        world.admin, dict(ready["admission"], parents=heads), HLC(max_ts + 1_000))
    admitted = claim_service.admit(ORG, admission.to_json())
    assert admitted["status"] == "admitted"

    # 6. the member is real, and the staging row is gone.
    member = world.members()[world.persona.public_hex]
    assert member.roles == ("member",)
    assert member.invite_id == world.invite_ref
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        assert store.get_pending_claim(claim_key) is None
    assert world.channel({
        "v": 1, "op": "status", "persona_pub": world.persona.public_hex,
    })["status"] == "admitted"


def test_status_is_absent_before_any_submit(world):
    assert world.channel({
        "v": 1, "op": "status", "persona_pub": world.persona.public_hex,
    })["status"] == "absent"


# -- negative walks through the same real path -------------------------------------


def test_unauthorized_countersignature_is_rejected_and_not_merged(world):
    context = world.channel({"v": 1, "op": "context"})
    world.channel({
        "v": 1, "op": "submit", "event": world.mint(context).to_json().decode("utf-8"),
    })
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        claim_key = store.claim_key(world.invite_ref, world.persona.public_hex)
        body = store.get_pending_claim(claim_key)["body"]
    stranger = KeyPair.generate()
    verdict = claim_service.countersign(
        ORG, world.invite_ref, world.persona.public_hex,
        sign_approval(stranger, "member.claim", body),
    )
    assert verdict["status"] == "rejected"
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        assert store.get_pending_claim(claim_key)["approvals"] == []  # not merged
    assert world.channel({
        "v": 1, "op": "status", "persona_pub": world.persona.public_hex,
    })["have"] == 0


def test_wrong_token_is_a_hard_reject_and_never_staged(world):
    context = world.channel({"v": 1, "op": "context"})
    event, _ = mint_member_claim(
        world.invitee_seed, context["genesis_id"], invite_ref=world.invite_ref,
        heads=context["heads"], hlc=HLC(context["max_hlc"][0] + 1_000),
        token="ff" * 32,
    )
    verdict = world.channel({
        "v": 1, "op": "submit", "event": event.to_json().decode("utf-8"),
    })
    assert verdict["status"] == "rejected"
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        assert store.get_pending_claim(
            store.claim_key(world.invite_ref, world.persona.public_hex)
        ) is None


def test_foreign_invite_ref_hits_the_anti_enumeration_refusal(world):
    """The channel is scoped to its grant's invitation (defence in depth)."""
    context = world.channel({"v": 1, "op": "context"})
    event, _ = mint_member_claim(
        world.invitee_seed, context["genesis_id"], invite_ref="9c" * 32,
        heads=context["heads"], hlc=HLC(context["max_hlc"][0] + 1_000),
        token=world.token,
    )
    assert world.channel({
        "v": 1, "op": "submit", "event": event.to_json().decode("utf-8"),
    }) == link_serving.REFUSED


def test_unknown_token_never_reveals_the_org(world):
    assert world.channel({"v": 1, "op": "context"}, token="cd" * 16) == (
        link_serving.REFUSED
    )


def test_join_channel_refuses_content_ops(world):
    for op in ("fetch", "head"):
        assert world.channel({"v": 1, "op": op}) == link_serving.REFUSED


# -- bearer safety, end to end through the shipped stack ---------------------------


def test_bearer_claim_cannot_admit_without_a_countersignature(world):
    """The invariant, proven through the real service and dispatch: the
    invitee holding a VALID token still cannot self-admit, and repeated
    submits never promote the claim."""
    context = world.channel({"v": 1, "op": "context"})
    wire = world.mint(context).to_json().decode("utf-8")
    for _ in range(3):
        verdict = world.channel({"v": 1, "op": "submit", "event": wire})
        assert verdict["status"] == "pending"
    assert world.persona.public_hex not in world.members()


# -- cz4fb: approval latency crossing the invite expiry ----------------------------


def test_finalize_after_the_invite_expires(tmp_path, monkeypatch):
    """The auto-cz4fb crux, end to end: a claim staged BEFORE expiry
    finalizes AFTER it, with the server wall clock genuinely past the
    invite's expiry AND the frontier drifted — the two conditions that
    each independently refuse a non-pinned submit.
    """
    from tools.graph.db import GraphDB

    # Isolation FIRST: without AUTONOMY_ORGS_DIR the org paths resolve to
    # the operator's real data/orgs/ (this test builds its own World
    # rather than taking the `world` fixture, so it must set the env
    # itself).
    GraphDB.close_all_pooled()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    # personal is a worker-shared LOCAL store (beside the orgs dir); create it
    # only when absent so a prior world-fixture test in this worker does not
    # collide (FileExistsError).
    from tools.graph.db import _org_db_path
    if not _org_db_path("personal", tmp_path).exists():
        GraphDB.create_org_db("personal", type_="personal", root=tmp_path).close()

    # Align the org's logical clock with real wall time so the invite can
    # expire for real between the initial submit and the finalize.
    real_now = int(time.time() * 1000)
    world = World(tmp_path, base_ts=real_now - 300_000, expiry=real_now + 60_000)

    context = world.channel({"v": 1, "op": "context"})
    claim = world.mint(context)
    assert claim.hlc.ts <= world.expiry  # entered while the invite was live
    assert world.channel({
        "v": 1, "op": "submit", "event": claim.to_json().decode("utf-8"),
    })["status"] == "pending"

    with LedgerStore(org_ledger_db_path(ORG)) as store:
        claim_key = store.claim_key(world.invite_ref, world.persona.public_hex)
        body = store.get_pending_claim(claim_key)["body"]
    ready = claim_service.countersign(
        ORG, world.invite_ref, world.persona.public_hex,
        sign_approval(world.admin, "member.claim", body),
    )
    assert ready["status"] == "ready"

    # Approval took an hour: the frontier drifts AND the invite expires.
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        store.append(make_event(
            world.root,
            (lambda k: {"type": "delegate", "child_pub": k.public_hex,
             "scope": ["link:publish"], "can_redelegate": False,
             "grant_nonce": "38" * 32,
             "proof": sign_delegate_proof(
                 k, store.ledger.genesis_id, world.root.public_hex,
                 ["link:publish"], grant_nonce="38" * 32,
             )})(KeyPair.generate()),
            sorted(store.heads()), HLC(real_now + 120_000),
        ))
        approvals = store.get_pending_claim(claim_key)["approvals"]
    monkeypatch.setattr(
        claim_service.time, "time", lambda: (real_now + 3_600_000) / 1000
    )

    # A fresh invitee submit is refused — both gates are genuinely armed.
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        current_heads = sorted(store.heads())
    stale, _ = mint_member_claim(
        world.invitee_seed, world.founded.genesis_id,
        invite_ref=world.invite_ref, heads=current_heads,
        hlc=HLC(real_now + 3_650_000), token=world.token, approvals=approvals,
    )
    assert world.channel({
        "v": 1, "op": "submit", "event": stale.to_json().decode("utf-8"),
    })["status"] == "rejected"

    # The approver's admission event admits, past expiry and past the
    # drift: the carried claim keeps its pre-expiry timestamp.
    admission = make_admission(
        world.admin, dict(ready["admission"], parents=current_heads),
        HLC(real_now + 3_660_000))
    verdict = claim_service.admit(ORG, admission.to_json())
    assert verdict["status"] == "admitted", verdict
    member = world.members()[world.persona.public_hex]
    assert member.roles == ("member",)
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        assert store.get_pending_claim(claim_key) is None  # staging cleared
    GraphDB.close_all_pooled()


# -- r7kk4: authenticated organization + sponsor presentation over op:context --
#
# After the fragment-k handshake authenticates the org endpoint, a successful
# ledger context is enriched with ONE bounded, provenance-clean org and sponsor
# presentation assembled ONLY from the org's own identity Setting, the live
# invite event, and the member-profile directory. These vectors drive the REAL
# claim_service + Settings + attachment paths (graph://4f9e881c-a9 §§4,6,9).

#: Fields a context reply must NEVER carry — no attachment id, path, URL,
#: personal/org root, private key, bearer, or registry metadata.
_FORBIDDEN_CONTEXT_KEYS = frozenset({
    "avatar", "avatar_ref", "attachment", "attachment_id", "icon_attachment_id",
    "file_path", "path", "url", "favicon", "favicon_url", "root_pub",
    "personal_root", "org_root", "private_key", "seed", "bearer", "token",
    "token_hash", "registry", "envelope",
})


def _assert_no_forbidden(reply):
    leaked = _FORBIDDEN_CONTEXT_KEYS & set(reply)
    assert not leaked, f"context leaked forbidden field(s): {sorted(leaked)}"


def test_context_carries_org_and_complete_sponsor_presentation(world, tmp_path):
    blob = tmp_path / "ada.webp"
    blob.write_bytes(b"\x00webp-avatar-bytes")
    world.publish_member_profile(
        world.sponsor_pub, display_name="Ada", byline="founder",
        avatar=world.attach(blob, mime="image/webp"),
    )
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx["status"] == "ok"
    # org presentation from the org's OWN autonomy.org row
    assert ctx["org_name"] == "Claim Org"
    assert ctx["org_color"] == "#123456"
    assert ctx["org_description"] == "secure by default"
    assert ctx["org_icon"] == ICON_WEBP
    # sponsor_pub is copied EXACTLY from the live invite event
    assert ctx["sponsor_pub"] == world.sponsor_pub
    # sponsor presentation resolved through the member directory
    assert ctx["sponsor_name"] == "Ada"
    assert ctx["sponsor_byline"] == "founder"
    assert ctx["sponsor_avatar"] == (
        "data:image/webp;base64,"
        + base64.b64encode(b"\x00webp-avatar-bytes").decode()
    )
    # the ledger fields still ride along, and nothing forbidden leaks
    assert ctx["genesis_id"] == world.founded.genesis_id
    assert ctx["granted_role"] == "member"
    _assert_no_forbidden(ctx)


def test_context_sponsor_pub_only_when_no_member_profile(world):
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx["status"] == "ok"
    assert ctx["sponsor_pub"] == world.sponsor_pub
    # No profile row: honest authorized-member fallback — a name is NEVER
    # fabricated, and the optional human fields are simply absent.
    assert "sponsor_name" not in ctx
    assert "sponsor_byline" not in ctx
    assert "sponsor_avatar" not in ctx
    _assert_no_forbidden(ctx)


def test_context_ignores_a_wrong_persona_profile_row(world):
    # A directory row keyed by a DIFFERENT persona must not attach to this
    # sponsor. The sponsor stays pub-only.
    world.publish_member_profile("cd" * 32, display_name="Somebody Else")
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx["sponsor_pub"] == world.sponsor_pub
    assert "sponsor_name" not in ctx


def test_context_omits_remote_avatar_url(world):
    world.publish_member_profile(
        world.sponsor_pub, display_name="Ada",
        avatar="https://cdn.example/ada.png",
    )
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx["sponsor_name"] == "Ada"
    assert "sponsor_avatar" not in ctx
    _assert_no_forbidden(ctx)


def test_context_omits_oversized_avatar(world, tmp_path):
    big = tmp_path / "big.webp"
    big.write_bytes(b"\x00" * (link_serving._SPONSOR_AVATAR_MAX_BYTES + 1))
    world.publish_member_profile(
        world.sponsor_pub, display_name="Ada",
        avatar=world.attach(big, mime="image/webp"),
    )
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx["sponsor_name"] == "Ada"
    assert "sponsor_avatar" not in ctx


def test_context_omits_wrong_org_avatar(world, tmp_path):
    # An attachment that lives in a DIFFERENT org's store is not found by the
    # owned (peers=[]) read, so it cannot become this org's sponsor avatar.
    blob = tmp_path / "foreign.webp"
    blob.write_bytes(b"\x00foreign-bytes")
    foreign_ref = world.attach(blob, mime="image/webp", org="personal")
    world.publish_member_profile(
        world.sponsor_pub, display_name="Ada", avatar=foreign_ref,
    )
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx["sponsor_name"] == "Ada"
    assert "sponsor_avatar" not in ctx


def _remove_org_identity():
    from tools.graph.schemas.org import ORG_SET_ID

    for m in settings_ops.read_owned_set(
        ORG_SET_ID, org=ORG, target_revision=3,
    ).members:
        settings_ops.remove_setting(m.id, org=ORG)


def test_context_unavailable_when_org_identity_missing(world):
    # No autonomy.org row → required org presentation is unavailable → the
    # bounded unavailable envelope, and NO ledger/role/sponsor/join material.
    _remove_org_identity()
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx == {
        "v": 1, "status": "unavailable",
        "reason": "organization-profile-unavailable",
    }
    # None of the successful-context material rides along on the failure.
    for forbidden in ("granted_role", "genesis_id", "sponsor_pub", "heads"):
        assert forbidden not in ctx


def test_context_unavailable_on_malformed_org_color(world):
    # A row whose color is not #rrggbb is malformed presentation → unavailable,
    # never a plausible-looking header built from a bad row.
    _remove_org_identity()
    world.publish_org_identity(color="not-a-hex")
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx == {
        "v": 1, "status": "unavailable",
        "reason": "organization-profile-unavailable",
    }


def test_context_never_falls_back_to_generated_uuid_label(world):
    # The org header is the org's OWN name, never the org id/slug the identity
    # cascade would synthesize. Even with the slug and org id in play, the
    # served name is the row's, and the raw id never appears as a label.
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx["org_name"] == "Claim Org"
    assert ctx["org_name"] not in (ORG, ORG_ID)
    assert ORG_ID not in ctx.values()


def test_context_after_admission_is_gone_but_names_the_ledger(world):
    """A member whose join page was closed before the install can come back
    on the same link: context refuses a new claim (the invitation is used
    up) but carries the genesis id, so the page re-derives the persona and
    finishes with status + bootstrap. Nothing here admits anyone."""
    context = world.channel({"v": 1, "op": "context"})
    claim = world.mint(context)
    world.channel({"v": 1, "op": "submit", "event": claim.to_json().decode("utf-8")})
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        claim_key = store.claim_key(world.invite_ref, world.persona.public_hex)
        body = store.get_pending_claim(claim_key)["body"]
    ready = claim_service.countersign(
        ORG, world.invite_ref, world.persona.public_hex,
        sign_approval(world.admin, "member.claim", body),
    )
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        heads = list(store.heads())
        max_ts = max(store.get(h).hlc.ts for h in heads)
    admission = make_admission(
        world.admin, dict(ready["admission"], parents=heads), HLC(max_ts + 1_000))
    assert claim_service.admit(ORG, admission.to_json())["status"] == "admitted"

    after = world.channel({"v": 1, "op": "context"})
    assert after["status"] == "gone"
    assert after["reason"] in ("invite-already-claimed", "invite-exhausted")
    assert after["genesis_id"] == world.founded.genesis_id
    # The gone reply carries nothing else a fresh joiner could mint against.
    assert "heads" not in after and "max_hlc" not in after
    # And the admitted persona still finishes over the same channel.
    assert world.channel({
        "v": 1, "op": "status", "persona_pub": world.persona.public_hex,
    })["status"] == "admitted"
    material = world.channel({
        "v": 1, "op": "bootstrap", "persona_pub": world.persona.public_hex, "after": 0,
        "proof": world.persona.sign_hex(claim_service.bootstrap_statement(
            world.founded.genesis_id, world.invite_ref, world.persona.public_hex)),
    })
    assert material["status"] == "ok"
    assert material["events"]
    # The organization's own short name comes along, for one's dashboard to take;
    # somebody who only holds the link isn't told it.
    assert material["org_slug"] == ORG and "org_slug" not in after
