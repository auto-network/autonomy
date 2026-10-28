"""Response capture and same-origin GET requests (observe.py, and its wiring
in the lease agent with stand-in Playwright objects; the browser itself is
proven on the node)."""

import json

import pytest

from tools.browser_broker import lease_agent, observe
from tools.browser_broker.lease_agent import BadRequest, validate_command

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlc2lnbmF0dXJl"


# ── pure checks ──────────────────────────────────────────────────────────


def test_prefixes_end_on_a_segment():
    assert observe.under("/api/conv/1", "/api/conv") and observe.under("/api/conv", "/api/conv/")
    assert not observe.under("/api/conversation_export", "/api/conv")


def test_https_origin_is_the_browsers_form():
    assert observe.https_origin("https://chatgpt.com/backend-api/x?y=1") == "https://chatgpt.com"
    assert observe.https_origin("https://chatgpt.com:443/x") == "https://chatgpt.com"
    assert observe.https_origin("https://a.example:8443/x") == "https://a.example:8443"
    for url in ("http://chatgpt.com/", "https://u:p@chatgpt.com/", "https://a\\b.example/",
                "file:///etc/passwd", "about:blank"):
        assert observe.https_origin(url) is None


def test_request_headers_drop_what_the_browser_sets_and_keep_the_apps():
    kept = observe.request_headers({
        "Authorization": "Bearer x", "OAI-Device-Id": "d", "Accept": "*/*",
        "Content-Type": "application/json", "Cookie": "a=b", "User-Agent": "UA",
        "Referer": "https://chatgpt.com/", "sec-ch-ua": "x", "Sec-Fetch-Site": "same-origin",
        ":authority": "chatgpt.com", "Accept-Encoding": "gzip", "Origin": "https://chatgpt.com",
        "Proxy-Authorization": "p", "If-None-Match": 'W/"1"', "Range": "bytes=0-",
        "traceparent": "00-1-2-01",
    })
    assert kept == {"authorization": "Bearer x", "oai-device-id": "d", "accept": "*/*"}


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
    {"op": "capture", "args": {"action": "start", "prefix": "/a/../auth"}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a?x=1"}},
    {"op": "capture", "args": {"action": "start", "prefix": "/api/x/%2e%2e/"}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a", "methods": ["DELETE"]}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a", "methods": []}},
    {"op": "capture", "args": {"action": "list"}},
    {"op": "capture", "args": {"action": "list", "capture": "../c1"}},
    {"op": "capture", "args": {"action": "list", "capture": "c1", "since": -1}},
    {"op": "capture", "args": {"action": "stop", "capture": "c1", "since": 1}},
    {"op": "request", "args": {"path": "/a"}},
    {"op": "request", "args": {"capture": "c1", "path": "https://evil.example/a"}},
    {"op": "request", "args": {"capture": "c1", "path": "/api/x/%2e%2e/%2e%2e/other"}},
    {"op": "request", "args": {"capture": "c1", "path": "/api/to%6Ben"}},
    {"op": "request", "args": {"capture": "c1", "path": "//evil.example/a"}},
    {"op": "request", "args": {"capture": "c1", "path": "/a/{b}"}},
    {"op": "request", "args": {"capture": "c1", "path": "/a/caf\u00e9"}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "body": "{}"}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "headers": {"x": "y"}}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "query": {"x": [1]}}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "query": {"x": 1.5}}},
    {"op": "request", "args": {"capture": "c1", "path": "/a", "query": []}},
])
def test_malformed_capture_and_request_commands_are_refused(body):
    with pytest.raises(BadRequest):
        validate_command(body)


# ── the agent's wiring, with stand-in Playwright objects ─────────────────


class _Response:
    def __init__(self, url, body, status, content_type, request):
        self.url, self.status, self._body = url, status, body
        self.headers = {"content-type": content_type}
        self.request = request

    def body(self):
        return self._body


class _Request:
    """A finished request as Playwright's requestfinished event gives it."""

    def __init__(self, url, body=b"{}", status=200, method="GET", headers=None,
                 content_type="application/json", wire=None):
        self.url, self.method, self.headers = url, method, headers or {}
        self._response = _Response(url, body, status, content_type, self)
        self._wire = len(body) if wire is None else wire

    def response(self):
        return self._response

    def sizes(self):
        return {"responseBodySize": self._wire}


class _Waited:
    def __init__(self, page):
        self.page = page
        self.value = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if exc[0] is None:
            self.value = self.page.answer.response()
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
        assert predicate(self.answer.response())
        return _Waited(self)

    def evaluate(self, script, arg):
        self.evaluated.append((script, arg))
        return {"redirected": False, "status": self.answer.response().status}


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
        _Request("https://chatgpt.com/backend-api/gizmos/g-p-1/conversations?cursor=0",
                 listing, headers=APP_HEADERS),
        _Request("https://chatgpt.com/backend-api/x", b"<p>", content_type="text/html"),
        _Request("https://chatgpt.com/other/x", listing),
        _Request("https://chatgpt.com/backend-apix/x", listing),
        _Request("https://cdn.example/backend-api/x", listing),
        _Request("https://chatgpt.com/backend-api/batch", listing, method="POST"),
        _Request("https://chatgpt.com/backend-api/huge", listing, wire=11 << 20),
    ):
        agent._on_finished(response)
    described = agent._capture(page, {"action": "list", "capture": "c1", "since": 0})
    assert [(e["url"], e["complete"]) for e in described["entries"]] == [
        ("https://chatgpt.com/backend-api/gizmos/g-p-1/conversations?cursor=0", True),
        ("https://chatgpt.com/backend-api/huge", False)]
    assert described["entries"][1]["reason"] == "too-large" and "file" not in described["entries"][1]
    entry = described["entries"][0]
    assert entry["complete"] and (tmp_path / entry["file"]).read_bytes() == listing
    assert described["headers_learned"] is True
    assert "secret-token-value" not in json.dumps(described)


def test_request_gets_from_the_page_with_the_apps_headers(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    agent._on_finished(_Request("https://chatgpt.com/backend-api/gizmos/g-p-1/conversations",
                                b'{"items":[],"cursor":"n1"}',
                                headers={**APP_HEADERS, "if-none-match": 'W/"1"',
                                         "traceparent": "00-1-2-01"}))
    page.answer = _Request(
        "https://chatgpt.com/backend-api/gizmos/g-p-1/conversations?cursor=n1&limit=50",
        b'{"items":[{"id":"b"}],"cursor":null}')
    result = agent._request(page, {"capture": "c1",
                                   "path": "/backend-api/gizmos/g-p-1/conversations",
                                   "query": {"cursor": "n1", "limit": 50}}, 5000)
    script, (url, method, headers, body, referrer, page_ms) = page.evaluated[0]
    assert "fetch(url, init)" in script and 'redirect: "manual"' in script
    assert method == "GET" and body is None
    # One deadline for headers and body, a second inside the command's.
    assert "AbortSignal.timeout(ms)" in script and "signal}" in script and page_ms == 4000
    assert url == page.answer.url
    assert headers == {"authorization": "Bearer secret-token-value", "oai-device-id": "dev"}
    assert referrer == "https://chatgpt.com/g/g-p-1/project"
    assert result["status"] == 200 and result["complete"]
    assert (tmp_path / result["file"]).read_bytes() == b'{"items":[{"id":"b"}],"cursor":null}'
    assert "secret-token-value" not in json.dumps(result)
    # The request's own response, finishing after the command returned, is
    # not recorded as something the app loaded.
    agent._on_finished(page.answer)
    assert agent._pending == []


def test_request_refuses_before_headers_are_learned_or_off_its_prefix(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    with pytest.raises(lease_agent.CommandError, match="no-headers-yet"):
        agent._request(page, {"capture": "c1", "path": "/backend-api/x", "query": {}}, 5000)
    agent._on_finished(_Request("https://chatgpt.com/backend-api/x", headers=APP_HEADERS))
    agent._drain()
    for path in ("/elsewhere/x", "/backend-apix/x"):
        with pytest.raises(lease_agent.CommandError, match="prefix"):
            agent._request(page, {"capture": "c1", "path": path, "query": {}}, 5000)
    page.url = "about:blank"
    with pytest.raises(lease_agent.CommandError, match="not on the page that sent these headers"):
        agent._request(page, {"capture": "c1", "path": "/backend-api/x", "query": {}}, 5000)
    assert page.evaluated == []


def test_stopping_a_capture_frees_its_slot(tmp_path):
    agent, page = _agent(tmp_path)
    for _ in range(observe.MAX_CAPTURES):
        agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    with pytest.raises(lease_agent.CommandError, match="active captures"):
        agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    agent._capture(page, {"action": "stop", "capture": "c1"})
    assert agent._capture(page, {"action": "start", "prefix": "/backend-api/",
                                 "methods": ["GET"]})["capture"] == "c5"


def test_a_stopped_capture_records_nothing_more_and_lists_what_it_had(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    agent._on_finished(_Request("https://chatgpt.com/backend-api/a"))
    assert agent._capture(page, {"action": "stop", "capture": "c1"})["total"] == 1
    agent._on_finished(_Request("https://chatgpt.com/backend-api/b"))
    assert agent._capture(page, {"action": "list", "capture": "c1", "since": 0})["total"] == 1
    assert not agent._observing()


def test_a_response_that_never_finishes_ends_the_request_not_the_lease(tmp_path):
    """A stream or long-poll under the prefix: the page's fetch hits its own
    deadline and the command reports it; the command thread is free again."""
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    agent._on_finished(_Request("https://chatgpt.com/backend-api/x", headers=APP_HEADERS))
    page.answer = _Request("https://chatgpt.com/backend-api/stream")
    page.evaluate = lambda script, arg: page.evaluated.append(arg) or {"timed_out": True}
    agent._drain()
    before = sorted(tmp_path.iterdir())  # the captured body of /backend-api/x
    with pytest.raises(lease_agent.CommandError, match="timed out after 1000 ms"):
        agent._request(page, {"capture": "c1", "path": "/backend-api/stream", "query": {}}, 1500)
    assert page.evaluated[0][5] == 1000
    assert sorted(tmp_path.iterdir()) == before  # nothing saved for the cut-off request


# ── request inventory (operator ruling 2026-10-28, auto-g42vx) ───────────


def test_general_path_groups_ids_and_keeps_the_route_as_written():
    assert observe.general_path("/v1/items/123456/images") == "/v1/items/{id}/images"
    assert observe.general_path("/c/6ade9003-e964-83ea-bd09-6ce2ffa02ff4") == "/c/{id}"
    assert observe.general_path("/media/" + "ab12" * 5) == "/media/{id}"
    assert observe.general_path("/users/alice/profile") == "/users/alice/profile"
    assert observe.general_path("/share/x7Qp9zLm2") == "/share/x7Qp9zLm2"
    assert observe.general_path("/api/conversations") == "/api/conversations"


def test_any_origin_is_http_or_https_only():
    assert observe.any_origin("https://cdn.example/x.jpg?sig=abc") == "https://cdn.example"
    assert observe.any_origin("http://a.example:8080/x") == "http://a.example:8080"
    for url in ("data:image/png;base64,AA", "blob:https://a.example/1", "https://u:p@a.example/"):
        assert observe.any_origin(url) is None


@pytest.mark.parametrize("body", [
    {"op": "inventory", "args": {}},
    {"op": "inventory", "args": {"action": "start", "prefix": "/api/"}},
    {"op": "inventory", "args": {"action": "list", "since": -1}},
    {"op": "inventory", "args": {"action": "stop", "since": 0}},
])
def test_malformed_inventory_commands_are_refused(body):
    with pytest.raises(BadRequest):
        validate_command(body)


def test_inventory_lists_routes_and_never_headers_or_cookies(tmp_path):
    agent, page = _agent(tmp_path)
    with pytest.raises(lease_agent.CommandError):
        agent._inventory_op({"action": "list", "since": 0})
    agent._on_finished(_Request("https://api.example/v1/items/1?token=secret-value"))
    assert agent._inventory_pending == []          # nothing is recorded before start
    assert agent._inventory_op({"action": "start"}) == {"started": True}
    for url, kind in (
        ("https://api.example/v1/items/111?offset=0&limit=20&token=secret-value", "application/json; charset=utf-8"),
        ("https://api.example/v1/items/222?offset=20&limit=20", "application/json"),
        ("https://cdn.example/images/x7Qp9zLm2.jpg", "image/jpeg"),
        ("data:image/png;base64,AAAA", "image/png"),
    ):
        agent._on_finished(_Request(url, content_type=kind, headers={"authorization": "Bearer x", "cookie": "s=1"}))
    listed = agent._inventory_op({"action": "list", "since": 0})
    assert listed["total"] == 2 and listed["active"] is True
    rows = {(e["origin"], e["path"]): e for e in listed["entries"]}
    items = rows[("https://api.example", "/v1/items/{id}")]
    assert items["count"] == 2 and items["content_type"] == "application/json"
    assert items["method"] == "GET" and items["status"] == 200
    assert items["query_keys"] == ["limit", "offset", "token"]
    assert items["last_query"] == "offset=20&limit=20"   # as sent; nothing is guessed
    assert rows[("https://cdn.example", "/images/x7Qp9zLm2.jpg")]["content_type"] == "image/jpeg"
    text = json.dumps(listed)
    for leaked in ("Bearer", "s=1"):
        assert leaked not in text, leaked
    assert agent._inventory_op({"action": "stop"})["stopped"] is True
    agent._on_finished(_Request("https://api.example/v2/x"))
    assert agent._inventory_op({"action": "list", "since": 0})["total"] == 2


# ── the operator's response rules (operator ruling 2026-10-28) ───────────


def test_rules_parse_and_refuse_anything_but_their_shape():
    rules = observe.parse_response_rules([
        {"path": "/api/auth/session", "action": "withhold"},
        {"path": "/v1/me", "match": "prefix", "action": "remove", "fields": ["/accessToken"]}])
    assert rules[0] == {"path": "/api/auth/session", "match": "exact", "action": "withhold"}
    for bad in ([{"path": "x", "action": "withhold"}], [{"path": "/a", "action": "mask"}],
                [{"path": "/a", "action": "remove"}], [{"path": "/a", "action": "withhold", "fields": ["/x"]}],
                [{"path": "/a", "action": "remove", "fields": ["accessToken"]}], {"path": "/a"}):
        with pytest.raises(observe.ObserveError):
            observe.parse_response_rules(bad)


def test_rules_match_exactly_or_by_segment_prefix():
    rules = observe.parse_response_rules([
        {"path": "/api/auth/session", "action": "withhold"},
        {"path": "/v1/me", "match": "prefix", "action": "remove", "fields": ["/t"]}])
    assert observe.rule_for(rules, "/api/auth/session")["action"] == "withhold"
    assert observe.rule_for(rules, "/api/auth/session/x") is None
    assert observe.rule_for(rules, "/v1/me/settings")["action"] == "remove"
    assert observe.rule_for(rules, "/v1/meetings") is None


def test_remove_deletes_exactly_the_named_fields_and_says_which():
    rule = {"path": "/v1/me", "match": "exact", "action": "remove",
            "fields": ["/accessToken", "/user/email", "/items/1", "/absent"]}
    body, removed = observe.apply_rule(rule, json.dumps(
        {"accessToken": "t", "user": {"email": "e", "id": 7}, "items": [1, 2, 3], "code": "keep"}).encode())
    assert json.loads(body) == {"user": {"id": 7}, "items": [1, 3], "code": "keep"}
    assert removed == ["/accessToken", "/user/email", "/items/1"]
    assert observe.apply_rule(rule, b"<html>") == (None, [])        # not JSON: withheld, not guessed
    assert observe.apply_rule({"action": "withhold"}, b"{}") == (None, [])


def test_no_rule_means_the_body_comes_back_as_sent(tmp_path):
    """The diagnostic `code` fields ChatGPT sends are kept: nothing is guessed."""
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    body = json.dumps({"messages": [{"metadata": {"aggregate_result": {"code": "x" * 40}}}],
                       "note": JWT}).encode()
    agent._on_finished(_Request("https://chatgpt.com/backend-api/conversation/1", body))
    entry = agent._capture(page, {"action": "list", "capture": "c1", "since": 0})["entries"][0]
    assert entry["complete"] is True and (tmp_path / entry["file"]).read_bytes() == body


def test_a_rule_withholds_or_removes_and_the_entry_says_so(tmp_path):
    agent, page = _agent(tmp_path)
    agent._rules = {"https://chatgpt.com": observe.parse_response_rules([
        {"path": "/api/auth/session", "action": "withhold"},
        {"path": "/backend-api/me", "action": "remove", "fields": ["/accessToken"]}])}
    agent._capture(page, {"action": "start", "prefix": "/api/", "methods": ["GET"]})
    agent._capture(page, {"action": "start", "prefix": "/backend-api/", "methods": ["GET"]})
    agent._on_finished(_Request("https://chatgpt.com/api/auth/session", b'{"accessToken":"t"}'))
    agent._on_finished(_Request("https://chatgpt.com/backend-api/me", b'{"accessToken":"t","id":"u1"}'))
    withheld = agent._capture(page, {"action": "list", "capture": "c1", "since": 0})["entries"][0]
    assert withheld["complete"] is False and withheld["reason"] == "withheld-by-rule"
    assert withheld["rule"] == {"path": "/api/auth/session", "match": "exact", "action": "withhold"}
    assert "file" not in withheld
    trimmed = agent._capture(page, {"action": "list", "capture": "c2", "since": 0})["entries"][0]
    assert trimmed["removed"] == ["/accessToken"]
    assert json.loads((tmp_path / trimmed["file"]).read_bytes()) == {"id": "u1"}


def test_capture_and_request_reach_the_host_the_app_uses(tmp_path):
    """A site's app often loads its data from another host: capture names it,
    and request sends the headers learned there back only to that host."""
    agent, page = _agent(tmp_path)           # page is on chatgpt.com
    started = agent._capture(page, {"action": "start", "prefix": "/v1/", "methods": ["GET"],
                                    "origin": "https://api.example"})
    assert started["origin"] == "https://api.example"
    agent._on_finished(_Request("https://chatgpt.com/v1/items", b"{}", headers=APP_HEADERS))
    agent._on_finished(_Request("https://api.example/v1/items?page=1", b'{"items":[]}',
                                headers={"authorization": "Bearer api-token",
                                         "origin": "https://chatgpt.com"}))
    listed = agent._capture(page, {"action": "list", "capture": "c1", "since": 0})
    assert [e["url"] for e in listed["entries"]] == ["https://api.example/v1/items?page=1"]
    page.answer = _Request("https://api.example/v1/items?page=2", b'{"items":[1]}')
    result = agent._request(page, {"capture": "c1", "path": "/v1/items", "query": {"page": 2}}, 5000)
    _, (url, _method, headers, _body, _referrer, _ms) = page.evaluated[0]
    assert url == "https://api.example/v1/items?page=2"
    assert headers == {"authorization": "Bearer api-token"}       # learned from api.example only
    assert result["complete"] and "api-token" not in json.dumps(result)


def test_learned_headers_are_never_handed_to_another_page(tmp_path):
    """The fetch runs in the selected page: a page on another site could read
    the app's headers there, so only the page that sent them may replay them."""
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/v1/", "methods": ["GET"],
                          "origin": "https://api.example"})
    agent._on_finished(_Request("https://api.example/v1/items", b"{}",
                                headers={"authorization": "Bearer api-token",
                                         "origin": "https://chatgpt.com"}))
    page.url = "https://attacker.example/"
    with pytest.raises(lease_agent.CommandError, match="not on the page that sent these headers"):
        agent._request(page, {"capture": "c1", "path": "/v1/items", "query": {}}, 5000)
    assert page.evaluated == []
    # headers from a request that named no page are never replayed
    agent._on_finished(_Request("https://api.example/v1/items", b"{}",
                                headers={"authorization": "Bearer api-token"}))
    page.url = "https://chatgpt.com/"
    with pytest.raises(lease_agent.CommandError, match="unknown"):
        agent._request(page, {"capture": "c1", "path": "/v1/items", "query": {}}, 5000)


def test_rules_hold_for_every_form_a_server_treats_as_the_same_route():
    rules = observe.parse_response_rules([
        {"path": "/me", "action": "withhold"},
        {"path": "/api", "match": "prefix", "action": "withhold"}])
    for path in ("/me", "/me/", "/ME", "/Me", "/me;x=1", "/API/x", "/api;x/y", "/api"):
        assert observe.rule_for(rules, path) is not None, path
    assert observe.rule_for(rules, "/apix") is None and observe.rule_for(rules, "/mex") is None
    with pytest.raises(observe.ObserveError):
        observe.parse_response_rules([{"path": "/me;x", "action": "withhold"}])
    with pytest.raises(BadRequest):
        validate_command({"op": "request", "args": {"capture": "c1", "path": "/me;x=1"}})


def test_capture_origin_must_be_an_https_origin():
    for origin in ("http://api.example", "https://api.example/v1", "api.example", 7):
        with pytest.raises(BadRequest):
            validate_command({"op": "capture", "args": {"action": "start", "prefix": "/v1/",
                                                       "origin": origin}})


# ── request: any method, with the agent's JSON body (operator 2026-10-28) ─


def test_request_takes_a_method_and_a_json_body():
    args = validate_command({"op": "request", "args": {
        "capture": "c1", "path": "/graphql/getFavorites", "method": "POST",
        "body": {"operationName": "getFavorites", "variables": {"page": 2}}}})[1]
    assert args["method"] == "POST" and json.loads(args["body"])["variables"] == {"page": 2}
    assert validate_command({"op": "request", "args": {"capture": "c1", "path": "/v1/x"}})[1]["method"] == "GET"
    for bad in ({"method": "TRACE"}, {"method": "GET", "body": {}}, {"method": "POST", "body": "x" * (1 << 20)}):
        with pytest.raises(BadRequest):
            validate_command({"op": "request", "args": {"capture": "c1", "path": "/v1/x", **bad}})


def test_a_post_carries_the_agents_body_and_headers_learned_from_a_post_only_host(tmp_path):
    """A GraphQL host may only ever see POST: its headers are learned from
    POSTs, and the agent's request can be a POST with its own body."""
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/graphql/", "methods": ["POST"],
                          "origin": "https://graphql.example", "kinds": ["json"]})
    agent._on_finished(_Request("https://graphql.example/graphql/getFavorites", b'{"data":{}}',
                                method="POST", headers={"authorization": "Bearer gql",
                                                        "origin": "https://chatgpt.com"}))
    page.answer = _Request("https://graphql.example/graphql/getFavorites", b'{"data":{"page":2}}',
                           method="POST")
    result = agent._request(page, {"capture": "c1", "path": "/graphql/getFavorites", "method": "POST",
                                   "query": {}, "body": '{"variables":{"page":2}}'}, 5000)
    _, (url, method, headers, body, _referrer, _ms) = page.evaluated[0]
    assert method == "POST" and body == '{"variables":{"page":2}}'
    assert headers == {"authorization": "Bearer gql", "content-type": "application/json"}
    assert result["method"] == "POST" and result["complete"]
    assert (tmp_path / result["file"]).read_bytes() == b'{"data":{"page":2}}'


def test_capture_records_the_original_bytes_of_images_when_asked(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/photos/", "methods": ["GET"],
                          "origin": "https://cdn.example", "kinds": ["image"]})
    jpeg = bytes(range(256)) * 8
    agent._on_finished(_Request("https://cdn.example/photos/123", jpeg, content_type="image/jpeg"))
    agent._on_finished(_Request("https://cdn.example/photos/meta", b"{}"))         # JSON: not asked for
    entries = agent._capture(page, {"action": "list", "capture": "c1", "since": 0})["entries"]
    assert [e["content_type"] for e in entries] == ["image/jpeg"]
    assert (tmp_path / entries[0]["file"]).read_bytes() == jpeg
    assert entries[0]["sha256"] == __import__("hashlib").sha256(jpeg).hexdigest()
    with pytest.raises(BadRequest):
        validate_command({"op": "capture", "args": {"action": "start", "prefix": "/p/", "kinds": ["html"]}})


def test_a_range_served_piece_is_never_kept_as_the_file(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/v/", "methods": ["GET"],
                          "origin": "https://cdn.example", "kinds": ["video"]})
    piece = _Request("https://cdn.example/v/clip.mp4", b"\x00" * 64, status=206, content_type="video/mp4")
    piece._response.headers["content-range"] = "bytes 0-63/100000"
    agent._on_finished(piece)
    entry = agent._capture(page, {"action": "list", "capture": "c1", "since": 0})["entries"][0]
    assert entry["complete"] is False and entry["reason"] == "partial-content" and "file" not in entry
    assert list(tmp_path.iterdir()) == []


def test_a_capture_can_cover_a_whole_host(tmp_path):
    """Full-size photos sit at unrelated root-level paths on an image host."""
    agent, page = _agent(tmp_path)
    assert validate_command({"op": "capture", "args": {"action": "start", "prefix": "/",
                                                       "kinds": ["image"],
                                                       "origin": "https://cdn.example"}})[1]["prefix"] == "/"
    agent._capture(page, {"action": "start", "prefix": "/", "methods": ["GET"],
                          "origin": "https://cdn.example", "kinds": ["image"]})
    for path in ("/a1b2c3.jpg", "/thumbs/x.jpg", "/original2x/9f.jpg"):
        agent._on_finished(_Request("https://cdn.example" + path, b"\xff\xd8img", content_type="image/jpeg"))
    entries = agent._capture(page, {"action": "list", "capture": "c1", "since": 0})["entries"]
    assert len(entries) == 3 and all(e["complete"] for e in entries)

