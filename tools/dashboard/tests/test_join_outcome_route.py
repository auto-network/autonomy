"""POST /api/network/join/outcome at route level (auto-qrmlg.3).

The joiner's install: re-fold the bundled events, create the org, store the
binding and persona, seed the sponsor's addresses (install seed, never the
org sets), and adopt the bundled checkpoint by folding the installed ledger
at its head (OrgAdmission.tla rule bundle_adopt; lemma AdoptedIsAuthentic:
the roster is recomputed, never trusted).
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.ledger import membership_commitment as mc
from tools.network.ledger.tests.conftest import Sim
from tools.network.ledger.tests.test_membership_commitment import add_member, org_with_owner

REGISTRY = "https://registry.test"


@pytest.fixture(autouse=True)
def _stores(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    from tools.graph.db import GraphDB
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)
    GraphDB.close_all_pooled()
    try:
        yield
    finally:
        GraphDB.close_all_pooled()


def _client() -> TestClient:
    from tools.dashboard import network_routes
    return TestClient(Starlette(routes=network_routes.ROUTES))


def _joined_org():
    """A founded org with one admitted member; returns (sim, founder persona,
    member persona, the member's claim invite ref)."""
    sim, founder = org_with_owner()
    persona = KeyPair.generate()
    if "member" not in sim.fold().role_defs:
        sim.role_define(sim.root, "member", ["link:publish"], requires="self")
    invite_id = sim.invite(sim.root, "member", invite_key=persona)
    sim.claim(invite_id, persona, persona)
    return sim, founder, persona, invite_id


def _genesis_org(sim) -> str:
    return sim.ledger.get(sim.genesis_id).payload["org"]


def _state_of(sim, seq: int) -> dict:
    state = sim.fold()
    head = sorted(state.heads)[0] if state.heads else sim.genesis_id
    return {"seq": seq, "members_root": mc.members_root(state),
            "checkpointers_root": mc.checkpointers_root(state), "ledger_head": head}


def _body(sim, persona, invite_id, **extra) -> dict:
    org_uuid = _genesis_org(sim)
    events = sorted(sim.ledger.events(), key=lambda e: (e.type != "genesis", e.hlc.ts, e.hlc.count))
    body = {
        "org_uuid": org_uuid, "genesis_id": sim.genesis_id, "invite_ref": invite_id,
        "persona_pub": persona.public_hex, "org_name": "Boatlore",
        "events": [e.to_json().decode("utf-8") for e in events],
        "binding": {"org_uuid": org_uuid, "root_pub": sim.root.public_hex,
                    "registry_url": REGISTRY, "recovery_policy": {"mode": "none"},
                    "binding_generation": "ab" * 32,
                    "binding_expires_at": "2030-01-01T00:00:00Z"},
        "member_profiles": [],
    }
    body.update(extra)
    return body


def _sponsor_reachability_row(sim, sponsor_persona: KeyPair) -> dict:
    """A verifiable reachability row for one of the sponsor's machines: its
    machine key certified by the sponsor persona for fleet:sync in this org."""
    from tools.network.fleet_org_reachability import build_row
    machine = KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        sponsor_persona, machine.public_hex, scope=("fleet:sync",), org=sim.genesis_id,
        subject=Subject("persona", sponsor_persona.public_hex),
        not_before=now - 300, not_after=now + 86_400,
    )
    # Served entries are {"key": machine_pub, **row}: the stored row does not
    # repeat the machine key (claim_service._reachability_rows).
    return {"key": machine.public_hex, **build_row(machine, cert, ["ws://10.0.0.7:8477"], now=now)}


def _registry_says(monkeypatch, state, error=None):
    """The one registry read the install makes, to bound the bundle's seq."""
    from tools.dashboard import network_routes
    monkeypatch.setattr(network_routes, "_registry_membership_state",
                        lambda binding, **_: (state, error))


def test_install_adopts_the_bundled_checkpoint_by_fold(monkeypatch):
    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    r = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id, checkpoint=_state_of(sim, 1)))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["checkpoint"]["action"] == "adopted" and out["checkpoint"]["seq"] == 1
    assert out["checkpoint"]["registry"]["action"] == "up-to-date"
    from tools.dashboard import membership_checkpoint as cp
    adopted = cp._cached_adopted(out["org"])
    assert adopted["seq"] == 1 and adopted["members_root"] == mc.members_root(sim.fold())
    # The adopted set includes the joiner: it can prove membership under it.
    members = mc.member_pubs(sim.fold())
    assert persona.public_hex in members


def test_a_joined_organization_shows_its_name_at_once(monkeypatch):
    """Pages opened before the join have already read every organization's
    name; the new one must not show its slug until the next restart."""
    from tools.dashboard.org_identity import resolve_org_identity

    assert resolve_org_identity("boatlore-club")["name"] == "boatlore-club"
    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    out = _client().post("/api/network/join/outcome", json=_body(
        sim, persona, invite_id, org_name="Boatlore Club", org_color="#118AB2",
        checkpoint=_state_of(sim, 1))).json()
    assert out["org"] == "boatlore-club"
    seen = resolve_org_identity(out["org"])
    assert (seen["name"], seen["color"]) == ("Boatlore Club", "#118AB2")


def test_install_refuses_a_bundled_root_the_ledger_does_not_produce(monkeypatch):
    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 2))  # below the bound: the fold decides
    forged = dict(_state_of(sim, 1), members_root="f" * 64)
    r = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id, checkpoint=forged))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True  # the organization IS installed
    assert out["checkpoint"]["ok"] is False and "does not match" in out["checkpoint"]["error"]
    from tools.dashboard import membership_checkpoint as cp
    assert cp._cached_adopted(out["org"]) is None


def test_install_without_a_bundled_checkpoint_reports_it(monkeypatch):
    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    r = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id, checkpoint=None))
    out = r.json()
    assert out["ok"] is True
    assert out["checkpoint"] == {"ok": False, "error": "join bundle's carried no membership checkpoint"}


def test_install_seeds_the_sponsor_addresses_it_was_sent():
    sim, founder, persona, invite_id = _joined_org()
    row = _sponsor_reachability_row(sim, founder)
    r = _client().post("/api/network/join/outcome", json=_body(
        sim, persona, invite_id, checkpoint=_state_of(sim, 1), reachability_rows=[row]))
    assert r.status_code == 200, r.text
    slug = r.json()["org"]
    from tools.dashboard.org_install_seed import seed_reachability
    seeded = seed_reachability(slug, org=sim.genesis_id)
    assert seeded == {row["key"]: ["ws://10.0.0.7:8477"]}


def test_install_bounds_the_bundled_seq_by_the_registry(monkeypatch):
    """A sponsor cannot plant a seq above the registry's (which later genuine
    records could never exceed) nor a different record at the registry's seq."""
    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    r = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id, checkpoint=_state_of(sim, 9)))
    out = r.json()
    assert out["ok"] is True
    assert out["checkpoint"]["ok"] is False and "the registry is at 1" in out["checkpoint"]["error"]
    from tools.dashboard import membership_checkpoint as cp
    assert cp._cached_adopted(out["org"]) is None


def test_install_retains_the_registry_record_beside_an_older_bundle(monkeypatch):
    """The registry has advanced past the sponsor's adopted record and this
    ledger holds its head: both are retained; the newest is the registry's."""
    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 2))
    r = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id, checkpoint=_state_of(sim, 1)))
    out = r.json()
    assert out["checkpoint"]["action"] == "adopted" and out["checkpoint"]["registry"]["action"] == "adopted"
    from tools.dashboard import membership_checkpoint as cp
    assert sorted(cp.adopted_history(out["org"])) == [1, 2]
    assert cp._cached_adopted(out["org"])["seq"] == 2


def test_install_without_the_registry_adopts_nothing_and_says_why(monkeypatch):
    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, None, "registry unreachable: refused")
    r = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id, checkpoint=_state_of(sim, 1)))
    out = r.json()
    assert out["ok"] is True
    assert out["checkpoint"]["ok"] is False and "cannot bound" in out["checkpoint"]["error"]


def test_an_unusable_bundle_record_and_an_advanced_registry_still_leave_an_admissible_joiner(monkeypatch):
    """The sponsor's record is refused by the bound and the registry's head
    is not held, so nothing is adopted; the joiner's org hello still decides
    membership from the ledger it installed, which lists the joiner and its
    sponsor: no checkpoint is needed to sync."""
    sim, founder, persona, invite_id = _joined_org()
    registry = dict(_state_of(sim, 3), ledger_head="e" * 64)  # advanced past this snapshot
    _registry_says(monkeypatch, registry)
    r = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id, checkpoint=_state_of(sim, 3)))
    out = r.json()
    assert out["checkpoint"]["ok"] is False and "not the registry's record" in out["checkpoint"]["error"]
    from tools.dashboard import membership_checkpoint as cp
    from tools.dashboard import org_sync_channels as osc
    assert cp._cached_adopted(out["org"]) is None
    members = set(osc._callables(out["org"])["ledger_members"]())
    assert {persona.public_hex, founder.public_hex} <= members
    assert members == set(mc.member_pubs(sim.fold()))


def test_the_installed_org_is_planned_by_the_sign_on_phases_at_once(monkeypatch):
    """C6: right after install, the sign-in's preparation plans the new org
    (its storage delegate context, serve-certificate requirement and
    persona), so the join page can run the sign-in's own three phases in the
    same opening and mint what this machine lacks for the organization."""
    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    r = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id, checkpoint=_state_of(sim, 1)))
    out = r.json()
    assert out["ok"] is True
    from tools.dashboard import signon_preparation
    planned = {entry["slug"]: (entry, pub) for entry, pub in signon_preparation.organization_plans()}
    assert out["org"] in planned, planned.keys()
    entry, pub = planned[out["org"]]
    assert pub == persona.public_hex
    assert entry["committed_membership_org"] and entry["genesis_id"] == sim.genesis_id
    from tools.dashboard import org_storage_delegate
    context = org_storage_delegate.prepare(out["org"])
    assert context["genesis_id"] == sim.genesis_id and len(context["scope"]) == 2  # not a checkpointer
    assert context["delegate_metadata"] == {} or not context["delegate_metadata"].get("key_exists")


def test_a_joined_org_is_on_the_fleet_roster_and_a_rejoin_escapes_its_kick():
    """auto-5pafd: only founding added an org to the fleet org roster, so the
    operator's other machines never materialized an org they joined by
    invitation. And after a Forget's kick, a plain enrol was silently ignored
    (the kick is absorbing). Joining adds the org to the roster, and a rejoin
    after a kick re-enrols it citing the kick."""
    from tools.network import fleet_org_roster

    sim, founder, persona, invite_id = _joined_org()
    r = _client().post("/api/network/join/outcome", json=_body(
        sim, persona, invite_id, checkpoint=_state_of(sim, 1)))
    assert r.status_code == 200, r.text
    slug, org_id = r.json()["org"], r.json()["org_id"]
    assert fleet_org_roster.current_orgs()[slug].org_id == org_id

    fleet_org_roster.kick_org(slug, org_id)
    assert slug not in fleet_org_roster.current_orgs()
    again = _client().post("/api/network/join/outcome", json=_body(
        sim, persona, invite_id, checkpoint=_state_of(sim, 1)))
    assert again.status_code == 200, again.text
    assert fleet_org_roster.current_orgs()[slug].org_id == org_id
    assert fleet_org_roster.kicked_orgs() == set()


def test_somebody_who_only_asked_has_nothing_of_the_organization_here(monkeypatch):
    """Synchronization says "You're in …" of an organization that is on this
    computer: it may not be before the yes, whatever is sent."""
    from tools.dashboard import org_first_copy, org_sync_channels
    from tools.graph import org_ops

    _registry_says(monkeypatch, None, "offline")
    sim, _ = org_with_owner()
    sim.role_define(sim.root, "member", ["link:publish"], requires="self")
    asking = KeyPair.generate()
    invite_id = sim.invite(sim.root, "member", invite_key=asking)
    monkeypatch.setattr(org_sync_channels, "without_certificate", lambda: [ref.slug for ref in org_ops.list_orgs()])
    before = {ref.slug for ref in org_ops.list_orgs()}

    refused = _client().post("/api/network/join/outcome", json=_body(sim, asking, invite_id))
    assert refused.status_code == 400 and "does not admit" in refused.json()["error"]
    assert {ref.slug for ref in org_ops.list_orgs()} == before
    assert not any(row["one_step"] for row in org_first_copy.progress())

    sim.claim(invite_id, asking, asking)                                # let in
    assert _client().post("/api/network/join/outcome", json=_body(sim, asking, invite_id)).status_code == 200
    assert [row["one_step"] for row in org_first_copy.progress()] == [True]


# ── one organization, one short name ─────────────────────────────────────


def _short_name_here(**sent):
    """The short name that an organization called "Boatlore Club" gets here,
    as its store has it."""
    from tools.graph import org_ops

    sim, _founder, persona, invite_id = _joined_org()
    answer = _client().post("/api/network/join/outcome",
                            json=_body(sim, persona, invite_id, org_name="Boatlore Club", **sent))
    assert answer.status_code == 200, answer.text
    [here] = [ref for ref in org_ops.list_orgs() if ref.id == _genesis_org(sim)]
    assert here.slug == answer.json()["org"] and here.db_path.endswith(f"/{here.slug}.db")
    return here


def test_a_joining_computer_takes_the_organizations_own_short_name():
    assert _short_name_here(org_slug="boatlore").slug == "boatlore"


@pytest.mark.parametrize("sent", [
    {}, {"org_slug": ""}, {"org_slug": None}, {"org_slug": 7}, {"org_slug": ["boatlore"]},
    *({"org_slug": s} for s in (
        "personal", "machine", "none", "../boatlore", "/etc/x", "boat.db", "Boatlore", "boat lore", "-boatlore",
        "boatlore-", "boat--lore", "boat_lore", "b\u00f6at", "boatlore\n", "b" * 49)),
])
def test_without_a_usable_one_it_is_made_from_the_name_as_before(sent):
    """An older inviter sends none; and it is somebody else's word."""
    assert _short_name_here(**sent).slug == "boatlore-club"


def test_another_organization_of_that_short_name_is_left_alone():
    from pathlib import Path

    from tools.graph import org_ops

    mine = org_ops.create_org("boatlore", type_="shared", identity_payload={"name": "Mine", "color": "#112233"})
    here = _short_name_here(org_slug="boatlore")
    assert here.slug == f"boatlore-{here.id[:8]}" and Path(mine.db_path).exists()
    assert org_ops.get_org("boatlore").id == mine.id != here.id


def test_an_organization_that_is_here_already_keeps_its_name():
    from tools.graph import org_ops

    sim, _founder, persona, invite_id = _joined_org()
    first = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id, org_name="Boatlore Club"))
    again = _client().post("/api/network/join/outcome", json=_body(
        sim, persona, invite_id, org_name="Boatlore Club", org_slug="boatlore"))
    assert (first.json()["org"], again.json()["org"]) == ("boatlore-club", "boatlore-club")
    assert org_ops.get_org("boatlore") is None


# ── how far a joined organization is trusted ─────────────────────────────


@pytest.fixture
def trust(monkeypatch):
    from agents import organization_trust
    monkeypatch.setattr(organization_trust, "_looked", None)
    organization_trust.look_once()                       # this computer has started before
    return organization_trust


@pytest.mark.real_organization_trust
@pytest.mark.parametrize("own", [False, True])
def test_a_joined_organization_is_trusted_only_when_it_is_their_own(monkeypatch, trust, own):
    from tools.dashboard import org_storage_delegate

    sim, founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    monkeypatch.setattr(org_storage_delegate, "_is_founder", lambda _org, pub: own and pub == persona.public_hex)
    out = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id)).json()
    assert out["ok"] is True and trust.is_full(out["org"]) is own


@pytest.mark.real_organization_trust
def test_the_word_is_there_before_anything_of_the_organization(monkeypatch, trust):
    from tools.graph import org_ops

    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    whole = org_ops.create_org

    def breaks_off(*args, **kwargs):
        whole(*args, **kwargs)
        raise RuntimeError("the computer went away")
    monkeypatch.setattr(org_ops, "create_org", breaks_off)
    client = TestClient(_client().app, raise_server_exceptions=False)
    assert client.post("/api/network/join/outcome", json=_body(sim, persona, invite_id)).status_code >= 500
    assert org_ops.get_org("boatlore") is not None and not trust.is_full("boatlore")
    from tools.graph.schemas.organization_trust import SET_ID
    assert trust._row(SET_ID, sim.genesis_id)["by"] == "join"


@pytest.mark.real_organization_trust
def test_without_the_word_nothing_is_joined(monkeypatch, trust):
    from tools.graph import org_ops

    sim, _founder, persona, invite_id = _joined_org()

    def full(*_a):
        raise OSError("the disk is full")
    monkeypatch.setattr(trust, "_say", full)
    client = TestClient(_client().app, raise_server_exceptions=False)
    assert client.post("/api/network/join/outcome", json=_body(sim, persona, invite_id)).status_code >= 500
    assert org_ops.get_org("boatlore") is None


@pytest.mark.real_organization_trust
@pytest.mark.parametrize("own", [False, True])
def test_they_leave_it_and_join_it_again(monkeypatch, trust, own):
    """Its name here stays. What they said of it ends with leaving: it is
    trusted as in a first joining, so fully only when it is their own."""
    from tools.dashboard import org_storage_delegate
    from tools.graph import org_ops
    from tools.graph.db import GraphDB
    from tools.graph.schemas.organization_trust import SET_ID

    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    monkeypatch.setattr(org_storage_delegate, "_is_founder", lambda _org, pub: own and pub == persona.public_hex)
    client = _client()
    first = client.post("/api/network/join/outcome", json=_body(sim, persona, invite_id)).json()["org"]
    trust.say(first, not own)
    report = org_ops.remove_org(first, everywhere=True)
    assert report.removed and org_ops.get_org(first) is None
    assert trust._row(SET_ID, sim.genesis_id)["full"] is False

    GraphDB.close_all_pooled()
    again = client.post("/api/network/join/outcome", json=_body(sim, persona, invite_id)).json()
    assert again["ok"] is True and again["org"] == first and trust.is_full(first) is own


@pytest.mark.real_organization_trust
def test_another_computer_that_follows_says_nothing_of_its_own(monkeypatch, trust):
    """It may follow late, when they have joined again and said something new."""
    from tools.graph import org_ops

    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    slug = _client().post("/api/network/join/outcome", json=_body(sim, persona, invite_id)).json()["org"]
    trust.say(slug, True)
    assert org_ops.remove_org(slug, kick=False).removed
    assert trust._is_full(sim.genesis_id, None) is True


@pytest.mark.real_organization_trust
def test_the_choice_made_while_asking_is_used_when_the_joining_ends(monkeypatch, trust):
    from tools.dashboard import attention_routes

    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    client, where = _client(), f"/api/network/join/workspace-access?invite_ref={invite_id}"
    monkeypatch.setattr(attention_routes, "operator_mutation_guard", lambda _request: None)
    assert client.get(where).json() == {"full": None}
    assert client.put(where, json={"full": "yes"}).status_code == 400
    assert client.put("/api/network/join/workspace-access?invite_ref=x", json={"full": True}).status_code == 400
    assert client.put(where, json={"full": True}).json() == client.get(where).json() == {"full": True}
    out = client.post("/api/network/join/outcome", json=_body(sim, persona, invite_id)).json()
    assert out["ok"] is True and trust.is_full(out["org"])


@pytest.mark.real_organization_trust
def test_a_choice_from_before_they_left_does_not_come_back_with_its_invitation(monkeypatch, trust):
    from tools.graph import org_ops
    from tools.graph.db import GraphDB

    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    client, body = _client(), _body(sim, persona, invite_id)
    trust.choose(invite_id, True)
    monkeypatch.setattr("tools.dashboard.api_auth.require_global_api_authority", lambda _request: None)
    shown = lambda: client.get(f"/api/network/join/workspace-access?invite_ref={invite_id}").json()["full"]
    slug = client.post("/api/network/join/outcome", json=body).json()["org"]
    assert trust.is_full(slug) is True and shown() is True
    org_ops.remove_org(slug, everywhere=True)
    GraphDB.close_all_pooled()
    assert shown() is None                               # the page shows what they'd get
    assert client.post("/api/network/join/outcome", json=body).json()["org"] == slug
    assert trust.is_full(slug) is False

    org_ops.remove_org(slug, everywhere=True)
    GraphDB.close_all_pooled()
    trust.choose(invite_id, True)                        # asked anew, and chosen anew
    assert shown() is True
    assert client.post("/api/network/join/outcome", json=body).json()["org"] == slug
    assert trust.is_full(slug) is True


@pytest.mark.real_organization_trust
def test_a_joining_that_broke_off_still_shows_the_choice_it_ends_with(monkeypatch, trust):
    from tools.graph import org_ops

    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    monkeypatch.setattr("tools.dashboard.api_auth.require_global_api_authority", lambda _request: None)
    client, body = TestClient(_client().app, raise_server_exceptions=False), _body(sim, persona, invite_id)
    trust.choose(invite_id, True)

    def breaks_off(*_args, **_kwargs):
        raise RuntimeError("the computer went away")
    with monkeypatch.context() as broken:
        broken.setattr(org_ops, "create_org", breaks_off)
        assert client.post("/api/network/join/outcome", json=body).status_code >= 500
    assert client.get(f"/api/network/join/workspace-access?invite_ref={invite_id}").json() == {"full": True}
    assert trust.is_full(client.post("/api/network/join/outcome", json=body).json()["org"]) is True


@pytest.mark.real_organization_trust
def test_what_was_left_is_not_cleared_away_while_it_comes_in_again(monkeypatch, trust):
    """Another round of the sync runs at every step of the joining."""
    import threading

    from tools.graph import org_ops
    from tools.graph.db import GraphDB
    from tools.network import fleet_org_roster
    from tools.network.fleet_sync_scheduler import forget_kicked_org_scopes

    sim, _founder, persona, invite_id = _joined_org()
    _registry_says(monkeypatch, _state_of(sim, 1))
    client, body = _client(), _body(sim, persona, invite_id)
    first = client.post("/api/network/join/outcome", json=body).json()["org"]
    org_ops.remove_org(first, everywhere=True)
    GraphDB.close_all_pooled()
    rounds = []

    def a_round():
        thread = threading.Thread(target=lambda: rounds.append(forget_kicked_org_scopes()))
        thread.start(), thread.join(20)

    def with_a_round(module, name):
        whole = getattr(module, name)

        def run(*args, **kwargs):
            a_round()
            found = whole(*args, **kwargs)
            a_round()
            return found
        monkeypatch.setattr(module, name, run)
    with_a_round(GraphDB, "_seed_org_row")               # the file is there, its orgs row not yet
    with_a_round(org_ops, "create_org")
    with_a_round(org_ops, "_record_persona_setting")
    with_a_round(fleet_org_roster, "publish_org")
    again = client.post("/api/network/join/outcome", json=body).json()
    a_round()
    assert again["ok"] is True and again["org"] == first and "warnings" not in again
    assert rounds == [[]] * 9
    assert org_ops.get_org(first).id == _genesis_org(sim) and not fleet_org_roster.kicked_orgs()
