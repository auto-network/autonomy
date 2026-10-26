"""Response capture and same-origin GET requests (observe.py, and its wiring
in the lease agent with stand-in Playwright objects; the browser itself is
proven on the node)."""

import json

import pytest

from tools.browser_broker import lease_agent, observe
from tools.browser_broker.lease_agent import BadRequest, validate_command

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlc2lnbmF0dXJl"


# ── pure checks ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", [
    "/api/auth/session", "/backend-api/oauth2/x", "/login", "/u/signin/x",
    "/v1/token", "/a/session_token", "/webauthn/x",
])
def test_sign_in_and_session_paths_are_excluded(path):
    assert observe.excluded_path(path)


@pytest.mark.parametrize("path", [
    "/backend-api/conversations", "/backend-api/gizmos/g-p-1/conversations",
    "/backend-api/conversations/search", "/billing/statements",
])
def test_ordinary_api_paths_are_not_excluded(path):
    assert not observe.excluded_path(path)


def test_https_origin_is_the_browsers_form():
    assert observe.https_origin("https://chatgpt.com/backend-api/x?y=1") == "https://chatgpt.com"
    assert observe.https_origin("https://chatgpt.com:443/x") == "https://chatgpt.com"
    assert observe.https_origin("https://a.example:8443/x") == "https://a.example:8443"
    for url in ("http://chatgpt.com/", "https://u:p@chatgpt.com/", "https://a\\b.example/",
                "file:///etc/passwd", "about:blank"):
        assert observe.https_origin(url) is None


def test_credential_like_values_are_reported_by_path_and_ids_are_not():
    body = json.dumps({
        "items": [{"id": "6892c663-fe84-8191-bbf8-4a66dc7c3642", "title": "x",
                   "token_count": 412}],
        "cursor": "Y3Vyc29yOjQwOjEyMzQ1Njc4OTAxMjM0NTY=", "offset": 20, "total": 63,
        "next_page_token": "abcdefghijklmnopqrstuvwxyz",
        "user": {"accessToken": "sk-abcdefghijklmnopqrstuvwxyz"},
        "embedded": "Bearer " + JWT,
    }).encode()
    assert observe.withheld_paths(body) == ["$.user.accessToken", "$.embedded"]


def test_a_clean_listing_is_kept_whole():
    body = json.dumps({"items": [{"id": "abc", "title": "Password reset help"}],
                       "total": 1, "limit": 20, "offset": 0}).encode()
    assert observe.withheld_paths(body) == []


def test_non_json_bodies_are_withheld_only_for_a_token():
    assert observe.withheld_paths(b"<html>hello</html>") == []
    assert observe.withheld_paths(f"window.__t='{JWT}'".encode()) == ["$"]


def test_request_headers_drop_what_the_browser_sets_and_keep_the_apps():
    kept = observe.request_headers({
        "Authorization": "Bearer x", "OAI-Device-Id": "d", "Accept": "*/*",
        "Content-Type": "application/json", "Cookie": "a=b", "User-Agent": "UA",
        "Referer": "https://chatgpt.com/", "sec-ch-ua": "x", "Sec-Fetch-Site": "same-origin",
        ":authority": "chatgpt.com", "Accept-Encoding": "gzip", "Origin": "https://chatgpt.com",
        "Proxy-Authorization": "p",
    })
    assert kept == {"authorization": "Bearer x", "oai-device-id": "d", "accept": "*/*",
                    "content-type": "application/json"}


def test_build_url_keeps_key_order_and_drops_nulls():
    url = observe.build_url("https://chatgpt.com", "/backend-api/conversations",
                            {"offset": 20, "limit": 28, "order": "updated",
                             "is_archived": False, "cursor": None, "q": "a b/c"})
    assert url == ("https://chatgpt.com/backend-api/conversations"
                   "?offset=20&limit=28&order=updated&is_archived=false&q=a%20b%2Fc")
    assert observe.build_url("https://a.example", "/x", {}) == "https://a.example/x"


# ── command validation ───────────────────────────────────────────────────


def test_capture_and_request_commands_parse():
    op, args = validate_command({"op": "capture", "args": {"action": "start",
                                                           "prefix": "/backend-api/"}})
    assert (op, args["prefix"], args["methods"]) == ("capture", "/backend-api/", ["GET"])
    assert validate_command({"op": "capture", "args": {"action": "list", "capture": "c1",
                                                       "since": 5}})[1]["since"] == 5
    args = validate_command({"op": "request", "args": {
        "capture": "c1", "path": "/backend-api/gizmos/g-p-1/conversations",
        "query": {"cursor": "abc", "limit": 50}}})[1]
    assert args["query"] == {"cursor": "abc", "limit": 50} and args["timeout_ms"] > 0


@pytest.mark.parametrize("body", [
    {"op": "capture", "args": {}},
    {"op": "capture", "args": {"action": "start"}},
    {"op": "capture", "args": {"action": "start", "prefix": "backend-api"}},
    {"op": "capture", "args": {"action": "start", "prefix": "/api/auth/"}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a/../auth"}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a?x=1"}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a", "methods": ["DELETE"]}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a", "methods": []}},
    {"op": "capture", "args": {"action": "list"}},
    {"op": "capture", "args": {"action": "list", "capture": "../c1"}},
    {"op": "capture", "args": {"action": "list", "capture": "c1", "since": -1}},
    {"op": "capture", "args": {"action": "stop", "capture": "c1", "since": 1}},
    {"op": "request", "args": {"path": "/a"}},
    {"op": "request", "args": {"capture": "c1", "path": "https://evil.example/a"}},
    {"op": "request", "args": {"capture": "c1", "path": "/api/auth/session"}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "method": "POST"}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "body": "{}"}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "headers": {"x": "y"}}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "query": {"access_token": "x"}}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "query": {"x": [1]}}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "query": {"x": 1.5}}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "query": []}},
])
def test_malformed_capture_and_request_commands_are_refused(body):
    with pytest.raises(BadRequest):
        validate_command(body)


# ── the agent's wiring, with stand-in Playwright objects ─────────────────


class _Request:
    def __init__(self, method="GET", headers=None):
        self.method = method
        self.headers = headers or {}


class _Response:
    def __init__(self, url, body=b"{}", status=200, method="GET", headers=None,
                 content_type="application/json"):
        self.url, self.status, self._body = url, status, body
        self.headers = {"content-type": content_type}
        self.request = _Request(method, headers)

    def body(self):
        return self._body


class _Waited:
    def __init__(self, page):
        self.page = page
        self.value = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if exc[0] is None:
            self.value = self.page.answer
        return False


class _Page:
    def __init__(self, url="https://chatgpt.com/g/g-p-1/project"):
        self.url = url
        self.evaluated = []
        self.answer = None
        self.main_frame = type("F", (), {"is_detached": lambda self: False})()

    def is_closed(self):
        return False

    def expect_response(self, predicate, timeout):
        assert predicate(self.answer)
        return _Waited(self)

    def evaluate(self, script, arg):
        self.evaluated.append((script, arg))
        return {"redirected": False, "status": self.answer.status}


def _agent(tmp_path):
    agent = lease_agent.LeaseAgent(profile_dir=tmp_path / "p", download_dir=tmp_path)
    page = _Page()
    agent.page = page
    return agent, page


APP_HEADERS = {"authorization": "Bearer secret-token-value", "oai-device-id": "dev",
               "cookie": "a=b", "referer": "https://chatgpt.com/g/g-p-1/project",
               "user-agent": "UA"}


def test_capture_records_the_pages_own_json_and_never_returns_headers(tmp_path):
    agent, page = _agent(tmp_path)
    started = agent._capture(page, {"action": "start", "prefix": "/backend-api/",
                                    "methods": ["GET"]})
    assert started["origin"] == "https://chatgpt.com"
    listing = json.dumps({"items": [{"id": "a"}], "cursor": "n1"}).encode()
    for response in (
        _Response("https://chatgpt.com/backend-api/gizmos/g-p-1/conversations?cursor=0",
                  listing, headers=APP_HEADERS),
        _Response("https://chatgpt.com/backend-api/x", b"<p>", content_type="text/html"),
        _Response("https://chatgpt.com/other/x", listing),
        _Response("https://chatgpt.com/api/auth/session", listing),
        _Response("https://cdn.example/backend-api/x", listing),
        _Response("https://chatgpt.com/backend-api/y?access_token=abc", listing),
        _Response("https://chatgpt.com/backend-api/batch", listing, method="POST"),
    ):
        agent._on_response(response)
    described = agent._capture(page, {"action": "list", "capture": "c1", "since": 0})
    assert [e["url"] for e in described["entries"]] == [
        "https://chatgpt.com/backend-api/gizmos/g-p-1/conversations?cursor=0"]
    entry = described["entries"][0]
    assert entry["complete"] and (tmp_path / entry["file"]).read_bytes() == listing
    assert described["headers_learned"] is True
    assert "secret-token-value" not in json.dumps(described)


def test_request_gets_from_the_page_with_the_apps_headers(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    agent._on_response(_Response("https://chatgpt.com/backend-api/gizmos/g-p-1/conversations",
                                 b'{"items":[],"cursor":"n1"}', headers=APP_HEADERS))
    page.answer = _Response(
        "https://chatgpt.com/backend-api/gizmos/g-p-1/conversations?cursor=n1&limit=50",
        b'{"items":[{"id":"b"}],"cursor":null}')
    result = agent._request(page, {"capture": "c1",
                                   "path": "/backend-api/gizmos/g-p-1/conversations",
                                   "query": {"cursor": "n1", "limit": 50}}, 5000)
    script, (url, headers, referrer) = page.evaluated[0]
    assert "fetch(url" in script and 'method: "GET"' in script and 'redirect: "manual"' in script
    assert url == page.answer.url
    assert headers == {"authorization": "Bearer secret-token-value", "oai-device-id": "dev"}
    assert referrer == "https://chatgpt.com/g/g-p-1/project"
    assert result["status"] == 200 and result["complete"]
    assert (tmp_path / result["file"]).read_bytes() == b'{"items":[{"id":"b"}],"cursor":null}'
    assert "secret-token-value" not in json.dumps(result)
    # The request's own response is not recorded as something the app loaded.
    agent._requesting = page.answer.url
    agent._on_response(page.answer)
    assert agent._pending == []


def test_request_refuses_before_headers_are_learned_or_off_its_prefix_or_origin(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    with pytest.raises(lease_agent.CommandError, match="no-headers-yet"):
        agent._request(page, {"capture": "c1", "path": "/backend-api/x", "query": {}}, 5000)
    agent._on_response(_Response("https://chatgpt.com/backend-api/x", headers=APP_HEADERS))
    with pytest.raises(lease_agent.CommandError, match="prefix"):
        agent._request(page, {"capture": "c1", "path": "/elsewhere/x", "query": {}}, 5000)
    page.url = "https://evil.example/"
    with pytest.raises(lease_agent.CommandError, match="not on https://chatgpt.com"):
        agent._request(page, {"capture": "c1", "path": "/backend-api/x", "query": {}}, 5000)
    assert page.evaluated == []


def test_a_body_with_a_credential_is_withheld_whole_with_its_paths(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    agent._on_response(_Response("https://chatgpt.com/backend-api/me",
                                 json.dumps({"id": "u1", "accessToken": JWT}).encode()))
    entry = agent._capture(page, {"action": "list", "capture": "c1", "since": 0})["entries"][0]
    assert entry["complete"] is False and entry["reason"] == "credential-like-values"
    assert entry["withheld"] == ["$.accessToken"] and "file" not in entry
    assert list(tmp_path.iterdir()) == []


def test_a_stopped_capture_records_nothing_more_and_lists_what_it_had(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    agent._on_response(_Response("https://chatgpt.com/backend-api/a"))
    assert agent._capture(page, {"action": "stop", "capture": "c1"})["total"] == 1
    agent._on_response(_Response("https://chatgpt.com/backend-api/b"))
    assert agent._capture(page, {"action": "list", "capture": "c1", "since": 0})["total"] == 1
    assert not agent._observing()
