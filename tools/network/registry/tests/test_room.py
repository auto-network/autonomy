"""How many visits may be open at once: set without a restart, never more than
the machine takes, counted beside the limit, and said before it is full."""

from __future__ import annotations

import sqlite3

import pytest

from tools.network.registry import admin, room
from tools.network.registry import app as registry_app
from tools.network.registry.abuse import ACTIVE_LIMITS, RelayAbuseLimiter
from tools.network.registry.store import RegistryStore
from tools.network.registry.tests.conftest import NOW

WHO = ["--by", "the network's operator", "--why", "a busy day"]


@pytest.fixture()
def small(monkeypatch):
    monkeypatch.setattr(room, "ceiling", lambda: 3_000)


def _visit(limiter, n):
    ticket = limiter.begin(f"198.{18 + n // 250}.{n % 250}.7")
    return limiter.acquire(limiter.resolve(ticket, f"name{n}.example", f"org-{n}"))


def _admin(path, capsys, *args):
    status = admin.main(["--db", str(path), "room", *args])
    return status, "".join(capsys.readouterr())


def test_the_number_holds_without_a_restart_and_ends_nobodys_visit(small):
    store, limiter = RegistryStore(":memory:"), RelayAbuseLimiter()
    at_work = room.Room(store, limiter)
    assert limiter.most_visits == ACTIVE_LIMITS["process"]
    store.set_network_setting(room.SETTING, "64")
    at_work.apply()
    held = [_visit(limiter, n) for n in range(64)]
    assert None not in held and _visit(limiter, 64) is None
    store.set_network_setting(room.SETTING, "65")
    at_work.apply()
    assert _visit(limiter, 65) is not None
    store.set_network_setting(room.SETTING, "64")
    at_work.apply()
    assert not any(lease.released for lease in held)
    held[0].release()
    assert _visit(limiter, 66) is None          # one left, one had been too many
    held[1].release()
    assert _visit(limiter, 67) is not None
    # Another relay on the same store, after a restart: the same number.
    assert room.Room(store, RelayAbuseLimiter())._limiter.most_visits == 64


def test_a_slip_of_the_finger_does_not_get_past_the_machines_memory(tmp_path, small, monkeypatch, capsys):
    monkeypatch.delenv("AUTONOMY_SESSION", raising=False)
    path = tmp_path / "r.db"
    RegistryStore(str(path)).close()
    status, said = _admin(path, capsys, "set", "20480", *WHO)
    assert status == 2 and "between 64 and 3000" in said
    assert _admin(path, capsys, "set", "0", *WHO)[0] == 2
    status, said = _admin(path, capsys, "set", "2048", *WHO)
    assert status == 0 and '"visits_at_once": 2048' in said and '"most_this_machine_takes": 3000' in said
    store = RegistryStore(str(path))
    assert store.org_block_log(None)[-1]["reason"] == "a busy day"
    # The same store on a smaller machine: what that one takes.
    monkeypatch.setattr(room, "ceiling", lambda: 500)
    assert room.wanted(store) == 500
    store.close()
    assert _admin(path, capsys, "default", *WHO)[0] == 0


def test_only_the_networks_operator_sets_it(tmp_path, small, monkeypatch, capsys):
    path = tmp_path / "r.db"
    RegistryStore(str(path)).close()
    monkeypatch.setenv("AUTONOMY_SESSION", "a-session")
    status, said = _admin(path, capsys, "set", "2048", *WHO)
    assert status == 2 and "operator's own act" in said
    assert _admin(path, capsys, "show")[0] == 0


def test_three_fifths_of_the_memory_at_a_megabyte_each(monkeypatch):
    memory = {"SC_PHYS_PAGES": 500_000, "SC_PAGE_SIZE": 4096}
    monkeypatch.setattr(room.os, "sysconf", memory.get)
    assert room.ceiling() == 1171 and room.ceiling() >= ACTIVE_LIMITS["process"]


def test_the_most_at_once_stands_beside_the_limit_and_low_is_said_early(client, app, small, monkeypatch):
    app.state.store.set_network_setting(room.SETTING, "100")
    app.state.room.apply()
    limiter = app.state.abuse_limiter
    held = [_visit(limiter, n) for n in range(79)]
    assert client.get("/healthz/room").status_code == 200
    held.append(_visit(limiter, 79))
    now = registry_app.time.monotonic()
    monkeypatch.setattr(registry_app.time, "monotonic", lambda: now + registry_app.ROOM_ANSWER_S)
    reply = client.get("/healthz/room")
    assert reply.status_code == 503 and reply.json() == {"ok": False}
    for lease in held:
        lease.release()
    app.state.totals.sample()
    app.state.totals.sample()                   # nobody any more: the hour keeps its peak
    (row,) = app.state.store.network_totals(since=0, until=2 * NOW)
    assert (row["visits_peak"], row["visits_limit"]) == (80, 100)
    assert not app.state.room.low()


def test_a_store_from_before_gets_the_two_columns(tmp_path):
    path = tmp_path / "r.db"
    RegistryStore(str(path)).close()
    with sqlite3.connect(path) as db:
        for column in ("visits_peak", "visits_limit"):
            db.execute(f"ALTER TABLE network_totals DROP COLUMN {column}")
        db.execute("INSERT INTO network_totals (hour, relay, pages_opened) VALUES (0, 'relay', 7)")
    for _ in range(2):
        store = RegistryStore(str(path))
        (row,) = store.network_totals(since=0, until=1)
        assert (row["pages_opened"], row["visits_peak"], row["visits_limit"]) == (7, 0, 0)
        store.close()
