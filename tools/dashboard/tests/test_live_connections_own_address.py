"""The whole dashboard, not a small copy of it: its live connections open for a
page of its own address and are refused to every other one, also when the
browser sends the person's sign-in along (neighbours under one domain).
test_own_address.py holds the rule itself."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tools.dashboard import unlock_routes, voice_transport
from tools.dashboard import server
from tools.dashboard.plugins.browser import viewer
from tools.dashboard.plugins.browser.entrypoints import api as browser_api

HOME = "home.maya12.serve.example"
OWN = {"sec-fetch-site": "same-origin", "origin": f"https://{HOME}"}
FOREIGN = {
    "a neighbour": {"sec-fetch-site": "same-site", "origin": "https://shop.robin12.serve.example"},
    "a neighbour, older browser": {"origin": "https://shop.robin12.serve.example"},
    "another page of the person's own": {"sec-fetch-site": "same-site", "origin": "https://blog.maya12.serve.example"},
}


@pytest.fixture
def client(monkeypatch):
    """Signed in; no part of the dashboard is started."""
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    cookie = f"{unlock_routes.SESSION_COOKIE}={unlock_routes.mint_session_token('password')}"
    return TestClient(server.app, base_url=f"https://{HOME}", headers={"cookie": cookie, "host": HOME})


@pytest.fixture
def reached(monkeypatch):
    """What got past every door, by name."""
    names = []

    async def voice(websocket, **_kw):
        names.append("voice")
        await websocket.accept()
        await websocket.close(code=1000)

    monkeypatch.setattr(voice_transport, "serve_voice", voice)
    monkeypatch.setattr(viewer, "find_lease", lambda lease: names.append("browser"))    # no such browser
    return names


LIVE = {"voice": "/ws/voice?bind=somebody", "browser": "/ws/browser/lease-1/view?viewer=abcdef0123456789"}


def _open(client, path, headers):
    """The code it was closed with."""
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(path, headers=headers) as live:
            live.receive_text()
    return closed.value.code


@pytest.mark.parametrize("which", LIVE)
def test_a_live_connection_opens_for_the_dashboards_own_page(client, reached, which):
    assert _open(client, LIVE[which], OWN) == {"voice": 1000, "browser": 4404}[which]
    assert reached == [which]


@pytest.mark.parametrize("foreign", FOREIGN)
@pytest.mark.parametrize("which", LIVE)
def test_no_other_page_gets_one_with_the_persons_sign_in(client, reached, which, foreign):
    assert _open(client, LIVE[which], FOREIGN[foreign]) == 4403
    assert reached == []


def test_without_a_sign_in_there_is_none(monkeypatch, client, reached):
    client.headers.pop("cookie")
    for path in LIVE.values():
        assert _open(client, path, OWN) == 4401
    assert reached == []


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/api/terminal/no-such-session/stream", None),
    ("POST", "/api/terminal/no-such-session/input", {"id": "a", "data": "bHM="}),
])
def test_the_terminal_answers_its_own_page_alone(client, method, path, body):
    for headers in FOREIGN.values():
        refused = client.request(method, path, headers=headers, json=body)
        assert refused.status_code == 403 and "own address" in refused.json()["error"]
    # Its own page gets as far as the session, which isn't there.
    assert client.request(method, path, headers=OWN, json=body).status_code == 404


def test_the_shared_browser_has_a_lock_of_its_own():
    """Also were the rule in front of it gone."""
    class Socket:
        headers = {"origin": "https://shop.robin12.serve.example", "host": HOME}
        closed = None

        async def close(self, code):
            self.closed = code

    import asyncio
    socket = Socket()
    asyncio.run(browser_api.ws_view(socket))
    assert socket.closed == 4403
