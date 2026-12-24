"""A save into a store somebody else is writing to waits by itself.

Seen 2026-12-24: one ``graph set`` into a locked store held the whole
dashboard for 4.7 s and ended in a 500 (auto-kd6tl). With a real store, a
write lock that is really held, and a real event loop."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time

import httpx
import pytest

from tools.dashboard import server, session_board_settings, store_saves
from tools.graph import ops, schemas
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import SCHEMAS, UPCONVERTERS, home

SET = "autonomy.test.saves"


@pytest.fixture
def store(tmp_path, monkeypatch):
    """The organization's store; ``hold()`` takes its write lock."""
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    for name in ("GRAPH_DB", "GRAPH_API", "DASHBOARD_MOCK"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DASHBOARD_AUTH", "off")
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("autonomy").close()
    kept = dict(SCHEMAS), dict(UPCONVERTERS)

    @home("organization")
    class V1(schemas.SettingSchema):
        set_id = SET
        schema_revision = 1
    schemas.register_schema(SET, 1, V1)
    monkeypatch.setattr(server.api_auth, "organization_scope_from_request", lambda request, **kw: "autonomy")
    held = []

    def hold():
        conn = sqlite3.connect(orgs / "autonomy.db", isolation_level=None, check_same_thread=False)
        conn.execute("BEGIN IMMEDIATE")
        held.append(conn)
        return lambda: (conn.execute("ROLLBACK"), held.remove(conn), conn.close())
    yield hold
    for conn in held:
        conn.close()
    for registry, was in zip((SCHEMAS, UPCONVERTERS), kept):
        registry.clear()
        registry.update(was)
    GraphDB.close_all_pooled()


def _with_pages(work):
    """*work(client)* on a loop that also answers a page all the while: what it
    returned, and the longest time the loop did nothing else."""
    async def main():
        silence, last, over = 0.0, time.monotonic(), False

        async def beat():
            nonlocal silence, last
            while not over:
                await asyncio.sleep(0.005)
                now = time.monotonic()
                silence, last = max(silence, now - last), now
        beating = asyncio.create_task(beat())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://test",
                                     timeout=60) as client:
            await client.get("/api/session/none")  # what is read once is read
            silence = 0.0
            said = await work(client)
        over = True
        await beating
        return said, silence
    return asyncio.run(main())


def _save(client, key, payload):
    return client.post("/api/graph/setting", json={"set_id": SET, "schema_revision": 1, "key": key, "payload": payload})


def _is(key):
    return (ops.read_set_key(SET, key, org="autonomy", peers=[]) or {}).get("payload")


def test_ten_saves_into_a_held_store_hold_nobody_up_and_say_so(store, monkeypatch):
    monkeypatch.setattr(store_saves, "TURN_S", 1.0)
    let_go = store()

    async def ten(client):
        began = time.monotonic()
        said = await asyncio.gather(*(_save(client, f"k{n}", {"n": n}) for n in range(10)))
        return [(a.status_code, a.json()) for a in said], time.monotonic() - began
    (said, took), silence = _with_pages(ten)
    let_go()
    assert said == [(503, {"error": "Not saved: another write is going on. Try again."})] * 10
    assert silence < 0.5, silence
    assert took < 9  # nobody waits for all those before
    assert all(_is(f"k{n}") is None for n in range(10))


def test_a_save_that_was_answered_with_yes_is_there_and_the_order_holds(store):
    let_go = store()
    threading.Timer(1.0, let_go).start()

    async def saves(client):
        asked = [asyncio.ensure_future(_save(client, "same", {"n": n})) for n in range(8)]
        first = await asked[0]
        assert first.status_code == 201 and _is("same") is not None
        said = [first, *[await a for a in asked[1:]]]
        base = said[-1].json()["id"]
        over = await client.post(f"/api/graph/setting/{base}/override", json={"payload": {"more": 1}})
        return [a.status_code for a in said], over.status_code
    (said, over), silence = _with_pages(saves)
    assert (said, over) == ([201] * 8, 201)
    assert _is("same") == {"n": 7, "more": 1}
    assert silence < 0.5, silence


def test_the_other_ways_to_change_one_wait_in_a_thread_too(store):
    async def all_of_them(client):
        base = (await _save(client, "k", {"n": 1})).json()["id"]
        said, one = [], f"/api/graph/setting/{base}"
        for how, where, body in (("POST", f"{one}/override", {"payload": {"n": 2}}), ("POST", f"{one}/exclude", {}),
                                 ("POST", f"{one}/promote", {"to_state": "curated"}), ("POST", f"{one}/deprecate", {}),
                                 ("POST", f"{one}/undeprecate", {}), ("DELETE", one, None),
                                 ("POST", f"/api/graph/settings/{SET}/migrate", {"to_rev": 1})):
            release = threading.Timer(0.4, store())
            release.start()
            began = time.monotonic()
            answer = await client.request(how, where, json=body)
            await asyncio.to_thread(release.join)
            said.append((where.rsplit("/", 1)[-1], answer.status_code, time.monotonic() - began > 0.3))
        return said
    said, silence = _with_pages(all_of_them)
    assert silence < 0.3, (silence, said)
    # (Migrating what is up to date writes nothing; a promoted one isn't deleted.)
    assert [status for _, status, _ in said] == [201, 201, 200, 200, 200, 400, 200], said


def test_a_save_ends_when_whoever_asked_has_gone(store):
    let_go = store()

    async def leave(client):
        asked = asyncio.ensure_future(_save(client, "left", {"n": 1}))
        await asyncio.sleep(0.3)
        asked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asked
        let_go()
        for _ in range(200):
            if _is("left"):
                break
            await asyncio.sleep(0.02)
        # and the store's turn is free again
        return (await _save(client, "next", {"n": 2})).status_code
    said, _ = _with_pages(leave)
    assert said == 201 and _is("left") == {"n": 1}


def test_who_asks_goes_along():
    import contextvars

    who = contextvars.ContextVar("who", default=None)

    async def ask():
        async def one(name):
            who.set(name)
            return await store_saves.save(name, lambda: (who.get(), threading.get_ident()))
        return await asyncio.gather(one("a"), one("b"))
    said = asyncio.run(ask())
    assert [name for name, _ in said] == ["a", "b"] and threading.get_ident() not in [t for _, t in said]


def test_what_another_error_says_is_not_changed():
    async def fail():
        def call():
            raise sqlite3.OperationalError("no such table: settings")
        with pytest.raises(sqlite3.OperationalError, match="no such table"):
            await store_saves.save("x", call)
        return await store_saves.save("x", lambda: 7)
    assert asyncio.run(fail()) == 7


def test_old_group_members_are_renamed_beside_the_loop(monkeypatch):
    """The session registry does it whenever it reads the groups."""
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from tools.dashboard.dao import dashboard_db

    stored, wrote, hold = {"g": {"members": [{"session": "auto-1"}]}}, [], threading.Event()

    def write(slug, row):
        wrote.append((threading.get_ident(), [m["session"] for m in row["members"]]))
        stored[slug] = {"members": [dict(m) for m in row["members"]]}
    monkeypatch.setattr(session_board_settings, "_local_pub", lambda: "me")
    monkeypatch.setattr(session_board_settings, "_legacy_checked", set())
    monkeypatch.setattr(session_board_settings, "_write", write)
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"tmux_name": name})
    monkeypatch.setattr(session_board_settings.settings_ops, "read_set", lambda *a, **k: SimpleNamespace(members=[
        SimpleNamespace(key=slug, id="1", payload={"members": [dict(m) for m in row["members"]]})
        for slug, row in stored.items()]))
    monkeypatch.setattr(store_saves, "_beside", ThreadPoolExecutor(max_workers=1))
    store_saves._beside.submit(hold.wait, 5)

    async def main():
        rows = session_board_settings._rows()
        stored["g"]["members"].append({"session": "auto-2@me"})  # changed meanwhile
        return [m["session"] for m in rows["g"]["members"]]
    assert asyncio.run(main()) == ["auto-1@me"] and not wrote
    hold.set()
    store_saves._beside.submit(lambda: None).result(5)
    assert [names for _, names in wrote] == [["auto-1@me", "auto-2@me"]] and wrote[0][0] != threading.get_ident()


def test_tidying_up_goes_beside_the_loop_in_order(monkeypatch):
    done, over = [], threading.Event()
    store_saves.beside(lambda: done.append("at once"), "x")
    assert done == ["at once"]

    async def main():
        began = time.monotonic()
        store_saves.beside(lambda: (time.sleep(0.3), done.append(1)), "x")
        store_saves.beside(lambda: 1 / 0, "a thing that fails")
        store_saves.beside(lambda: (done.append(2), over.set()), "x")
        monkeypatch.setattr(session_board_settings, "_last_prune", 0.0)
        monkeypatch.setattr(session_board_settings, "prune_ended_members", lambda: done.append(threading.get_ident()) or 0)
        session_board_settings._prune_now_and_then()
        return time.monotonic() - began
    assert asyncio.run(main()) < 0.2
    assert over.wait(5)
    store_saves._beside.submit(lambda: None).result(5)
    assert done[:3] == ["at once", 1, 2] and done[3] != threading.get_ident()
