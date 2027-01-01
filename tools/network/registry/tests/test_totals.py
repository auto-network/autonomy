"""The hourly totals: what happened is in the row, nobody is, and only the
network's operator reads it. Old links are deleted only once switched on."""

from __future__ import annotations

import json
import uuid

import pytest

from tools.network.fleet_runtime import personal_org_uuid

from tools.network.idkit import KeyPair
from tools.network.registry import admin, retention
from tools.network.registry.metrics import RegistryMetrics
from tools.network.registry.store import RegistryStore
from tools.network.registry.tests.conftest import (
    NOW, ORG, ORG_NONE, mint_link, open_tunnel, register, revoke_link, signed,
)
from tools.network.registry.totals import (
    HOUR_S, OPERATOR_ORG, NetworkTotals, is_person, joined,
)
from tools.network.relaykit.frames import FRAME_DATA, FRAME_OPEN, decode_frame, encode_frame

DAY = 86_400


def _rows(app, since=0, until=2 * NOW):
    return app.state.store.network_totals(since=since, until=until)


def test_a_link_opened_and_a_known_size_carried_are_in_the_row(client, app, clock, root):
    register(client, clock, root)
    token = mint_link(client, clock, root)["token"]
    with open_tunnel(client, clock, root) as tunnel:
        with client.websocket_connect(f"/v1/links/{token}/channel") as viewer:
            opened = decode_frame(tunnel.receive_bytes())
            assert opened.type == FRAME_OPEN
            viewer.send_bytes(b"q" * 100)
            assert decode_frame(tunnel.receive_bytes()).payload == b"q" * 100
            tunnel.send_bytes(encode_frame(FRAME_DATA, opened.channel_id, b"x" * 5000))
            assert viewer.receive_bytes() == b"x" * 5000
            app.state.totals.sample()
    (row,) = _rows(app)
    assert row["hour"] == NOW // HOUR_S * HOUR_S and row["relay"] == "relay"
    assert (row["links_opened"], row["bytes_link"]) == (1, 5100)
    assert (row["orgs_registered"], row["orgs_today"], row["machines_today"]) == (1, 1, 1)
    assert (row["orgs_peak"], row["machines_peak"], row["minutes_up"]) == (1, 1, 1)
    for secret in (ORG, token, root.public_hex):
        assert secret not in json.dumps(row)
    # Nothing happened since: nothing is added twice, and what was, stays.
    app.state.totals.sample()
    (row,) = _rows(app)
    assert (row["links_opened"], row["bytes_link"], row["orgs_peak"]) == (1, 5100, 1)


class _Tunnel:
    def __init__(self, machine):
        self.machine = machine


class _Hub:
    def __init__(self):
        self._tunnels = {}


def test_a_day_counts_each_one_once_and_a_restart_never_lowers_it(tmp_path):
    path, now = str(tmp_path / "registry.db"), [NOW // DAY * DAY]
    hub, metrics = _Hub(), RegistryMetrics()
    totals = NetworkTotals(hub, RegistryStore(path), metrics, lambda: now[0], relay="one")
    hub._tunnels = {"a": {1: _Tunnel("m1"), 2: _Tunnel("m2")}, "b": {1: _Tunnel("m1")}}
    totals.sample()
    hub._tunnels = {"c": {1: _Tunnel("m9")}}
    metrics.moved("c", "machine", "through", 700)
    totals.sample()
    metrics.moved("c", "machine", "through", 50)

    # The process starts again within the hour, and another relay counts too.
    fresh = RegistryMetrics()
    again = NetworkTotals(hub, RegistryStore(path), fresh, lambda: now[0], relay="one")
    fresh.moved("c", "machine", "through", 5)
    again.sample()
    NetworkTotals(hub, RegistryStore(path), RegistryMetrics(), lambda: now[0], relay="two").sample()
    one, two = RegistryStore(path).network_totals(since=0, until=2 * NOW)
    assert (one["orgs_today"], one["machines_today"]) == (3, 4)
    assert (one["orgs_peak"], one["machines_peak"]) == (2, 3)
    assert one["bytes_machine"] == 705 and one["minutes_up"] == 3
    assert (two["relay"], two["orgs_today"]) == ("two", 1)
    now[0] += DAY
    again.sample()
    assert RegistryStore(path).network_totals(since=now[0], until=2 * NOW)[0]["orgs_today"] == 1


def test_a_sample_that_was_not_stored_is_counted_by_the_next(tmp_path):
    store, metrics = RegistryStore(str(tmp_path / "r.db")), RegistryMetrics()
    totals = NetworkTotals(_Hub(), store, metrics, lambda: NOW)
    metrics.link_opened()
    real, store.add_network_totals = store.add_network_totals, lambda *a, **k: 1 / 0
    with pytest.raises(ZeroDivisionError):
        totals.sample()
    store.add_network_totals = real
    totals.sample()
    assert store.network_totals(since=0, until=2 * NOW)[0]["links_opened"] == 1


def test_only_the_operators_signed_question_is_answered(client, app, clock, root):
    register(client, clock, root)
    other = KeyPair.generate()
    register(client, clock, other, org_uuid=ORG_NONE)
    app.state.totals.sample()

    def ask(org, key, payload=None):
        return signed(client, "POST", f"/v1/orgs/{org}/network-totals/query", key,
                      payload or {}, clock)

    assert ask(ORG, root).status_code == 404            # nobody is named yet
    app.state.store.set_network_setting(OPERATOR_ORG, ORG)
    answer = ask(ORG, root)
    assert answer.status_code == 200
    assert [row["orgs_registered"] for row in answer.json()["rows"]] == [2]
    assert answer.json()["addresses_new_7_days"] == 0
    assert sum(d["people"] + d["orgs"] for d in answer.json()["joined"]) == 2
    for days, who in ((1, "p1"), (6, "p2"), (8, "p3")):
        app.state.store.bind_persona_label(who * 32, f"{who}-label", now=NOW - days * DAY)
    assert ask(ORG, root).json()["addresses_new_7_days"] == 2
    assert ask(ORG_NONE, other).status_code == 404      # signed, but not the operator
    assert ask(ORG, other).status_code == 403           # the operator's name, another key
    assert ask(ORG, root, {"hours": 0}).status_code == 400
    clock.advance(3 * HOUR_S)
    assert ask(ORG, root, {"hours": 2}).json()["rows"] == []


@pytest.fixture
def links(client, app, clock, root):
    register(client, clock, root)
    old, young, alive = (mint_link(client, clock, root)["token"] for _ in range(3))
    revoke_link(client, clock, root, old)
    clock.advance(20 * DAY)
    register(client, clock, root)
    revoke_link(client, clock, root, young)
    clock.advance(11 * DAY)
    return old, young, alive


def test_old_links_go_only_when_it_is_switched_on(links, app, clock):
    store, (old, young, alive) = app.state.store, links
    assert retention.delete_due(store, now=clock()) == (0, 0) and store.get_link(old)
    store.set_network_setting(retention.LINK_DAYS, "30")
    assert retention.delete_due(store, now=clock()) == (1, 0)
    assert store.get_link(old) is None
    assert store.get_link(young) and store.get_link(alive)
    clock.advance(20 * DAY)
    assert retention.delete_due(store, now=clock()) == (1, 0)
    assert store.get_link(alive)


def _run(path, capsys, *args):
    status = admin.main(["--db", str(path), *args])
    out = capsys.readouterr()
    return status, json.loads(out.out) if status == 0 else out.err


def test_switching_it_on_says_the_number_first(links, app, clock, tmp_path, monkeypatch, capsys):
    path = tmp_path / "registry.db"
    app.state.store._conn.execute("VACUUM INTO ?", (str(path),))
    monkeypatch.setattr(admin.os, "geteuid", lambda: path.stat().st_uid)
    monkeypatch.setattr(admin.time, "time", lambda: clock())
    status, said = _run(path, capsys, "links", "retention", "on")
    assert status == 2 and "--deletes 1" in said
    assert _run(path, capsys, "links", "retention", "show") == (0, {"days": None, "due_now": 1})
    assert _run(path, capsys, "links", "retention", "on", "--deletes", "1")[1]["days"] == 30
    assert RegistryStore(str(path)).get_link(links[0])      # the relay deletes, not the switch
    assert _run(path, capsys, "links", "retention", "off")[1]["days"] is None
    assert _run(path, capsys, "totals", "operator") == (0, {"operator_org": None})
    assert _run(path, capsys, "totals", "operator", ORG_NONE)[0] == 2
    assert _run(path, capsys, "totals", "operator", ORG)[1] == {"operator_org": ORG}
    assert _run(path, capsys, "totals", "show") == (0, {"rows": []})


def test_old_bundles_go_and_the_next_one_still_comes_after(client, app, clock, root):
    register(client, clock, root)
    store, topic = app.state.store, "0" * 64

    def leave(size=10):
        return store.deposit_bundle(ORG, topic, 1, [], b"x" * size, root.public_hex, now=clock())

    assert [leave(), leave(), leave()] == [1, 2, 3]
    clock.advance(91 * DAY)
    assert retention.delete_due(store, now=clock()) == (0, 0)
    store.set_network_setting(retention.BUNDLE_DAYS, "90")
    assert retention.delete_due(store, now=clock()) == (0, 2)
    assert leave() == 4                     # a reader at 3 sees it
    assert [row["seq"] for row in store.bundles_since(ORG, topic, 0)] == [3, 4]
    assert retention.delete_due(store, now=clock()) == (0, 1)


ANNA = str(uuid.uuid5(uuid.NAMESPACE_URL, "anna"))
BEN = str(uuid.uuid5(uuid.NAMESPACE_URL, "ben"))
CLUB, OURS = str(uuid.uuid4()), str(uuid.uuid4())
PEOPLE = ("people_today", "people_new_today", "people_peak", "orgs_today", "orgs_peak")


def _counting(tmp_path, *created):
    store = RegistryStore(str(tmp_path / "registry.db"))
    for org, at in created:
        store.create_org(org, "ab" * 32, "none", None, now=at, expires_at=NOW + DAY)
    hub, metrics = _Hub(), RegistryMetrics()
    return store, hub, metrics, NetworkTotals(
        hub, store, metrics, lambda: NOW, ours=lambda org: org == OURS)


def test_a_personal_areas_number_is_told_from_an_organizations():
    root = KeyPair.generate().public_hex
    assert is_person(personal_org_uuid(root))
    assert not is_person(str(uuid.uuid4())) and not is_person("not a number")


def test_one_person_with_an_area_and_an_organization_is_one(tmp_path):
    store, hub, _metrics, totals = _counting(
        tmp_path, (ANNA, NOW - 3 * DAY), (CLUB, NOW), (BEN, NOW))
    hub._tunnels = {ANNA: {1: _Tunnel("m1"), 2: _Tunnel("m2")}, CLUB: {1: _Tunnel("m1")}}
    totals.sample()
    (row,) = store.network_totals(since=0, until=2 * NOW)
    assert [row[c] for c in PEOPLE] == [1, 0, 1, 2, 2]
    hub._tunnels = {BEN: {1: _Tunnel("m1")}}
    totals.sample()
    (row,) = store.network_totals(since=0, until=2 * NOW)
    assert [row[c] for c in PEOPLE] == [2, 1, 1, 3, 2]
    for org in (ANNA, BEN, CLUB):
        assert org not in json.dumps(row)


def test_ours_and_who_is_left_out_are_counted_only_in_the_bytes(tmp_path, monkeypatch, capsys):
    store, hub, metrics, totals = _counting(tmp_path, (OURS, NOW), (ANNA, NOW), (BEN, NOW))
    path = tmp_path / "registry.db"
    monkeypatch.setattr(admin.os, "geteuid", lambda: path.stat().st_uid)

    def leave_out(*args):
        code = admin.main(["--db", str(path), "totals", "leave-out", *args])
        return json.loads(capsys.readouterr().out)["left_out"] if code == 0 else code

    assert leave_out(ANNA) == [ANNA] and leave_out() == [ANNA]
    assert leave_out(CLUB) == 2                     # nobody by that number
    hub._tunnels = {OURS: {1: _Tunnel("m1")}, ANNA: {1: _Tunnel("m1")}, BEN: {1: _Tunnel("m1")}}
    metrics.moved(OURS, "machine", "through", 700)
    totals.sample()
    (row,) = store.network_totals(since=0, until=2 * NOW)
    assert [row[c] for c in PEOPLE] == [1] * 5 and row["machines_today"] == 1
    assert row["bytes_machine"] == 700
    ours = lambda org: org == OURS                  # noqa: E731
    today = NOW // DAY * DAY
    assert joined(store, ours, since=today) == [{"day": today, "people": 1, "orgs": 0}]
    assert leave_out(ANNA, "--again") == []
    assert joined(store, ours, since=today) == [{"day": today, "people": 2, "orgs": 0}]


@pytest.mark.parametrize(("memory", "connections", "status"), [
    (399_000_000, 4_999, 503),
    (401_000_000, 5_001, 503),
    (401_000_000, 4_999, 200),
])
def test_room_checks_host_capacity(client, app, monkeypatch, memory, connections, status):
    from tools.network.registry import totals

    monkeypatch.setattr(totals, "available_memory", lambda: memory)
    monkeypatch.setattr(totals, "open_https_connections", lambda: connections)
    monkeypatch.setattr(totals.disk, "used_pct", lambda path: 0)
    assert client.get("/healthz/room").status_code == status
    app.state.totals.sample()
    (row,) = _rows(app)
    assert row["memory_available_min_bytes"] == memory
    assert row["connections_peak"] == connections
    assert row["domains_active_peak"] == 0
