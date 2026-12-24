"""Of several cookies of one name the one this dashboard made counts."""

from __future__ import annotations

import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tools.dashboard import api_auth, cookies, unlock_routes

NAME = unlock_routes.SESSION_COOKIE
OTHERS = ["", "x", "a.b", "a.b.c", '"', "é", "=" * 9, "Zm9v." + "A" * 43]
HOST = "dashboard.robin.serve.auto.network"


def _line(*values):
    return "; ".join(f"{NAME}={value}" for value in values)


def _headers(*lines):
    return Headers(raw=[(b"cookie", line.encode("latin-1", "replace")) for line in lines])


@pytest.fixture
def mine(monkeypatch):
    """A sign-in of this dashboard, with the store saying it goes on."""
    monkeypatch.setattr(unlock_routes, "_session_secret", lambda: b"k" * 32)
    ended: set = set()
    monkeypatch.setattr(unlock_routes.identity_sessions, "check_active",
                        lambda *, sid, **_kw: sid not in ended)
    monkeypatch.setattr(unlock_routes.identity_sessions, "record_session",
                        lambda **_kw: None, raising=False)

    def token(sid="mine"):
        import base64
        import hashlib
        import hmac
        import json

        def b64(raw):
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
        now = int(time.time())
        body = b64(json.dumps({"v": 1, "sid": sid, "method": "password",
                               "iat": now, "exp": now + 3600}).encode())
        return body + "." + b64(hmac.new(b"k" * 32, body.encode(), hashlib.sha256).digest())
    return SimpleNamespace(token=token, ended=ended)


@pytest.mark.parametrize("where", ["before", "after", "both sides", "another line"])
def test_the_own_one_counts_wherever_it_stands(mine, where):
    own = mine.token()
    lines = {"before": [_line(own, *OTHERS)], "after": [_line(*OTHERS, own)],
             "both sides": [_line(*OTHERS, own, *OTHERS)],
             "another line": [_line(*OTHERS), _line(own)]}[where]
    request = SimpleNamespace(headers=_headers(*lines))
    assert unlock_routes.session_from_request(request)["sid"] == "mine"


def test_others_alone_sign_nobody_in(mine):
    assert unlock_routes.session_from_request(SimpleNamespace(headers=_headers(_line(*OTHERS)))) is None
    assert unlock_routes.session_from_request(SimpleNamespace(headers=_headers())) is None


def test_of_two_of_ours_the_newer_counts_unless_it_was_ended(mine):
    line = _line(mine.token("older"), "x", mine.token("newer"), "x")
    request = SimpleNamespace(headers=_headers(line))
    assert unlock_routes.session_from_request(request)["sid"] == "newer"
    mine.ended.add("newer")
    assert unlock_routes.session_from_request(request)["sid"] == "older"


def test_as_many_as_a_browser_keeps_do_not_push_the_own_one_out(mine):
    line = _line(*["x"] * (cookies.AT_MOST - 1), mine.token())
    assert unlock_routes.session_from_request(SimpleNamespace(headers=_headers(line)))["sid"] == "mine"
    assert len(cookies.values(_headers(_line(*["x"] * 5000)), NAME)) == cookies.AT_MOST


def test_a_name_that_only_begins_like_ours_is_another(mine):
    headers = _headers(f"{NAME}x=1; x{NAME}=2; other={NAME}; {NAME}")
    assert cookies.values(headers, NAME) == []


@pytest.fixture
def app(mine, monkeypatch):
    """The two doors as the dashboard stands behind them: who asks, and the
    main door for pages and sockets."""
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    from tools.dashboard import unfinished_setup
    monkeypatch.setattr(unfinished_setup, "unfinished", lambda: False)

    async def who(request):
        return JSONResponse({"kind": api_auth.principal_from_request(request).kind.value})

    async def page(_request):
        return Response("the page")

    async def socket(websocket):
        await websocket.accept()
        await websocket.send_json({"sid": unlock_routes.socket_sid(websocket)})
        await websocket.close()

    return api_auth.ApiIdentityMiddleware(
        unlock_routes.HumanGateMiddleware(Starlette(routes=[
            Route("/api/who", who, methods=["GET", "POST"]), Route("/sessions", page),
            WebSocketRoute("/ws/terminal", socket)])),
        authenticate_bearer=lambda *_a, **_k: (None, None),
        verify_cookie=unlock_routes.verify_session_token, cookie_name=NAME)


@pytest.mark.parametrize("where", ["before", "after"])
def test_a_page_a_call_and_a_socket_know_the_person(mine, app, where):
    others = OTHERS[:5]
    line = _line(*others, mine.token()) if where == "before" else _line(mine.token(), *others)
    headers = {"cookie": line, "sec-fetch-site": "same-origin"}
    client = TestClient(app, follow_redirects=False)
    assert client.get("/sessions", headers=headers).text == "the page"
    assert client.get("/api/who", headers=headers).json()["kind"] == "operator_cookie"
    with client.websocket_connect("/ws/terminal", headers=headers) as ws:
        assert ws.receive_json() == {"sid": "mine"}
    # A change sent from another address is refused as before.
    elsewhere = {**headers, "sec-fetch-site": "same-site"}
    assert client.post("/api/who", headers=elsewhere).status_code == 403


def test_with_others_alone_the_main_door_stays_shut(app):
    headers = {"cookie": _line(*OTHERS[:5]), "sec-fetch-site": "same-origin"}
    client = TestClient(app, follow_redirects=False)
    assert client.get("/sessions", headers=headers).headers["location"].startswith("/unlock")
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/terminal", headers=headers):
            pass


def test_nobody_looks_our_cookies_up_another_way():
    """One value by its name is the wrong question, wherever it is asked."""
    root = Path(cookies.__file__).parent
    another = re.compile(r"cookies(\.get\(|\[)\s*(unlock_routes\.|first_setup\.|self\.)?"
                         r"(SESSION_COOKIE|COOKIE\b|cookie_name)|_cookie_from_scope")
    found = [f"{path.relative_to(root)}: {line.strip()}" for path in root.rglob("*.py")
             if "/tests/" not in str(path) for line in path.read_text().splitlines()
             if another.search(line)]
    assert found == []


@pytest.mark.parametrize("host, domains", [
    (HOST, [None, "robin.serve.auto.network", "serve.auto.network", "auto.network"]),
    (HOST + ":443", [None, "robin.serve.auto.network", "serve.auto.network", "auto.network"]),
    ("localhost:8080", [None]), ("127.0.0.1:80", [None]), ("[::1]:80", [None]), (None, [None]),
])
def test_signing_out_clears_the_ones_set_for_a_domain_above(host, domains):
    response = Response()
    cookies.forget(response, host, NAME)
    said = [value.decode().lower() for key, value in response.raw_headers if key == b"set-cookie"]
    assert all(line.startswith(f'{NAME}="";') and "max-age=0" in line for line in said)
    assert [next((part.split("=")[1] for part in line.split("; ") if part.startswith("domain=")), None)
            for line in said] == domains
