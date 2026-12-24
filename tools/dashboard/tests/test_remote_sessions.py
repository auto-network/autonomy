"""Live session events between fleet machines (graph://9642ab99-bae T5b):
the host's ``/api/events`` serves a fleet caller only events about the
sessions it runs, on the topics a viewer shows; the caller holds one
streamed api call per machine exactly while presence shows a live session
there (connection lifecycle rule 6), reconnects with backoff, and republishes
every event under ``name@machine_pub``. The parity simulator
(test_session_parity, live-event board) proves each topic end to end."""

from __future__ import annotations

import asyncio
import json

import pytest

from tools.dashboard import remote_sessions
from tools.dashboard.event_bus import EventBus

SJC = "b1" * 32
OTHER = "c1" * 32
MACHINE = {"machine": "sjc-2", "machine_pub": SJC, "machine_reachable": True}


# ── the host: what crosses ──────────────────────────────────────────────────


def test_only_the_viewers_topics_about_this_machines_own_sessions_cross():
    project = remote_sessions.project
    assert project("worktree:changed", {"x": 1}) is None
    assert project("session:messages", {"session_id": "auto-1", "entries": []}) == {
        "session_id": "auto-1", "entries": []}
    # A session another machine runs, republished here, never travels back.
    assert project("session:messages", {"session_id": f"auto-9@{SJC}"}) is None
    assert project("session:turn_corrections", {"session_id": "auto-1"}) == {"session_id": "auto-1"}
    assert project("session-contributions", {"session_id": f"auto-9@{SJC}"}) is None
    assert project("approval:pending", {"id": "ap", "session": "auto-1"})["session"] == "auto-1"
    assert project("approval:pending", {"id": "ap"}) is None      # not about a session
    assert project("approval:decided", {"id": "ap", "session": "auto-1"})["session"] == "auto-1"
    assert project("approval:decided", {"id": "ap", "session": f"auto-9@{SJC}"}) is None
    # Worktree rows: this machine's whole list, its own sessions' rows only;
    # an empty list crosses, since it clears what a viewer shows.
    assert project("worktrees", [{"session_name": "auto-1", "is_dirty": True},
                                 {"session_name": f"auto-9@{SJC}"}]) == [
        {"session_name": "auto-1", "is_dirty": True}]
    assert project("worktrees", []) == []
    # A share or attachment tile crosses as its own session event, carrying
    # the row: no lookup on the host, no fetch back on the caller.
    tile = {"session_id": "auto-1", "key": "3f2c9e1a-0d4b-4c8e-9f1a-2b3c4d5e6f70",
            "upload": {"rel_path": ".attachments/t/a.png", "filename": "a.png"}}
    assert project("session:attachments", tile) == tile
    assert project("session:attachments", {**tile, "session_id": f"auto-9@{SJC}"}) is None
    # Settings changes do not cross, the upload set's included.
    assert project("setting.changed", {"set_id": "dashboard.session.upload",
                                       "key": "k", "session": "auto-1"}) is None
    # An ending is judged by its tmux name, not the card's source id.
    assert project("session:ended", {"id": "src-1", "tmux_session": "auto-1"}) is not None
    assert project("session:ended", {"id": "src-1", "tmux_session": f"auto-9@{SJC}"}) is None


def test_a_designs_new_revision_crosses_once_and_never_travels_back():
    event = {"revision_id": "r2", "design_id": "d1", "revision_seq": 2}
    assert remote_sessions.project("design:d1", event) == event
    there = remote_sessions.addressed("design:d1", event, SJC, MACHINE)
    assert there == ("design:d1", {**event, "machine_pub": SJC})
    assert remote_sessions.project(*there) is None              # republished there, it stays there
    assert remote_sessions.project("design:d1", {}) is None and remote_sessions.project("design:d1", None) is None
    assert remote_sessions.project("session-design:auto-1", event) is None


def test_registry_rows_cross_whole_and_only_this_machines_own():
    rows = [{"session_id": "auto-1", "label": "x", "todos": [1], "group": "g",
             "dispatch_nag_enabled": True},
            {"session_id": f"auto-9@{SJC}", "label": "theirs"}]
    assert remote_sessions.project("session:registry", rows) == [rows[0]]
    assert remote_sessions.project("session:registry", []) == []


def test_the_host_stream_is_the_projected_bus_cached_registry_first():
    async def run():
        bus = EventBus()
        await bus.broadcast("session:registry", [{"session_id": "auto-1"}])
        queue = bus.subscribe()
        out = remote_sessions.peer_events(queue, unsubscribe=bus.unsubscribe)
        first = await anext(out)
        await bus.broadcast("worktree:changed", {})
        await bus.broadcast("session:messages", {"session_id": "auto-1", "entries": []})
        second = await anext(out)
        await out.aclose()
        return first, second, len(bus._subscribers) if hasattr(bus, "_subscribers") else 0

    first, second, _ = asyncio.run(run())
    assert first == {"event": "session:registry", "data": json.dumps([{"session_id": "auto-1"}])}
    assert second["event"] == "session:messages"


# ── the caller: addressing ──────────────────────────────────────────────────


def test_every_event_is_republished_under_the_machines_key():
    addressed = remote_sessions.addressed
    topic, data = addressed("session:registry",
                            [{"session_id": "auto-1", "tmux_session": "auto-1", "label": "x"}],
                            SJC, MACHINE)
    assert topic == remote_sessions.REMOTE_ROWS_TOPIC
    (row,) = data["rows"]
    assert row["session_id"] == row["tmux_session"] == f"auto-1@{SJC}"
    assert (row["machine"], row["machine_pub"], row["label"]) == ("sjc-2", SJC, "x")
    assert addressed("session:turn_corrections", {"session_id": "auto-1"}, SJC, MACHINE)[1] == {
        "session_id": f"auto-1@{SJC}"}
    assert addressed("approval:pending", {"id": "ap", "session": "auto-1"}, SJC, MACHINE)[1][
        "session"] == f"auto-1@{SJC}"
    assert addressed("approval:decided", {"id": "ap", "session": "auto-1"}, SJC, MACHINE) == (
        "approval:decided", {"id": "ap", "session": f"auto-1@{SJC}"})
    # Another machine's worktree rows: their own topic, names addressed.
    assert addressed("worktrees", [{"session_name": "auto-1", "commits_ahead": 2},
                                   {"session_name": None}], SJC, MACHINE) == (
        remote_sessions.REMOTE_WORKTREES_TOPIC,
        {"machine_pub": SJC, "rows": [{"session_name": f"auto-1@{SJC}", "commits_ahead": 2}]})
    upload = {"rel_path": ".attachments/t/a.png", "filename": "a.png",
              "target_session": "auto-1"}
    assert addressed("session:attachments",
                     {"session_id": "auto-1", "key": "3f2c9e1a", "upload": upload},
                     SJC, MACHINE) == (
        "session:attachments",
        {"session_id": f"auto-1@{SJC}", "key": "3f2c9e1a", "upload": upload})
    # Another machine's per-session resources: its own topic, keys addressed.
    topic, res = addressed("resources", {"auto-1": {"cpu_pct": 3}}, SJC, MACHINE)
    assert topic == remote_sessions.REMOTE_RESOURCES_TOPIC
    assert res == {"machine_pub": SJC, "sessions": {f"auto-1@{SJC}": {"cpu_pct": 3}}}
    _topic, msg = addressed("session:messages", {"session_id": "auto-1", "entries": []},
                            SJC, MACHINE)
    assert msg["session_id"] == f"auto-1@{SJC}"


def test_an_ending_keeps_its_card_id_shape_around_the_address():
    _topic, ended = remote_sessions.addressed(
        "session:ended", {"id": "sse-ended:auto-1", "tmux_session": "auto-1"}, SJC, MACHINE)
    assert ended["tmux_session"] == f"auto-1@{SJC}"
    assert ended["id"] == f"sse-ended:auto-1@{SJC}"
    assert ended["machine_pub"] == SJC
    _topic, other = remote_sessions.addressed(
        "session:ended", {"id": "src-77", "tmux_session": "auto-1"}, SJC, MACHINE)
    assert other["id"] == "src-77"


def test_the_newest_activity_and_tokens_are_folded_from_the_events():
    latest, fold = {}, remote_sessions.fold_latest
    address = f"auto-1@{SJC}"
    stale = {f"gone@{SJC}": {"activity": "idle"}, f"auto-9@{OTHER}": {"activity": "idle"}}
    latest.update(stale)
    fold(latest, SJC, *remote_sessions.addressed("session:registry", [{
        "session_id": "auto-1", "attention": "idle", "context_tokens": 1000,
        "last_activity": 50, "graph_source_id": "src-1", "topics": ["a"]}], SJC, MACHINE),
        now=100)
    # A registry is the machine's whole list: its absent sessions go, another
    # machine's stay.
    assert set(latest) == {address, f"auto-9@{OTHER}"}
    assert latest[address] == {"activity": "idle", "context_tokens": 1000,
                               "last_activity": 50, "graph_source_id": "src-1",
                               "topics": ["a"]}
    fold(latest, SJC, *remote_sessions.addressed("session:messages", {
        "session_id": "auto-1", "entries": [{"type": "assistant"}],
        "activity_state": "thinking", "context_tokens": 2000}, SJC, MACHINE), now=200)
    assert (latest[address]["activity"], latest[address]["context_tokens"],
            latest[address]["last_activity"]) == ("thinking", 2000, 200)
    fold(latest, SJC, *remote_sessions.addressed(
        "session:ended", {"id": "sse-ended:auto-1", "tmux_session": "auto-1"}, SJC, MACHINE),
        now=300)
    assert address not in latest
    remote_sessions.forget_machine(latest, OTHER)
    assert latest == {}


def test_server_sent_events_are_parsed_as_they_complete():
    sse = remote_sessions._Sse()
    assert list(sse.feed(b": ping\r\n\r\nevent: session:messages\r\ndata: {\"a\"")) == []
    assert list(sse.feed(b": 1}\r\n\r\nevent: heartbeat\ndata: {}\n\n")) == [
        ("session:messages", '{"a": 1}'), ("heartbeat", "{}")]


# ── the caller: holding the streams (rule 6) ────────────────────────────────


@pytest.fixture
def holder(monkeypatch):
    """A RemoteEvents whose presence the test sets, with every stream a
    task that records its machine and then waits."""
    from tools.dashboard import fleet_machines, session_presence

    presence: list[dict] = []
    monkeypatch.setattr(session_presence, "read_presence", lambda: list(presence))
    monkeypatch.setattr(fleet_machines, "_context", lambda: (
        session_presence.LocalMachine("a1" * 32, "id-home"),
        {SJC: "id-sjc", OTHER: "id-other"}, {"id-sjc": "sjc-2"}, {}))
    opened: list[str] = []

    async def hold(self, pub):
        opened.append(pub)
        self._set_live(pub, True)
        await asyncio.Event().wait()

    monkeypatch.setattr(remote_sessions.RemoteEvents, "_hold", hold)
    return presence, opened


def _row(pub, local=False):
    return {"tmux_name": "auto-1", "machine_pub": pub, "local": local}


def test_a_stream_is_held_exactly_while_presence_shows_a_live_session_there(holder):
    presence, opened = holder

    async def run():
        bus = EventBus()
        machines = bus.subscribe()
        events = remote_sessions.RemoteEvents(bus)
        assert await events.once() == set() and opened == []          # nothing live
        presence[:] = [_row("a1" * 32, local=True), _row(SJC), _row(SJC)]
        assert await events.once() == {SJC}
        await asyncio.sleep(0)
        assert opened == [SJC] and events.connected(SJC)
        await events.once()                                            # still wanted: kept
        assert opened == [SJC]
        presence[:] = [_row("a1" * 32, local=True)]                    # its last session ended
        await events.once()
        assert not events.connected(SJC) and events._streams == {}
        states = []
        while not machines.empty():
            topic, data, _seq = machines.get_nowait()
            if topic == remote_sessions.REMOTE_MACHINES_TOPIC:
                states.append(data[SJC])
        await events.stop()
        return states

    assert asyncio.run(run()) == [True, False]


def test_a_lost_or_refused_stream_reconnects_with_backoff(monkeypatch):
    from tools.dashboard import remote_api

    delays, calls = [], []

    async def refused(target, method, path, **_kw):
        calls.append((target, method, path))
        return {"v": 1, "ok": False, "refusal": "destination-slot-absent"}, None

    async def sleep(delay):
        delays.append(delay)
        if len(delays) >= 7:
            raise asyncio.CancelledError

    monkeypatch.setattr(remote_api, "call", refused)
    monkeypatch.setattr(remote_sessions.asyncio, "sleep", sleep)

    async def run():
        events = remote_sessions.RemoteEvents(EventBus())
        try:
            await events._hold(SJC)
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    assert calls[0] == ((remote_api.FLEET, SJC), "GET", "/api/events")
    assert delays == [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]


def test_a_microvm_hosts_stream_is_held_in_its_organization(monkeypatch):
    """auto-yhsbs.7: the event stream to the host of a live microvm session
    is opened at the host's organization target; a machine presence shows
    stays on the personal fleet."""
    from types import SimpleNamespace

    from tools.dashboard import fleet_machines, remote_api, session_presence
    from tools.dashboard.dao import dashboard_db

    host = {"org": "autonomy", "persona_pub": "d1" * 32, "machine_pub": OTHER}
    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: [{**host, "machine_id": "e1" * 32}])
    monkeypatch.setattr(fleet_machines, "_context", lambda: (
        SimpleNamespace(machine_pub="a0" * 32), {}, {}, {}))
    monkeypatch.setattr(dashboard_db, "live_microvm_hosts", lambda: {OTHER})
    # A live session on the host, in the organization the host is listed in.
    monkeypatch.setattr(dashboard_db, "live_microvm_sessions",
                        lambda pub: ["auto-vm"] if pub == OTHER else [])
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: (
        {"tmux_name": name, "project": "autonomy"} if name == "auto-vm" else None))
    # Its placement, as the launch recorded it: the host's persona key, by
    # which the host is found (fleet_machines.session_host_target).
    monkeypatch.setattr(dashboard_db, "get_session_placement", lambda name: (
        {"backend": "microvm", "host_machine_pub": OTHER, "host_persona_pub": host["persona_pub"]}
        if name == "auto-vm" else None))
    monkeypatch.setattr(session_presence, "read_presence",
                        lambda: [{"machine_pub": SJC, "local": False}])
    calls = []

    async def refused(target, method, path, **_kw):
        calls.append(target)
        return {"v": 1, "ok": False, "refusal": "destination-slot-absent"}, None

    monkeypatch.setattr(remote_api, "call", refused)

    async def run():
        events = remote_sessions.RemoteEvents(EventBus())
        assert events.wanted() == {OTHER, SJC}
        await events._attempt(OTHER)
        await events._attempt(SJC)

    asyncio.run(run())
    assert calls == [(remote_api.ORG, host), (remote_api.FLEET, SJC)]


def test_presence_rows_are_keyed_by_machine_pub(monkeypatch):
    from tools.dashboard import fleet_machines, session_presence

    monkeypatch.setattr(session_presence, "read_presence", lambda: [
        {"tmux_name": "auto-9", "machine_pub": SJC, "machine": "sjc-2", "local": False,
         "reachable": True, "label": "Sweep", "state": "ACTIVE", "since": 5},
        {"tmux_name": "auto-1", "machine_pub": "a1" * 32, "machine": "home", "local": True}])
    (row,) = fleet_machines.presence_rows()
    assert (row["session_id"], row["machine"], row["machine_pub"], row["label"]) == (
        f"auto-9@{SJC}", "sjc-2", SJC, "Sweep")


def test_every_remote_rows_broadcast_carries_every_machines_rows():
    """The bus keeps only a topic's LAST event for a page that opens later:
    one machine's rows must not hide another's (operator, 2026-10-06: SJC's
    cards came up half-empty on a freshly loaded desktop page)."""
    from tools.dashboard.event_bus import EventBus

    other = "e7" * 32

    class Pieces:
        def __init__(self, rows):
            self._chunks = [(f"event: session:registry\ndata: {json.dumps(rows)}\n\n".encode(),
                             False)]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._chunks:
                raise StopAsyncIteration
            return self._chunks.pop(0)

    async def go():
        bus = EventBus()
        events = remote_sessions.RemoteEvents(bus)
        events._names = {SJC: "sjc-2", other: "sjc-3"}
        await events._stream(SJC, Pieces([{"session_id": "auto-1", "org": "autonomy"}]))
        await events._stream(other, Pieces([{"session_id": "auto-7", "org": "anchore"}]))
        queue = bus.subscribe()        # a page opening now: the cached last event
        topic, data, _seq = queue.get_nowait()
        while topic != remote_sessions.REMOTE_ROWS_TOPIC:
            topic, data, _seq = queue.get_nowait()
        return {r["session_id"]: r["org"] for r in data["rows"]}

    assert asyncio.run(go()) == {f"auto-1@{SJC}": "autonomy", f"auto-7@{other}": "anchore"}


def test_a_stale_registry_row_is_lifted_to_the_newest_activity_the_streams_carried():
    """``/api/sessions/presence`` served each machine's last whole registry,
    which fires on session changes, not on work: a session working this minute
    read 27 h idle after a page reload (operator, 2026-10-29). The fresher
    activity the message events carried must win, and only when it is newer."""
    events = remote_sessions.RemoteEvents(EventBus())
    stored = [
        {"session_id": f"auto-1@{SJC}", "last_activity": 100.0},    # stale, live is newer
        {"session_id": f"auto-2@{SJC}", "last_activity": 500.0},    # live is older: keep
        {"session_id": f"auto-3@{SJC}", "last_activity": 50.0},     # no live detail
        {"session_id": f"auto-4@{SJC}", "last_activity": None},     # no value yet
        {"session_id": f"auto-5@{SJC}", "last_activity": 70.0},     # live value absent
    ]
    events._rows = {SJC: stored}
    events._latest = {
        f"auto-1@{SJC}": {"last_activity": 900.0},
        f"auto-2@{SJC}": {"last_activity": 400.0},
        f"auto-4@{SJC}": {"last_activity": 30.0},
        f"auto-5@{SJC}": {"last_activity": None},
    }
    got = {r["session_id"].split("@")[0]: r["last_activity"] for r in events.all_rows()}
    assert got == {"auto-1": 900.0, "auto-2": 500.0, "auto-3": 50.0,
                   "auto-4": 30.0, "auto-5": 70.0}
    assert [r["last_activity"] for r in stored] == [100.0, 500.0, 50.0, None, 70.0], \
        "the held snapshot must stay as the machine sent it"


def test_a_message_event_after_the_registry_lifts_the_row_the_page_backfill_reads():
    """The same through the real stream: a registry row, then the session
    working (a message batch): the rows a late page fetches are no longer the
    registry's old ``last_activity``."""

    class Pieces:
        def __init__(self, *events):
            self._chunks = [(f"event: {topic}\ndata: {json.dumps(data)}\n\n".encode(), False)
                            for topic, data in events]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._chunks:
                raise StopAsyncIteration
            return self._chunks.pop(0)

    async def go():
        events = remote_sessions.RemoteEvents(EventBus())
        events._names = {SJC: "sjc-2"}
        await events._stream(SJC, Pieces(
            ("session:registry", [{"session_id": "auto-1", "last_activity": 100.0}]),
            ("session:messages", {"session_id": "auto-1", "entries": [{"role": "assistant"}]}),
        ))
        return events.all_rows()

    (row,) = asyncio.run(go())
    assert row["session_id"] == f"auto-1@{SJC}"
    assert row["last_activity"] > 1_000_000_000, "lifted to the time the message arrived"


def test_every_machines_worktree_rows_ride_in_each_remote_worktrees_event():
    """A Home viewer of an SJC session lights its changed-code indicator from
    the cached event a page opening now replays: one machine's rows must not
    hide another's (operator, 2026-10-08)."""
    from tools.dashboard.event_bus import EventBus

    other = "e7" * 32

    class Pieces:
        def __init__(self, rows):
            self._chunks = [(f"event: worktrees\ndata: {json.dumps(rows)}\n\n".encode(), False)]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._chunks:
                raise StopAsyncIteration
            return self._chunks.pop(0)

    async def go():
        bus = EventBus()
        events = remote_sessions.RemoteEvents(bus)
        events._names = {SJC: "sjc-2", other: "sjc-3"}
        await events._stream(SJC, Pieces([{"session_name": "auto-1", "commits_ahead": 1}]))
        await events._stream(other, Pieces([]))
        queue = bus.subscribe()
        topic, data, _seq = queue.get_nowait()
        while topic != remote_sessions.REMOTE_WORKTREES_TOPIC:
            topic, data, _seq = queue.get_nowait()
        return data

    assert asyncio.run(go()) == {"machines": {
        SJC: [{"session_name": f"auto-1@{SJC}", "commits_ahead": 1}], other: []}}


def test_the_presence_route_carries_the_rows_other_machines_forwarded(test_app, monkeypatch):
    """A page fetches remote cards' live rows with presence, so a page that
    missed the stream's connect-time replay still fills them in."""
    from starlette.testclient import TestClient

    from tools.dashboard import fleet_machines, server

    class Remote:
        def all_rows(self):
            return [{"session_id": f"auto-1@{SJC}", "entry_count": 3, "org": "autonomy"}]

    monkeypatch.setattr(fleet_machines, "presence_rows", lambda: [])
    with TestClient(test_app) as client:
        # After startup, which installs the real RemoteEvents.
        monkeypatch.setattr(server, "_remote_subscriptions", Remote())
        got = client.get("/api/sessions/presence").json()
    assert got["rows"] == [{"session_id": f"auto-1@{SJC}", "entry_count": 3, "org": "autonomy"}]


def test_the_presence_route_carries_the_rows_other_machines_forwarded(test_app, monkeypatch):
    """A page fetches remote cards' live rows with presence, so a page that
    missed the stream's connect-time replay still fills them in (operator,
    2026-10-06: SJC cards half-empty on a freshly loaded desktop page)."""
    from starlette.testclient import TestClient

    from tools.dashboard import fleet_machines, server

    class Remote:
        def all_rows(self):
            return [{"session_id": f"auto-1@{SJC}", "entry_count": 3, "org": "autonomy"}]

    monkeypatch.setattr(fleet_machines, "presence_rows", lambda: [])
    with TestClient(test_app) as client:
        # After startup, which installs the real RemoteEvents.
        monkeypatch.setattr(server, "_remote_subscriptions", Remote())
        got = client.get("/api/sessions/presence").json()
    assert got["rows"] == [{"session_id": f"auto-1@{SJC}", "entry_count": 3, "org": "autonomy"}]


def test_relayed_worktree_rows_are_summaries_and_an_unchanged_list_is_not_republished():
    """A peer on older code sends full rows (commit lists, paths). Home
    relays only the summary, and a re-sent list that changed nothing (e.g.
    only reordered) is not republished to every open page."""
    from tools.dashboard.event_bus import EventBus

    full = {"session_name": "auto-1", "repo_name": "autonomy", "commits_ahead": 2,
            "is_dirty": False, "commits": [{"sha": "a" * 40, "body": "x" * 500}],
            "worktree_path": "/app/data/worktrees/auto-1"}
    other = {"session_name": "auto-2", "repo_name": "autonomy", "commits_ahead": 0}

    class Pieces:
        def __init__(self, *lists):
            self._chunks = [(f"event: worktrees\ndata: {json.dumps(rows)}\n\n".encode(), False)
                            for rows in lists]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._chunks:
                raise StopAsyncIteration
            return self._chunks.pop(0)

    async def go():
        bus = EventBus()
        events = remote_sessions.RemoteEvents(bus)
        events._names = {SJC: "sjc-2"}
        queue = bus.subscribe()
        await events._stream(SJC, Pieces([full, other], [other, full]))
        out = []
        while not queue.empty():
            topic, data, _seq = queue.get_nowait()
            if topic == remote_sessions.REMOTE_WORKTREES_TOPIC:
                out.append(data)
        return out

    events = asyncio.run(go())
    assert len(events) == 1, "the reordered re-send was not republished"
    rows = events[0]["machines"][SJC]
    assert [r["session_name"] for r in rows] == [f"auto-1@{SJC}", f"auto-2@{SJC}"]
    assert "commits" not in rows[0] and "worktree_path" not in rows[0]
    assert rows[0]["commits_ahead"] == 2
