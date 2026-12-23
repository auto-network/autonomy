"""A sign-in counts only from the dashboard's own address, name and port; every
way a person or a client of ours reaches the dashboard goes on."""

from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tools.dashboard import api_auth

HOME = "home.maya.example"


async def _who(request):
    return JSONResponse({"kind": api_auth.principal_from_request(request).kind.value})


async def _live(websocket):
    await websocket.accept()
    await websocket.send_text("open")
    await websocket.close()


def _bearer(request):
    if request.headers.get("authorization") == "Bearer session":
        return ("agent", "org"), None
    return None, None


@pytest.fixture
def client():
    return TestClient(Starlette(
        routes=[Route("/api/thing", _who, methods=["GET", "POST", "PUT", "DELETE"]),
                Route("/page", _who, methods=["GET", "POST"]), WebSocketRoute("/ws/live", _live)],
        middleware=[Middleware(api_auth.ApiIdentityMiddleware, authenticate_bearer=_bearer,
                               verify_cookie=lambda t: {"sid": "1"} if t == "good" else None,
                               cookie_name="signed_in")]), base_url=f"https://{HOME}")


def _headers(site=None, origin=None, host=HOME, forwarded=None, mode=None):
    pairs = {"cookie": "signed_in=good", "host": host, "sec-fetch-site": site, "origin": origin,
             "x-forwarded-host": forwarded, "sec-fetch-mode": mode}
    return {name: value for name, value in pairs.items() if value is not None}


OWN = {
    "the public address": _headers("same-origin", f"https://{HOME}"),
    "an older browser": _headers(None, f"https://{HOME}"),
    "this computer only": _headers("same-origin", "http://localhost:8080", "localhost:8080"),
    "this computer, older browser": _headers(None, "http://localhost:8080", "localhost:8080"),
    "a Tailnet name": _headers("same-origin", "https://box.tail1.ts.net", "box.tail1.ts.net"),
    "a Tailnet name, older browser": _headers(None, "https://box.tail1.ts.net", "box.tail1.ts.net:443"),
    "a gateway that asks under another name": _headers(
        "same-origin", f"https://{HOME}", "dashboard:8080", HOME),
    "that gateway, older browser": _headers(None, f"https://{HOME}", "dashboard:8080", HOME),
    "an organization's own domain": _headers("same-origin", "https://desk.club.example", "desk.club.example"),
    "a proxy of one's own on another port": _headers(None, f"https://{HOME}:9443", f"{HOME}:9443"),
    "the app on the home screen": _headers("same-origin", f"https://{HOME}", mode="cors"),
    "graph session-auth, a client that is no browser": _headers(),
}
ELSEWHERE = {
    "another name under the same domain": _headers("same-site", "https://page.other.example"),
    "a page of one's own beside it": _headers("same-site", "https://page.maya.example"),
    "another domain": _headers("cross-site", "https://elsewhere.test"),
    "older browser, another name": _headers(None, "https://page.maya.example"),
    "older browser, another port": _headers(None, f"https://{HOME}:8443"),
    "older browser, a longer name": _headers(None, f"https://{HOME}.elsewhere.test"),
    "a page without an address": _headers(None, "null"),
    "what the browser says comes before Origin": _headers("same-site", f"https://{HOME}"),
}


@pytest.mark.parametrize("way", OWN)
def test_every_way_in_goes_on(client, way):
    for method in ("POST", "PUT", "DELETE", "GET"):
        answer = client.request(method, "/api/thing", headers=OWN[way])
        assert (answer.status_code, answer.json()) == (200, {"kind": "operator_cookie"})
    assert client.post("/page", headers=OWN[way]).status_code == 200
    with client.websocket_connect("/ws/live", headers=OWN[way]) as live:
        assert live.receive_text() == "open"


@pytest.mark.parametrize("way", ELSEWHERE)
def test_a_sign_in_does_not_count_from_elsewhere(client, way):
    for method, path in (("POST", "/api/thing"), ("PUT", "/api/thing"), ("DELETE", "/api/thing"),
                         ("GET", "/api/thing"), ("POST", "/page")):
        answer = client.request(method, path, headers=ELSEWHERE[way])
        assert answer.status_code == 403 and "own address" in answer.json()["error"], (method, path)
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/ws/live", headers=ELSEWHERE[way]):
            pass
    assert closed.value.code == 4403


@pytest.mark.parametrize("path", ["/page", "/api/thing"])
def test_a_link_from_anywhere_opens_a_page_or_a_file(client, path):
    answer = client.get(path, headers=_headers("cross-site", mode="navigate"))
    assert answer.status_code == 200


def test_a_session_and_nobody_signed_in_are_as_before(client):
    elsewhere = {**ELSEWHERE["another domain"], "authorization": "Bearer session"}
    assert client.post("/api/thing", headers=elsewhere).json() == {"kind": "org_session"}
    elsewhere = {**ELSEWHERE["another domain"], "cookie": "signed_in=stale"}
    assert client.post("/api/thing", headers=elsewhere).json() == {"kind": "compatibility"}
    with client.websocket_connect("/ws/live", headers=elsewhere) as live:
        assert live.receive_text() == "open"


def test_what_changes_something_lies_under_api():
    """The API's own checks know who is signed in only there, so a route that
    changes something belongs there too."""
    from tools.dashboard import server

    outside = [(route.path, sorted(route.methods or ())) for route in server.app.routes
               if isinstance(route, Route) and not route.path.startswith("/api/")
               and set(route.methods or ()) - {"GET", "HEAD", "OPTIONS"}]
    assert outside == []
