"""A watched service stops answering: the phone rings once, from one machine,
and once more when it is back. A dead line of our own is not an outage."""

from __future__ import annotations

import http.server
import json
import sqlite3
import threading

import pytest

from tools.dashboard import service_watch as sw
from tools.dashboard import web_push
from tools.dashboard.tests.test_web_push import _enroll, transport  # noqa: F401  (fixture)
from tools.graph.schemas.registry import SchemaValidationError
from tools.graph.schemas.service_watch import ServiceWatchV1

HOME, OTHER = "machine-home", "machine-other"
ROW = {"label": "The network", "urls": ["https://service.example/healthz"],
       "controls": ["https://control.example/"], "rings_from": HOME}
T0 = 1_800_000_000.0


class _World:
    """Two machines, one service, one control address."""

    def __init__(self, monkeypatch):
        self.row, self.up, self.line = dict(ROW), True, True
        self.here, self.heard = HOME, {OTHER: T0}
        monkeypatch.setattr(sw, "_rows", lambda: {"net": self.row} if self.row else {})
        monkeypatch.setattr(sw, "_here", lambda: (self.here, self.here, dict(self.heard)))
        monkeypatch.setattr(sw, "answers", self._answers)
        self.watch, self.now = sw.ServiceWatch(), T0

    def _answers(self, url):
        return self.line and (self.up or "control" in url)

    def look(self, times=1):
        for _ in range(times):
            self.now += 60
            self.watch.tick(self.now)

    @staticmethod
    def rings():
        connection = sqlite3.connect(web_push.DB_PATH)
        try:
            return [r[0].split("\n")[0] for r in connection.execute(
                "SELECT detail FROM web_push_attention_events ORDER BY created_at, rowid")]
        finally:
            connection.close()


@pytest.fixture
def world(transport, monkeypatch):  # noqa: F811
    _enroll()
    return _World(monkeypatch)


DOWN, BACK = "The network doesn't answer", "The network answers again"


def test_one_outage_is_one_ring_and_one_all_clear(world):
    world.look(3)
    assert world.rings() == []
    world.up = False
    world.look()
    assert world.rings() == []          # one missed answer is not an outage
    world.look(20)
    assert world.rings() == [DOWN]
    world.up = True
    world.look(5)
    assert world.rings() == [DOWN, BACK]
    world.up = False
    world.look(3)
    assert world.rings() == [DOWN, BACK, DOWN]      # the next one rings again


def test_the_phone_reads_what_where_and_since_when(world):
    world.up = False
    world.look(2)
    payload = json.loads(web_push._payload_for(web_push._claim_due()))
    assert payload["title"] == DOWN
    assert payload["body"] == "For about 1 minute now, seen from machine-home, whose own line works."


def _reporting(monkeypatch, state):
    """The relay as two rows see it: is it there, and what does it report?"""
    there = dict(ROW)
    room = {**ROW, "says": "The network is running out of room",
            "urls": ["https://service.example/healthz/room"]}
    monkeypatch.setattr(sw, "_rows", lambda: {"net": there, "room": room})
    monkeypatch.setattr(sw, "answers", lambda url: state["up"] or "control" in url)
    monkeypatch.setattr(sw, "reports", lambda url: (not state["low"]) if state["up"] else None)


def test_a_relay_that_is_off_never_rings_as_running_out_of_room(world, monkeypatch):
    state = {"up": True, "low": False}
    _reporting(monkeypatch, state)
    world.look(2)
    state["up"] = False
    world.look(10)
    assert world.rings() == [DOWN]
    state["up"] = True
    world.look(3)
    assert world.rings() == [DOWN, BACK]            # and no "is fine again"


def test_a_relay_that_reports_low_room_rings_with_that_sentence_once(world, monkeypatch):
    state = {"up": True, "low": True}
    _reporting(monkeypatch, state)
    world.look(5)
    assert world.rings() == ["The network is running out of room"]
    state["up"] = False                             # it goes off meanwhile
    world.look(3)
    state.update(up=True, low=False)
    world.look(3)
    assert sorted(world.rings()) == sorted([
        "The network is running out of room", DOWN, BACK, "The network is fine again"])


@pytest.mark.parametrize("status, body, means", [
    (200, b'{"ok": true}', True), (503, b'{"ok": false}', False),
    (503, b"<html>upstream is away</html>", None), (503, b'{"error": "x"}', None), (502, b"", None),
])
def test_only_the_services_own_not_ok_is_a_report(status, body, means):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    assert sw.reports(url) is means
    server.shutdown()
    server.server_close()
    assert sw.reports(url) is None


def test_a_dead_line_of_our_own_never_rings_and_does_not_end_an_outage(world):
    world.up = world.line = False
    world.look(10)
    assert world.rings() == []
    world.line = True
    world.look(2)
    assert world.rings() == [DOWN]
    world.line = False
    world.look(5)
    world.line = world.up = True
    world.look(2)
    assert world.rings() == [DOWN, BACK]


def test_the_other_machine_stays_silent_while_the_ringing_one_is_there(world):
    world.here, world.heard = OTHER, {HOME: T0}
    world.up = False
    world.look(30)
    assert world.rings() == []


def test_the_other_machine_rings_when_the_ringing_one_was_already_away(world):
    world.here, world.heard = OTHER, {HOME: T0 - sw.AWAY_S}
    world.up = False
    world.look(3)
    world.up = True
    world.look(2)
    assert world.rings() == [DOWN, BACK]


def test_a_restarted_dashboard_goes_on_with_the_same_outage(world):
    world.up = False
    world.look(3)
    world.watch = sw.ServiceWatch()
    world.look(3)
    assert world.rings() == [DOWN]
    world.watch, world.up = sw.ServiceWatch(), True
    world.look(2)
    assert world.rings() == [DOWN, BACK]
    world.watch = sw.ServiceWatch()
    world.look(3)
    assert world.rings() == [DOWN, BACK]


def test_a_ring_that_could_not_be_stored_is_tried_again(world, monkeypatch):
    real, world.up = web_push.register_service_watch_sync, False
    monkeypatch.setattr(web_push, "register_service_watch_sync", lambda *a, **k: 0)
    world.look(4)
    assert world.rings() == []
    monkeypatch.setattr(web_push, "register_service_watch_sync", real)
    world.look()
    assert world.rings() == [DOWN]


def test_a_looks_result_says_when_to_look_sooner(world):
    assert world.watch.tick(T0 + 60) is False
    world.up = False
    assert world.watch.tick(T0 + 120) is True       # confirm the miss
    assert world.watch.tick(T0 + 140) is False
    world.up = True
    assert world.watch.tick(T0 + 200) is True       # confirm the answer
    # A ring within three minutes, slowest case: the poll, two timeouts for
    # each of the look and the recheck, and the pause between them.
    assert sw.POLL_S + sw.RECHECK_S + 4 * sw.TIMEOUT_S <= 180


def test_no_row_asks_nobody(world, monkeypatch):
    world.row = None
    monkeypatch.setattr(sw, "answers", lambda url: pytest.fail("asked " + url))
    world.look(3)


def test_an_outage_has_its_own_allowance(world):
    for n in range(web_push._BUDGET_LIMITS["system_health"]):
        web_push.register_fleet_sync_paused_sync(f"fleet-paused:x:{n}:unknown", "x")
        assert web_push._claim_due() is not None
    web_push.register_fleet_sync_paused_sync("fleet-paused:x:last:unknown", "x")
    assert web_push._claim_due() is None            # their allowance is used up
    world.up = False
    world.look(2)
    assert web_push._claim_due()["attention_class"] == "service_watch"


def test_a_real_server_that_is_switched_off(transport, monkeypatch):  # noqa: F811
    _enroll()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(503 if self.path == "/broken" else 200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    def serve(port=0):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    service, control = serve(), serve()
    port = service.server_address[1]
    assert sw.answers(f"http://127.0.0.1:{port}/ok")
    assert not sw.answers(f"http://127.0.0.1:{port}/broken")
    row = {**ROW, "urls": [f"http://127.0.0.1:{port}/"],
           "controls": [f"http://127.0.0.1:{control.server_address[1]}/"]}
    monkeypatch.setattr(sw, "_rows", lambda: {"net": row})
    monkeypatch.setattr(sw, "_here", lambda: (HOME, "Home", {}))
    watch = sw.ServiceWatch()
    watch.tick()
    service.shutdown()
    service.server_close()
    watch.tick(), watch.tick()
    assert _World.rings() == [DOWN]
    service = serve(port)
    watch.tick(), watch.tick()
    assert _World.rings() == [DOWN, BACK]
    for server in (service, control):
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("change", [
    {"label": ""}, {"says": ""}, {"says": "a\nb"}, {"rings_from": None}, {"urls": []}, {"controls": []},
    {"urls": ["ftp://x.example/"]}, {"urls": ["https://user:pw@x.example/"]},
    {"controls": ["https://service.example/other"]}, {"enabled": "yes"},
])
def test_the_row_is_checked(change):
    ServiceWatchV1.validate(ROW)
    with pytest.raises(SchemaValidationError):
        ServiceWatchV1.validate({**ROW, **change})
