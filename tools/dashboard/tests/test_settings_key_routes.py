"""A Settings key may hold any character, and every single-key read reaches it.

``graph set read autonomy.capability.impl autonomy/browser`` answered "no
member matches" for a row that existed. The client sent the key as a path
segment, percent-encoded (``autonomy%2Fbrowser``); uvicorn and the session
relay both hand the router a DECODED path, so the key arrived as two segments,
``{set_id}/{key}`` matched nothing, and the router's bare 404 was read as "no
such row". Every capability implementation key has a ``/``.

The fix moves the key out of the path: ``/api/graph/settings-key/{set_id}``
(and ``/chain``, ``/check``) take it as the ``key`` query parameter, decoded
once and never routed. The key-in-path routes stay for clients that predate
them, widened to ``{key:path}``.

These tests drive the real route table with the decoded path a server hands
the router, which is the condition that broke.
"""
from __future__ import annotations

import io
import json
import urllib.error
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from tools.dashboard.tests.test_remote_api_authority import OPERATOR, Principal

SET = "autonomy.capability.impl"

# Keys chosen to break any scheme that infers where a key ends: separators,
# escapes, URL syntax, non-ASCII, and the names of the routes' own actions.
KEYS = [
    "autonomy/browser",
    "a/b/c",
    "already%2Fencoded",
    "100%",
    "what?x=1",
    "frag#1",
    "two words",
    "plus+sign",
    "ünïcødé/ключ",
    "chain",
    "check",
    "contested",
    "migrate",
    "x/chain",
    "x/check",
    "trailing/",
]


@pytest.fixture
def client(monkeypatch):
    from tools.dashboard import server, unlock_routes
    from tools.graph import ops as graph_ops
    from tools.graph import settings_ops

    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    seen = []

    def read_set(set_id, *, key_equals=None, **_k):
        seen.append(("read", set_id, key_equals))
        row = {"id": "r", "set_id": set_id, "key": key_equals, "payload": {"k": key_equals}}
        return SimpleNamespace(
            as_payload=lambda: {"members": [row]},
            members=[SimpleNamespace(key=key_equals, to_dict=lambda: row)],
        )

    def chain_setting(set_id, key, **_k):
        seen.append(("chain", set_id, key))
        return {"set_id": set_id, "key": key, "layers": []}

    def inspect_setting(set_id, key, **_k):
        seen.append(("check", set_id, key))
        return [], []

    def contested_keys(set_id, **_k):
        seen.append(("contested", set_id, None))
        return []

    monkeypatch.setattr(graph_ops, "read_set", read_set)
    monkeypatch.setattr(graph_ops, "chain_setting", chain_setting)
    monkeypatch.setattr(settings_ops, "inspect_setting", inspect_setting)
    monkeypatch.setattr(settings_ops, "contested_keys", contested_keys)
    routes = [r for r in server.routes
              if getattr(r, "path", "").startswith(("/api/graph/settings/",
                                                    "/api/graph/settings-key/"))]
    app = Starlette(routes=routes, middleware=[Middleware(Principal)])
    Principal.principal = OPERATOR
    with TestClient(app) as c:
        c.seen = seen
        yield c
    Principal.principal = None


@pytest.mark.parametrize("key", KEYS)
def test_settings_key_routes_receive_any_key_whole(client, key):
    member = client.get(f"/api/graph/settings-key/{SET}", params={"key": key})
    assert member.status_code == 200, member.text
    assert member.json()["key"] == key

    chain = client.get(f"/api/graph/settings-key/{SET}/chain", params={"key": key})
    assert chain.status_code == 200, chain.text
    assert chain.json()["key"] == key

    check = client.get(f"/api/graph/settings-key/{SET}/check", params={"key": key})
    assert check.status_code == 200, check.text

    assert client.seen == [("read", SET, key), ("chain", SET, key), ("check", SET, key)]


def test_settings_key_route_keeps_its_revision_parameters(client):
    reply = client.get(f"/api/graph/settings-key/{SET}",
                       params={"key": "autonomy/browser", "target_revision": "x"})
    assert reply.status_code == 400 and "target_revision" in reply.text


@pytest.mark.parametrize("suffix", ["", "/chain", "/check"])
def test_settings_key_route_without_a_key_is_a_bad_request(client, suffix):
    for params in ({}, {"key": ""}):
        reply = client.get(f"/api/graph/settings-key/{SET}{suffix}", params=params)
        assert reply.status_code == 400
        assert reply.json() == {"error": "missing key"}
    assert client.seen == []


def test_legacy_key_in_path_route_reads_a_key_with_a_slash(client):
    """An older client sends autonomy%2Fbrowser in the path. The router sees
    the decoded ``autonomy/browser``; ``{key:path}`` keeps it whole."""
    for path in (f"/api/graph/settings/{SET}/autonomy%2Fbrowser",
                 f"/api/graph/settings/{SET}/autonomy/browser"):
        reply = client.get(path)
        assert reply.status_code == 200, (path, reply.text)
        assert reply.json()["key"] == "autonomy/browser"
    chain = client.get(f"/api/graph/settings/{SET}/autonomy%2Fbrowser/chain")
    assert chain.status_code == 200 and chain.json()["key"] == "autonomy/browser"


def test_legacy_routes_still_route_their_fixed_names(client):
    assert client.get(f"/api/graph/settings/{SET}/contested").json() == {
        "set_id": SET, "contested": []}
    assert client.seen == [("contested", SET, None)]


# ── the client ──────────────────────────────────────────────


def _http_error(url, status, body: bytes, content_type: str):
    return urllib.error.HTTPError(
        url, status, "err", {"Content-Type": content_type}, io.BytesIO(body))


class _Reply:
    def __init__(self, data):
        self._data = json.dumps(data).encode()

    def read(self):
        return self._data


@pytest.fixture
def urls(monkeypatch):
    """Record every URL the client opens; ``answer`` decides each reply."""
    import urllib.request

    class _Opened(list):
        pass

    opened = _Opened()
    state = {"answer": None}

    def urlopen(req, timeout=None, context=None):
        opened.append(req.full_url)
        return state["answer"](req.full_url)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.delenv("CROSSTALK_TOKEN", raising=False)
    opened.state = state
    return opened


def _member(key):
    return {"id": "r", "set_id": SET, "stored_revision": 1, "key": key,
            "state": "raw", "payload": {"name": key}}


def test_client_sends_the_key_as_a_query_parameter(urls):
    from tools.graph.client import HttpClient

    urls.state["answer"] = lambda url: _Reply(_member("autonomy/browser"))
    got = HttpClient("http://dash").read_set_member(SET, "autonomy/browser", org="autonomy")
    assert got.key == "autonomy/browser"
    assert urls == [f"http://dash/api/graph/settings-key/{SET}?key=autonomy%2Fbrowser"]


def test_client_falls_back_to_the_path_form_on_an_older_dashboard(urls):
    """An older dashboard has no settings-key route: its router answers a
    plain-text 404, and only that sends the client to the key-in-path form."""
    from tools.graph.client import HttpClient

    def answer(url):
        if "/settings-key/" in url:
            raise _http_error(url, 404, b"Not Found", "text/plain")
        return _Reply(_member("browser"))

    urls.state["answer"] = answer
    got = HttpClient("http://dash").read_set_member(SET, "browser", org="autonomy")
    assert got.key == "browser"
    assert urls == [f"http://dash/api/graph/settings-key/{SET}?key=browser",
                    f"http://dash/api/graph/settings/{SET}/browser"]


def test_client_takes_a_handlers_not_found_as_absent_without_retrying(urls):
    from tools.graph.client import HttpClient

    def answer(url):
        raise _http_error(url, 404, b'{"error": "not found"}', "application/json")

    urls.state["answer"] = answer
    c = HttpClient("http://dash")
    assert c.read_set_member(SET, "autonomy/nope", org="autonomy") is None
    assert c.chain_setting(SET, "autonomy/nope", org="autonomy") is None
    assert urls == [f"http://dash/api/graph/settings-key/{SET}?key=autonomy%2Fnope",
                    f"http://dash/api/graph/settings-key/{SET}/chain?key=autonomy%2Fnope"]


def test_client_check_uses_the_query_form(urls):
    from tools.graph.client import HttpClient

    urls.state["answer"] = lambda url: _Reply({"findings": [], "satisfied": []})
    assert HttpClient("http://dash").inspect_setting(SET, "a/b", org="autonomy") == ([], [])
    assert urls == [f"http://dash/api/graph/settings-key/{SET}/check?key=a%2Fb"]
