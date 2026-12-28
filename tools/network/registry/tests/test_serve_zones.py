"""Organization-owned delegated zones (custom domains, auto-h6hte).

A zone such as ``autonomy.toolroom.example`` is claimed by an org tunnel, verified
against the PARENT zone (delegation to our name servers + a binding record),
served authoritatively by the responder, and hosts services DIRECTLY under
it: ``themes.autonomy.toolroom.example``, one wildcard per zone, challenge at
``_acme-challenge.autonomy.toolroom.example``. No persona label layer.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tools.network.idkit import canonical_json
from tools.network.registry import relay as relay_mod
from tools.network.registry.dns_challenges import ChallengeError, validate_challenge_name
from tools.network.registry.dns_responder import DATA_TTL, NS_TTL, ZoneState, match_zone
from tools.network.registry.relay import DNS01_DOMAIN
from tools.network.registry.store import RegistryStore

from .conftest import ORG, register
from .test_dns01_ops import _ctrl, _dns01_cert, _next_ctrl, _send_ctrl, _tunnel
from .test_dns_responder import RELAY_IP, ask
from tools.network.idkit import KeyPair

BASE = "serve.auto.network"
ORG_ZONE = "autonomy.toolroom.example"
OTHER_ORG = "11111111-2222-3333-4444-555555555555"


# ---------------------------------------------------------------- responder

def _state(zones, challenges=None):
    challenges = challenges or {}
    return ZoneState(relay_ip=RELAY_IP, node_id="n1",
                     txt_lookup=lambda name: challenges.get(name, []),
                     zones=lambda: tuple(zones))


def test_match_zone_prefers_the_longest_suffix():
    zones = (BASE, ORG_ZONE, "toolroom.example")
    assert match_zone("themes.autonomy.toolroom.example", zones) == ORG_ZONE
    assert match_zone("autonomy.toolroom.example", zones) == ORG_ZONE
    assert match_zone("api.toolroom.example", zones) == "toolroom.example"
    assert match_zone("app.worker-aa.serve.auto.network", zones) == BASE
    assert match_zone("evil.example", zones) is None


def test_second_zone_answers_apex_a_ns_soa_and_service_a():
    state = _state([BASE, ORG_ZONE])
    r = ask(state, ORG_ZONE, "A")
    assert r["rcode"] == 0 and r["aa"] == 1 and r["answers"][0][3] == RELAY_IP
    r = ask(state, f"themes.{ORG_ZONE}", "A")
    assert r["answers"][0][3] == RELAY_IP and r["answers"][0][2] == DATA_TTL
    r = ask(state, ORG_ZONE, "NS")
    assert sorted(rd for (_, _, _, rd) in r["answers"]) == ["ns1.auto.network.", "ns2.auto.network."]
    assert all(ttl == NS_TTL for (_, _, ttl, _) in r["answers"])
    r = ask(state, ORG_ZONE, "SOA")
    assert r["answers"][0][3]["mname"] == "ns1.auto.network."
    # A non-apex NS probe inside the org zone is NODATA with the ORG zone's SOA
    r = ask(state, f"themes.{ORG_ZONE}", "NS")
    assert r["rcode"] == 0 and r["answers"] == []
    assert r["authority"][0][0] == ORG_ZONE + "."


def test_zone_direct_challenge_txt_and_base_zone_untouched():
    state = _state([BASE, ORG_ZONE], {f"_acme-challenge.{ORG_ZONE}.": ["zone-tok"],
                                      f"_acme-challenge.worker-aa.{BASE}.": ["persona-tok"]})
    r = ask(state, f"_acme-challenge.{ORG_ZONE}", "TXT")
    assert [v for (_, _, _, txt) in r["answers"] for v in txt] == ["zone-tok"]
    r = ask(state, f"_acme-challenge.worker-aa.{BASE}", "TXT")
    assert [v for (_, _, _, txt) in r["answers"] for v in txt] == ["persona-tok"]


def test_unknown_suffix_is_refused_even_next_to_an_org_zone():
    state = _state([BASE, ORG_ZONE])
    assert ask(state, "api.toolroom.example", "A")["rcode"] == 5  # REFUSED: parent is not ours
    assert ask(state, "evil.example", "A")["rcode"] == 5


# --------------------------------------------------------------- challenges

def test_zone_direct_challenge_name_needs_an_active_org_zone():
    assert validate_challenge_name(f"_acme-challenge.{ORG_ZONE}", org_zones=[ORG_ZONE]) == ""
    with pytest.raises(ChallengeError):
        validate_challenge_name(f"_acme-challenge.{ORG_ZONE}")  # not active: base grammar refuses
    with pytest.raises(ChallengeError):
        validate_challenge_name(f"_acme-challenge.themes.{ORG_ZONE}", org_zones=[ORG_ZONE])  # one wildcard per zone


# ---------------------------------------------------------------- store

def test_store_zone_lifecycle_and_ownership():
    store = RegistryStore(":memory:")
    row = store.upsert_serve_zone(ORG_ZONE, org=ORG, binding_kind="parent-txt",
                                  binding_value=f"autonomy-org={ORG}", state="active", now=100, verified_at=100)
    assert row["state"] == "active" and store.active_serve_zones() == {ORG_ZONE: ORG}
    with pytest.raises(ValueError):
        store.upsert_serve_zone(ORG_ZONE, org=OTHER_ORG, binding_kind="parent-txt",
                                binding_value="x", state="active", now=101)
    store.set_serve_zone_state(ORG_ZONE, "revoked", now=102)
    assert store.active_serve_zones() == {}
    assert store.list_serve_zones(ORG)[0]["state"] == "revoked"


# ---------------------------------------------------------------- zone claim

def _lookup(delegation, txt):
    def lookup(kind, name):
        return delegation if kind == "delegation" else txt
    return lookup


def test_verify_zone_binding_parent_txt_and_ns_token():
    ok = relay_mod.verify_zone_binding(
        ORG_ZONE, ORG, "parent-txt",
        lookup=_lookup(["ns2.auto.network", "ns1.auto.network"], [f"autonomy-org={ORG}"]))
    assert ok == f"autonomy-org={ORG}"
    with pytest.raises(relay_mod.ZoneValidationError, match="does not delegate"):
        relay_mod.verify_zone_binding(ORG_ZONE, ORG, "parent-txt",
                                      lookup=_lookup(["ns1.other.example"], [f"autonomy-org={ORG}"]))
    with pytest.raises(relay_mod.ZoneValidationError, match="no TXT"):
        relay_mod.verify_zone_binding(ORG_ZONE, ORG, "parent-txt",
                                      lookup=_lookup(["ns1.auto.network", "ns2.auto.network"], [f"autonomy-org={OTHER_ORG}"]))
    assert relay_mod.verify_zone_binding(
        ORG_ZONE, ORG, "ns-token", lookup=_lookup([f"{ORG}.ns.auto.network"], [])) == f"{ORG}.ns.auto.network"


def test_token_binding_is_the_delegation_itself():
    """One set of records: the parent's NS names carry the org id under the
    token hosts; no TXT. Every NS must carry THIS org — a foreign server or
    another org's token in the set is not our zone."""
    pair = list(relay_mod.zone_token_names(ORG))
    assert pair == [f"{ORG}.ns1.auto.network", f"{ORG}.ns2.auto.network"]
    assert relay_mod.verify_zone_binding(
        ORG_ZONE, ORG, "ns-token", lookup=_lookup([n.upper() + "." for n in pair], [])
    ) == ",".join(pair)
    for bad in ([pair[0], "ns2.auto.network"], [f"{OTHER_ORG}.ns1.auto.network"], [pair[0], f"{OTHER_ORG}.ns2.auto.network"], []):
        with pytest.raises(relay_mod.ZoneValidationError, match="does not delegate"):
            relay_mod.verify_zone_binding(ORG_ZONE, ORG, "ns-token", lookup=_lookup(bad, []))


def test_token_zone_feed_and_responder_answer_the_token_name_servers(app, client, clock, root, monkeypatch):
    register(client, clock, root, org_uuid=ORG)
    import tools.network.registry.dns_lookup as dl
    from tools.network.registry import dns_responder as r
    from tools.network.registry.dns_lookup import _build_query
    import struct
    monkeypatch.setattr(dl, "look", lambda *_a, **_k: list(relay_mod.zone_token_names(ORG)))
    with _tunnel(client, clock, root) as ws:
        reply = _claim(ws, kind="ns-token")
        assert reply["ok"] is True and reply["state"] == "active", reply
        feed = client.get("/v1/dns/zone-state").json()
        assert feed["zones"] == [ORG_ZONE]
        assert feed["zone_ns"] == {ORG_ZONE: [n + "." for n in relay_mod.zone_token_names(ORG)]}
    # The responder, fed that state, answers the token NS set (and SOA MNAME)
    # for the token zone and the shared ns1/ns2 set for the base zone.
    ns = {z: tuple(v) for z, v in feed["zone_ns"].items()}
    state = r.ZoneState(relay_ip="5.161.17.217", zones=lambda: ["serve.auto.network", *feed["zones"]], zone_ns=ns.get)
    for zone, expect_token in ((ORG_ZONE, True), ("serve.auto.network", False)):
        for qtype in (2, 6):
            out = r.handle_query(_build_query(zone, qtype, recursive=False)[0], state)
            assert out[3] & 0xF == 0 and struct.unpack(">H", out[6:8])[0] >= 1
            assert (ORG.encode() in out) is expect_token


def test_validate_org_zone_bounds():
    assert relay_mod.validate_org_zone("Autonomy.ToolRoom.example.") == ORG_ZONE
    for bad in ("toolroom.example", "serve.auto.network", "x.serve.auto.network", "foo.auto.network", "bad_label.example.com"):
        with pytest.raises(relay_mod.ZoneValidationError):
            relay_mod.validate_org_zone(bad)


def _claim(ws, zone=ORG_ZONE, kind="parent-txt"):
    return _ctrl(ws, "serve.zone.claim", {"zone": zone, "binding_kind": kind})


def test_zone_claim_activates_only_when_the_parent_binds_this_org(app, client, clock, root, monkeypatch):
    register(client, clock, root, org_uuid=ORG)
    import tools.network.registry.dns_lookup as dl
    bound = [f"autonomy-org={OTHER_ORG}"]
    monkeypatch.setattr(dl, "look", lambda kind, _name, **_k: list(bound) if kind == "txt"
                        else ["ns1.auto.network", "ns2.auto.network"])
    with _tunnel(client, clock, root) as ws:
        reply = _claim(ws)
        assert reply["ok"] is False and reply["error"].startswith("zone-unverified")
        assert app.state.store.get_serve_zone(ORG_ZONE) is None
        bound[:] = [f"autonomy-org={ORG}"]
        reply = _claim(ws)
        assert reply["ok"] is True and reply["state"] == "active", reply
        assert app.state.store.active_serve_zones() == {ORG_ZONE: ORG}
        assert client.get("/v1/dns/zone-state").json()["zones"] == [ORG_ZONE]
        reply = _ctrl(ws, "serve.zone.release", {"zone": ORG_ZONE})
        assert reply["ok"] is True and reply["state"] == "revoked"
        assert client.get("/v1/dns/zone-state").json()["zones"] == []


# ------------------------------------------- the proof decides who has a zone

NOW = 1_000
TOKEN = {org: list(relay_mod.zone_token_names(org)) for org in (ORG, OTHER_ORG)}


@pytest.fixture
def zones():
    """Ask as one of two organizations, with the records as they are now."""
    store, ended = RegistryStore(":memory:"), []
    routes = SimpleNamespace(forget=ended.append)

    def ask(org, *, delegation=(), txt=(), kind="ns-token", op="serve.zone.claim", now=NOW,
            who="maya", **more):
        def lookup(what, _name):
            answer = delegation if what == "delegation" else txt
            answer = answer() if callable(answer) else answer
            if isinstance(answer, Exception):
                raise answer
            return answer
        args = {"zone": ORG_ZONE, **({"binding_kind": kind} if op.endswith("claim") else {}), **more}
        try:
            return relay_mod._ctrl_zone_op(
                SimpleNamespace(org=org, caps=("host-lease/1",), persona_pub=who), op, args, store, now,
                lookup=lookup, host_routes=routes)["state"]
        except relay_mod._CtrlError as exc:
            return str(exc).split(":")[0]
    return SimpleNamespace(ask=ask, store=store, ended=ended)


def test_a_claim_without_proof_keeps_nothing_and_the_one_with_proof_has_the_zone(zones):
    assert zones.ask(ORG, delegation=[]) == "zone-unverified"
    assert zones.store.list_serve_zones() == []
    assert zones.ask(OTHER_ORG, delegation=TOKEN[OTHER_ORG]) == "active"
    assert zones.store.active_serve_zones() == {ORG_ZONE: OTHER_ORG}


@pytest.mark.parametrize("state", ["pending", "revoked"])
def test_a_zone_nobody_uses_goes_to_whoever_proves_it(zones, state):
    zones.store.upsert_serve_zone(ORG_ZONE, org=ORG, binding_kind="ns-token",
                                  binding_value="", state=state, now=1)
    assert zones.ask(OTHER_ORG, delegation=[]) == "zone-unverified"
    assert zones.store.get_serve_zone(ORG_ZONE)["org_uuid"] == ORG
    assert zones.ask(OTHER_ORG, delegation=TOKEN[OTHER_ORG]) == "active"
    assert zones.store.active_serve_zones() == {ORG_ZONE: OTHER_ORG}


def test_records_that_changed_hands_take_the_zone_and_end_what_stood_under_it(zones):
    assert zones.ask(ORG, delegation=TOKEN[ORG]) == "active"
    for reservation, host in (("r1", f"a.{ORG_ZONE}"), ("r2", f"b.{ORG_ZONE}"),
                              ("r3", f"a.deeper.{ORG_ZONE}"), ("r4", "a.maya.serve.auto.network")):
        zones.store.upsert_host_ownership(reservation_id=reservation, org=ORG, persona_pub="p",
                                          host=host, now=NOW, machine=None)
    assert zones.ask(OTHER_ORG, delegation=TOKEN[OTHER_ORG]) == "active"
    assert zones.store.active_serve_zones() == {ORG_ZONE: OTHER_ORG}
    assert sorted(zones.ended) == ["r1", "r2"]
    assert [zones.store.get_host_ownership(r) is None for r in ("r1", "r2", "r3", "r4")] \
        == [True, True, False, False]


def test_a_zone_whose_records_still_stand_stays_where_it_is(zones):
    both = [f"autonomy-org={org}" for org in (ORG, OTHER_ORG)]
    ns = sorted(relay_mod.ZONE_NS_NAMES)
    assert zones.ask(ORG, delegation=TOKEN[ORG]) == "active"
    assert zones.ask(OTHER_ORG, delegation=TOKEN[ORG]) == "zone-unverified"
    assert zones.ask(ORG, delegation=ns, txt=both, kind="parent-txt") == "active"
    assert zones.ask(OTHER_ORG, delegation=ns, txt=both, kind="parent-txt") == "zone-owned-elsewhere"
    assert zones.store.active_serve_zones() == {ORG_ZONE: ORG} and zones.ended == []


def test_a_zone_stays_where_it_is_while_nobody_can_tell(zones):
    assert zones.ask(ORG, delegation=TOKEN[ORG]) == "active"
    answers = iter([TOKEN[OTHER_ORG], OSError("no answer")])
    assert zones.ask(OTHER_ORG, delegation=lambda: next(answers)) == "zone-owned-elsewhere"
    assert zones.store.active_serve_zones() == {ORG_ZONE: ORG} and zones.ended == []


def test_an_active_zone_outlives_a_question_nobody_answered(zones):
    assert zones.ask(ORG, delegation=TOKEN[ORG]) == "active"
    assert zones.ask(ORG, delegation=OSError("no answer")) == "zone-unknown"
    assert zones.store.active_serve_zones() == {ORG_ZONE: ORG}
    assert zones.ask(ORG, delegation=[]) == "zone-unverified"
    assert zones.store.get_serve_zone(ORG_ZONE)["state"] == "pending"


def test_a_zone_given_out_here_never_moves(zones):
    zones.store.upsert_serve_zone(ORG_ZONE, org=ORG, binding_kind="registry",
                                  binding_value=ORG, state="revoked", now=1)
    assert zones.ask(OTHER_ORG, delegation=TOKEN[OTHER_ORG]) == "zone-owned-elsewhere"
    assert zones.store.get_serve_zone(ORG_ZONE)["org_uuid"] == ORG


def _page(store, name="menu", who="maya", now=NOW):
    store.upsert_host_ownership(reservation_id=name, org=ORG, persona_pub=who,
                                host=f"{name}.{ORG_ZONE}", now=now, machine=None)


def test_who_added_a_domain_removes_it_and_no_other_member(zones):
    remove = {"op": "serve.zone.release"}
    assert zones.ask(ORG, delegation=TOKEN[ORG], who="maya") == "active"
    # Proven again by somebody else: it stays Maya's.
    assert zones.ask(ORG, delegation=TOKEN[ORG], who="ben") == "active"
    assert zones.ask(ORG, who="ben", **remove) == "not-authorized"
    assert zones.store.active_serve_zones() == {ORG_ZONE: ORG}
    assert zones.ask(ORG, who="maya", **remove) == "revoked"
    # Removed, and added anew by Ben: now it's his.
    assert zones.ask(ORG, delegation=TOKEN[ORG], who="ben") == "active"
    assert zones.ask(ORG, who="maya", **remove) == "not-authorized"
    assert zones.ask(ORG, who="ben", **remove) == "revoked"


def test_the_organizations_own_key_removes_it_through_any_member(zones):
    root, other = KeyPair.generate(), KeyPair.generate()
    zones.store.create_org(ORG, root.public_hex, "none", None, now=1, expires_at=NOW * 2)
    assert zones.ask(ORG, delegation=TOKEN[ORG], who="maya") == "active"

    def signed(key, zone=ORG_ZONE, ts=NOW):
        core = canonical_json({"org": ORG, "zone": zone, "ts": ts})
        return {"ts": ts, "root_sig": key.sign_hex(relay_mod.ZONE_RELEASE_DOMAIN + core)}

    def remove(**more):
        return zones.ask(ORG, who="ben", op="serve.zone.release", **more)
    for wrong in (signed(other), signed(root, zone="other.example.com"), signed(root, ts=NOW - 100_000),
                  {"ts": NOW, "root_sig": 7}, {"ts": NOW, "root_sig": "zz"}):
        assert remove(**wrong) == "not-authorized"
    assert remove(ts=NOW) == remove(root_sig="x") == "bad-request"
    assert remove(**signed(root)) == "revoked"


def test_a_domain_from_before_this_was_written_down(tmp_path):
    path = str(tmp_path / "registry.db")
    store = RegistryStore(path)
    for zone in (ORG_ZONE, "bare.toolroom.example"):
        store.upsert_serve_zone(zone, org=ORG, binding_kind="ns-token", binding_value="",
                                state="active", now=1)
    _page(store, "later", who="ben", now=20)
    _page(store, "first", who="maya", now=10)
    store._conn.execute("ALTER TABLE serve_zones DROP COLUMN added_by")
    store.close()
    store = RegistryStore(path)
    assert store.get_serve_zone(ORG_ZONE)["added_by"] == "maya"
    bare = store.get_serve_zone("bare.toolroom.example")
    ben = SimpleNamespace(org=ORG, persona_pub="ben")
    assert bare["added_by"] is None and relay_mod._may_remove(ben, bare, store)
    assert not relay_mod._may_remove(ben, store.get_serve_zone(ORG_ZONE), store)
    store.close()


def test_a_slow_answer_holds_up_nobody(app, client, clock, root, monkeypatch):
    import threading
    import tools.network.registry.dns_lookup as dl
    register(client, clock, root, org_uuid=ORG)
    go = threading.Event()

    def slow(*_a, **_k):
        assert go.wait(20)
        return TOKEN[ORG]
    monkeypatch.setattr(dl, "look", slow)
    with _tunnel(client, clock, root) as ws:
        ids = [_send_ctrl(ws, "serve.zone.claim", {"zone": z, "binding_kind": "ns-token"})
               for z in (ORG_ZONE, "a.b.example", "c.d.example")]
        # Two are being looked up; the third is told, and all else goes on.
        reply = _next_ctrl(ws)
        assert (reply["id"], reply["error"]) == (ids[2], "too-fast")
        assert _ctrl(ws, "serve.zone.release", {"zone": ORG_ZONE})["error"] == "zone-not-owned"
        go.set()
        assert {_next_ctrl(ws)["id"] for _ in range(2)} == set(ids[:2])
    assert set(app.state.store.active_serve_zones()) == {ORG_ZONE, "a.b.example"}


@pytest.mark.parametrize("certainly, answer, holder", [
    (TOKEN[ORG], "active", ORG),
    (TOKEN[OTHER_ORG], "zone-unverified", OTHER_ORG),
    (OSError("no two agree"), "zone-unknown", OTHER_ORG)])
def test_an_active_zone_moves_on_certain_answers_only(
        app, client, clock, root, monkeypatch, certainly, answer, holder):
    import tools.network.registry.dns_lookup as dl
    register(client, clock, root, org_uuid=ORG)
    app.state.store.upsert_serve_zone(ORG_ZONE, org=OTHER_ORG, binding_kind="ns-token",
                                      binding_value="", state="active", now=1, verified_at=1)

    def look(_kind, _name, *, certain, until):
        if certain and isinstance(certainly, Exception):
            raise certainly
        return certainly if certain else TOKEN[ORG]
    monkeypatch.setattr(dl, "look", look)
    with _tunnel(client, clock, root) as ws:
        reply = _claim(ws, kind="ns-token")
    assert (reply.get("state") or reply["error"].split(":")[0]) == answer
    assert app.state.store.active_serve_zones() == {ORG_ZONE: holder}


def test_a_proven_claim_of_a_free_zone_is_looked_up_once(app, client, clock, root, monkeypatch):
    import tools.network.registry.dns_lookup as dl
    register(client, clock, root, org_uuid=ORG)
    looked = []
    monkeypatch.setattr(dl, "look", lambda *_a, certain, **_k: looked.append(certain) or TOKEN[ORG])
    with _tunnel(client, clock, root) as ws:
        assert _claim(ws, kind="ns-token")["state"] == "active"
        assert _claim(ws, kind="ns-token")["state"] == "active"
    assert looked == [False, False]


# ------------------------------------------------------- hosts under a zone

def _activate(app, org=ORG):
    app.state.store.upsert_serve_zone(ORG_ZONE, org=org, binding_kind="parent-txt",
                                      binding_value=f"autonomy-org={org}", state="active",
                                      now=int(app.state.now_fn()), verified_at=int(app.state.now_fn()))


def test_host_register_directly_under_an_active_org_zone(app, client, clock, root):
    register(client, clock, root, org_uuid=ORG)
    _activate(app)
    host = f"themes.{ORG_ZONE}"
    reservation = relay_mod.zone_reservation_id(ORG_ZONE, "themes")
    with _tunnel(client, clock, root) as ws:
        reply = _ctrl(ws, "host-register", {"reservation": reservation, "host": host})
        assert reply["ok"] is True, reply
        # a persona-derived reservation id for the same host is refused
        bad = _ctrl(ws, "host-register", {"reservation": "00000000-0000-5000-8000-000000000000", "host": host})
        assert bad["ok"] is False and bad["error"] == "label-invalid"
        # a reserved app label is refused
        bad = _ctrl(ws, "host-register", {"reservation": relay_mod.zone_reservation_id(ORG_ZONE, "www"), "host": f"www.{ORG_ZONE}"})
        assert bad["ok"] is False and bad["error"] == "label-invalid"


def test_host_register_under_a_zone_owned_by_another_org_is_refused(app, client, clock, root):
    register(client, clock, root, org_uuid=ORG)
    _activate(app, org=OTHER_ORG)
    with _tunnel(client, clock, root) as ws:
        reply = _ctrl(ws, "host-register", {"reservation": relay_mod.zone_reservation_id(ORG_ZONE, "themes"),
                                            "host": f"themes.{ORG_ZONE}"})
        assert reply["ok"] is False and reply["error"] == "label-invalid"


# --------------------------------------------------------------- dns01 zone

def _present_zone_args(root, clock, zone, *, order="order-z", value="tok-z", ttl=120, expiry_in=600):
    key = KeyPair.generate()
    cert = _dns01_cert(root, key)
    ts = clock.now
    core = {"op": "serve.dns01.present", "order": order, "value": value,
            "ttl": ttl, "expiry": ts + expiry_in, "ts": ts, "zone": zone}
    return {"order": order, "value": value, "ttl": ttl, "expiry": ts + expiry_in, "ts": ts,
            "zone": zone, "cert": cert.to_json().decode("ascii"),
            "sig": key.sign_hex(DNS01_DOMAIN + canonical_json(core))}


def test_dns01_present_with_zone_publishes_at_the_zone_apex(app, client, clock, root):
    register(client, clock, root, org_uuid=ORG)
    _activate(app)
    with _tunnel(client, clock, root) as ws:
        reply = _ctrl(ws, "serve.dns01.present", _present_zone_args(root, clock, ORG_ZONE))
        assert reply["ok"] is True, reply
        assert reply["name"] == f"_acme-challenge.{ORG_ZONE}"
        live = app.state.store.live_serve_challenges(now=int(app.state.now_fn()))
        assert live[f"_acme-challenge.{ORG_ZONE}."]["values"] == ["tok-z"]
        # an unowned zone is refused uniformly, and the signature covers the zone
        assert _ctrl(ws, "serve.dns01.present", _present_zone_args(root, clock, "other.example.com"))["ok"] is False
        forged = _present_zone_args(root, clock, ORG_ZONE)
        forged["zone"] = ORG_ZONE.upper()
        assert _ctrl(ws, "serve.dns01.present", forged)["ok"] is False
