"""Isolation: the org:join link serves the organization only to a proven member.

Finding N6 (bead auto-pzvxi): the ``bootstrap`` op of an org:join channel
returns every ledger event, the registry binding, the member directory and
the machines' reachability rows to the persona named in the request. The
property tested here: holding a join link is not membership. A link holder
who has not proven they hold an admitted member's key gets no ledger, no
directory and no addresses, whatever key they name.

Real path end to end: a founded org ledger, a real org:join grant Setting
(the gate ``check_grant`` reads), the real connector handler and the real
claim_service. The only double is the transport: the test hands the handler
the bytes the relay would.
"""
from __future__ import annotations

import hashlib

import pytest

from tools.dashboard.tests.test_join_channel_integration import (  # noqa: F401  (fixture)
    FAR,
    LedgerStore,
    World,
    org_ledger_db_path,
    world,
)
from tools.dashboard.tests.test_join_channel_integration import ORG_ID
from tools.graph import settings_ops
from tools.graph.schemas.network_identity import (
    NETWORK_LINK_GRANT_REVISION,
    NETWORK_LINK_GRANT_SET_ID,
)
from tools.network.idkit import KeyPair, derive_persona, generate_token

MEMBER_LINK = "cd" * 16  # a second org:join link, for the member-minted invitation


def _member_invite(world: World) -> KeyPair:
    """Re-point the link at an invitation the FOUNDER (an admitted owner
    persona) minted, as an inviting member does; return the founder key."""
    founder = derive_persona(world.owner_seed, world.founded.genesis_id)
    world.store = LedgerStore(org_ledger_db_path("claimorg"))
    world.token = generate_token()
    world.invite_ref = world._emit(founder, {
        "type": "invite", "granted_role": "member", "expiry": FAR,
        "sponsor": founder.public_hex,
        "token_hash": hashlib.sha256(world.token.encode()).hexdigest(),
    })
    world.store.close()
    settings_ops.add_setting(
        NETWORK_LINK_GRANT_SET_ID, NETWORK_LINK_GRANT_REVISION, MEMBER_LINK,
        {
            "token": MEMBER_LINK, "target_uuid": ORG_ID, "target_type": "org:join",
            "invite_ref": world.invite_ref,
            "subject": {"kind": "operator", "id": "join-issuer"},
            "url": f"https://relay.auto.network/l/{MEMBER_LINK}",
            "issued_at": "2026-07-26T00:00:00Z", "meta": {},
        },
        org="claimorg", state="raw",
    )
    channel = world.channel
    world.channel = lambda request, token=MEMBER_LINK: channel(request, token)
    return founder


@pytest.fixture
def linked(world):
    founder = _member_invite(world)
    # Something to leak: the founder's directory row.
    world.publish_member_profile(founder.public_hex, display_name="Ada Founder")
    return world, founder


def test_a_link_holder_naming_the_sponsor_gets_no_ledger(linked):
    """N6: the holder asks context for the sponsor's key, then asks bootstrap
    as that key. They hold no secret of the sponsor's."""
    world, founder = linked
    ctx = world.channel({"v": 1, "op": "context"})
    assert ctx["status"] == "ok"
    sponsor = ctx["sponsor_pub"]
    assert sponsor == founder.public_hex  # the sponsor is an admitted member

    material = world.channel({"v": 1, "op": "bootstrap", "persona_pub": sponsor, "after": 0})
    leaked = isinstance(material, dict) and material.get("status") == "ok"
    assert not leaked, (
        "a join-link holder got the organization by naming the sponsor's key: "
        f"{len(material.get('events', []))} ledger events, binding={material.get('binding') is not None}, "
        f"member_profiles={[p.get('display_name') for p in material.get('member_profiles') or []]}"
    )


def test_a_link_holder_naming_any_member_gets_no_directory_or_addresses(linked):
    """N6: the directory and reachability rows are members' facts; naming a
    member key is not proof of being that member."""
    world, founder = linked
    material = world.channel({"v": 1, "op": "bootstrap",
                              "persona_pub": founder.public_hex, "after": 0})
    body = material if isinstance(material, dict) else {}
    assert not body.get("events") and not body.get("member_profiles") \
        and body.get("reachability_rows") in (None, []), (
            f"served to an unproven key: events={len(body.get('events') or [])}, "
            f"member_profiles={body.get('member_profiles')}"
        )

