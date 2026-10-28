"""Capture, request and inventory (observe.py, and its wiring in the lease
agent with stand-in Playwright objects; the browser itself is proven on the
node).

The governing contract (operator, 2026-10-28): the agent has normal browser
authority. The only limits are those that keep credentials inside Chrome
and finite memory/disk quotas; each test below exercises one of those or a
capability, never a restriction for its own sake."""

import hashlib
import json

import pytest

from tools.browser_broker import lease_agent, observe
from tools.browser_broker.lease_agent import BadRequest, validate_command

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlc2lnbmF0dXJl"


# ── pure checks ──────────────────────────────────────────────────────────


def test_prefixes_end_on_a_segment_and_slash_covers_the_host():
    assert observe.under("/api/conv/1", "/api/conv") and observe.under("/api/conv", "/api/conv/")
    assert not observe.under("/api/conversation_export", "/api/conv")
    assert observe.under("/a1b2c3.jpg", "/") and observe.under("/x/y", "/")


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


def test_content_kinds_and_the_browsers_own_resource_type():
    assert observe.content_kind("application/json; charset=utf-8") == "json"
    assert observe.content_kind("image/jpeg") == "image"
    assert observe.content_kind("text/html") == "html"
    assert observe.content_kind("audio/mpeg") == "audio"
    assert observe.content_kind(".jpg") == "other"
    capture = observe.Capture(id="c1", origin="https://cdn.example", prefix="/", methods=("GET",),
                              started_at=0, kinds=("image",))
    assert capture.wants(".jpg", "image")        # a server's non-standard type; the browser knows
    assert not capture.wants("application/json", "fetch")
    assert observe.Capture(id="c2", origin="x", prefix="/", methods=("GET",), started_at=0,
                           kinds=("any",)).wants("application/octet-stream", "other")


def test_quotas_come_from_the_launch_environment():
    q = observe.Quotas.from_env({"BROWSER_CAPTURE_TOTAL_MB": "8192", "BROWSER_CAPTURE_ENTRIES": "7",
                                 "BROWSER_CAPTURE_BODY_MB": "x"})
    assert q.total_bytes == 8192 << 20 and q.entries == 7 and q.body_bytes == observe.Quotas.body_bytes


# ── command validation ───────────────────────────────────────────────────


def test_capture_and_request_commands_parse():
    op, args = validate_command({"op": "capture", "args": {"action": "start", "prefix": "/"}})
    assert (op, args["prefix"], args["kinds"]) == ("capture", "/", ["json"])
    assert set(args["methods"]) == set(observe.METHODS)          # any method observed
    args = validate_command({"op": "capture", "args": {"action": "start", "prefix": "/v1/",
                                                       "origin": "https://api.example",
                                                       "methods": ["PUT"], "kinds": ["any"]}})[1]
    assert args["origin"] == "https://api.example" and args["kinds"] == ["any"]
    args = validate_command({"op": "request", "args": {
        "path": "/graphql/getFavorites", "method": "POST",
        "body": {"operationName": "getFavorites", "variables": {"page": 2}}}})[1]
    assert args["method"] == "POST" and args["content_type"] == "application/json"
    args = validate_command({"op": "request", "args": {
        "url": "https://other.example/form", "method": "POST",
        "body_text": "a=1&b=2", "content_type": "application/x-www-form-urlencoded"}})[1]
    assert args["url"] == "https://other.example/form" and args["body"] == "a=1&b=2"
    # paths are as the agent writes them: %, ;, //, .. are ordinary URL text
    assert validate_command({"op": "request", "args": {"path": "/a/%2e;x//../b"}})[1]["path"] == "/a/%2e;x//../b"


@pytest.mark.parametrize("body", [
    {"op": "capture", "args": {}},
    {"op": "capture", "args": {"action": "start"}},
    {"op": "capture", "args": {"action": "start", "prefix": "backend-api"}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a?x=1"}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a", "methods": ["BREW"]}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a", "kinds": ["pdfs"]}},
    {"op": "capture", "args": {"action": "start", "prefix": "/a", "origin": "http://a.example"}},
    {"op": "capture", "args": {"action": "list", "capture": "../c1"}},
    {"op": "request", "args": {}},
    {"op": "request", "args": {"path": "/a", "method": "TRACE"}},
    {"op": "request", "args": {"path": "/a", "body": {}}},                      # a GET has no body
    {"op": "request", "args": {"url": "https://a.example/", "path": "/a"}},
    {"op": "request", "args": {"url": "file:///etc/passwd"}},
    {"op": "request", "args": {"path": "/a", "method": "POST", "body": {}, "body_text": "x"}},
    {"op": "request", "args": {"path": "/a", "headers": {"authorization": "x"}}},
])
def test_malformed_capture_and_request_commands_are_refused(body):
    with pytest.raises(BadRequest):
        validate_command(body)


def test_a_request_body_is_bounded_by_the_memory_quota():
    with pytest.raises(observe.ObserveError):
        observe.parse_request_args({"path": "/a", "method": "POST", "body_text": "x" * 2048},
                                   observe.Quotas(request_body_bytes=1024))


def test_fetch_is_a_get_through_the_browser_to_any_url():
    assert validate_command({"op": "fetch", "args": {"url": "https://cdn.example/doc.pdf"}})[1]["url"]
    assert validate_command({"op": "fetch", "args": {"url": "http://a.example/x"}})[1]["url"]
    with pytest.raises(BadRequest):
        validate_command({"op": "fetch", "args": {"url": "file:///etc/passwd"}})


def test_frame_targets_and_screen_positions():
    target = validate_command({"op": "click", "args": {"target": {
        "frame": {"url": "https://chatgpt.com/c/1"}, "css": "img"}}})[1]["target"]
    assert target == ("frame", "url", "https://chatgpt.com/c/1", "css", "img")
    assert validate_command({"op": "click", "args": {"x": 120, "y": 300.5}})[1]["x"] == 120.0
    for bad in ({"x": 10}, {"x": -1, "y": 2}, {"x": 1, "y": 2, "target": {"css": "a"}},
                {"target": {"frame": {"url": "u"}, "ref": "e1"}},
                {"target": {"frame": "u", "css": "a"}}):
        with pytest.raises(BadRequest):
            validate_command({"op": "click", "args": bad})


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
                 content_type="application/json", resource_type="fetch", post=None, started=None):
        self.url, self.method, self.headers = url, method, headers or {}
        self.resource_type, self.post_data_buffer = resource_type, post
        self.redirected_from = None
        self.timing = {"startTime": started * 1000} if started else {}
        self._response = _Response(url, body, status, content_type, self)

    def response(self):
        return self._response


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


def _agent(tmp_path, quotas=None):
    agent = lease_agent.LeaseAgent(profile_dir=tmp_path / "p", download_dir=tmp_path)
    if quotas is not None:
        agent._quotas = quotas
    page = _Page()
    agent.page = page
    return agent, page


APP_HEADERS = {"authorization": "Bearer secret-token-value", "oai-device-id": "dev",
               "cookie": "a=b", "referer": "https://chatgpt.com/g/g-p-1/project",
               "user-agent": "UA"}


def _list(agent, page, capture="c1"):
    return agent._capture(page, {"action": "list", "capture": capture, "since": 0})


def test_capture_records_what_the_page_loads_and_never_returns_headers(tmp_path):
    agent, page = _agent(tmp_path)
    started = agent._capture(page, {"action": "start", "prefix": "/backend-api/"})
    assert started["origin"] == "https://chatgpt.com"
    listing = json.dumps({"items": [{"id": "a"}], "cursor": "n1"}).encode()
    for response in (
        _Request("https://chatgpt.com/backend-api/conversations?cursor=0", listing, headers=APP_HEADERS),
        _Request("https://chatgpt.com/backend-api/x", b"<p>", content_type="text/html"),
        _Request("https://chatgpt.com/other/x", listing),
        _Request("https://cdn.example/backend-api/x", listing),
        _Request("https://chatgpt.com/backend-api/batch", listing, method="POST"),
        _Request("https://chatgpt.com/backend-api/item", listing, method="DELETE"),
    ):
        agent._on_finished(response)
    described = _list(agent, page)
    assert [(e["method"], e["url"]) for e in described["entries"]] == [
        ("GET", "https://chatgpt.com/backend-api/conversations?cursor=0"),
        ("POST", "https://chatgpt.com/backend-api/batch"),
        ("DELETE", "https://chatgpt.com/backend-api/item")]
    entry = described["entries"][0]
    assert entry["complete"] and (tmp_path / entry["file"]).read_bytes() == listing
    assert "secret-token-value" not in json.dumps(described)


def test_capture_takes_any_kind_and_a_whole_host(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/", "origin": "https://cdn.example",
                          "kinds": ["image"]})
    jpeg = bytes(range(256)) * 8
    for path in ("/a1b2c3", "/thumbs/x", "/original2x/9f"):
        agent._on_finished(_Request("https://cdn.example" + path, jpeg, content_type=".jpg",
                                    resource_type="image"))
    agent._on_finished(_Request("https://cdn.example/meta", b"{}"))           # JSON: not asked for
    entries = _list(agent, page)["entries"]
    assert len(entries) == 3 and all(e["complete"] for e in entries)
    assert entries[0]["sha256"] == hashlib.sha256(jpeg).hexdigest()
    agent._capture(page, {"action": "start", "prefix": "/", "origin": "https://cdn.example",
                          "kinds": ["any"]})
    agent._on_finished(_Request("https://cdn.example/f.bin", b"\x00\x01",
                                content_type="application/octet-stream"))
    assert _list(agent, page, "c2")["entries"][0]["complete"] is True


def test_captures_are_not_counted_only_bounded_by_quotas(tmp_path):
    agent, page = _agent(tmp_path, observe.Quotas(entries=2))
    for _ in range(10):
        agent._capture(page, {"action": "start", "prefix": "/backend-api/"})
    for n in range(4):
        agent._on_finished(_Request(f"https://chatgpt.com/backend-api/{n}"))
    c1 = _list(agent, page)
    assert c1["total"] == 2 and c1["dropped"] == 2 and c1["active"] is False


def test_the_disk_quota_frees_when_a_fetched_file_is_deleted(tmp_path):
    agent, page = _agent(tmp_path, observe.Quotas(total_bytes=10, body_bytes=10))
    agent._capture(page, {"action": "start", "prefix": "/v/"})
    agent._on_finished(_Request("https://chatgpt.com/v/1", b"123456789"))
    agent._on_finished(_Request("https://chatgpt.com/v/2", b"123456789"))
    first, second = _list(agent, page)["entries"]
    assert first["complete"] and second["reason"] == "storage-full"
    assert agent.delete_file(first["file"]) and not (tmp_path / first["file"]).exists()
    agent._on_finished(_Request("https://chatgpt.com/v/3", b"123456789"))
    assert _list(agent, page)["entries"][2]["complete"] is True


def test_capture_keeps_the_request_body_under_the_rules(tmp_path):
    agent, page = _agent(tmp_path)
    agent._rules = {"https://graphql.example": observe.parse_response_rules([
        {"path": "/graphql/login", "action": "withhold"}])}
    agent._capture(page, {"action": "start", "prefix": "/graphql/", "origin": "https://graphql.example"})
    query = b'{"operationName":"getFavorites","variables":{"page":1},"query":"query getFavorites {...}"}'
    agent._on_finished(_Request("https://graphql.example/graphql/getFavorites", b'{"data":{}}',
                                method="POST", post=query))
    agent._on_finished(_Request("https://graphql.example/graphql/login", b'{"ok":true}',
                                method="POST", post=b'{"password":"x"}'))
    agent._on_finished(_Request("https://graphql.example/graphql/ping", b"{}"))
    favorites, login, ping = _list(agent, page)["entries"]
    assert (tmp_path / favorites["request_body"]["file"]).read_bytes() == query
    assert login["request_body"]["reason"] == "withheld-by-rule" and login["reason"] == "withheld-by-rule"
    assert ping["request_body"] is None                                        # it sent none


def test_no_request_body_is_recorded_while_the_lease_was_locked(tmp_path):
    """A password is typed during secure sign-in or while the operator holds
    the browser: a request started then never has its body recorded."""
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/auth/"})
    agent.set_locked(True)
    agent._on_finished(_Request("https://chatgpt.com/auth/login", method="POST", post=b'{"password":"pw"}'))
    agent.set_locked(False)
    span_start = agent._lock_spans[-1][0]
    agent._on_finished(_Request("https://chatgpt.com/auth/login", method="POST",
                                post=b'{"password":"pw2"}', started=span_start))
    entries = _list(agent, page)["entries"]
    assert [e["request_body"] for e in entries] == [{"complete": False, "reason": "locked"}] * 2
    assert b"pw" not in b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())


def test_request_carries_the_app_headers_only_from_the_page_that_sent_them(tmp_path):
    agent, page = _agent(tmp_path)
    agent._on_finished(_Request("https://api.example/v1/items?page=1", b'{"items":[]}',
                                headers={"authorization": "Bearer api-token",
                                         "origin": "https://chatgpt.com"}))
    page.answer = _Request("https://api.example/v1/items?page=2", b'{"items":[1]}')
    result = agent._request(page, {"origin": "https://api.example", "path": "/v1/items",
                                   "query": {"page": 2}}, 5000)
    script, (url, method, headers, body, referrer, page_ms, redirect) = page.evaluated[0]
    assert "fetch(url, init)" in script and "AbortSignal.timeout(ms)" in script
    assert (url, method, body, page_ms) == ("https://api.example/v1/items?page=2", "GET", None, 4000)
    assert headers == {"authorization": "Bearer api-token"} and redirect == "manual"
    assert result["app_headers"] is True and result["complete"]
    assert "api-token" not in json.dumps(result)
    # From a page on another site, the app's headers aren't used: cookies only,
    # and redirects followed as the browser does.
    page.url = "https://attacker.example/"
    agent._request(page, {"url": "https://api.example/v1/items?page=2"}, 5000)
    _, (_url, _m, headers, _b, _r, _ms, redirect) = page.evaluated[1]
    assert headers == {} and redirect == "follow"


def test_request_sends_any_method_and_the_agents_body(tmp_path):
    agent, page = _agent(tmp_path)
    agent._on_finished(_Request("https://graphql.example/graphql/getFavorites", b'{"data":{}}',
                                method="POST", headers={"authorization": "Bearer gql",
                                                        "origin": "https://chatgpt.com"}))
    page.answer = _Request("https://graphql.example/graphql/getFavorites", b'{"data":{"page":2}}',
                           method="POST")
    result = agent._request(page, {"origin": "https://graphql.example", "path": "/graphql/getFavorites",
                                   "method": "POST", "body": '{"variables":{"page":2}}',
                                   "content_type": "application/json"}, 5000)
    _, (_url, method, headers, body, _r, _ms, _redirect) = page.evaluated[0]
    assert method == "POST" and body == '{"variables":{"page":2}}'
    assert headers == {"authorization": "Bearer gql", "content-type": "application/json"}
    assert result["method"] == "POST" and (tmp_path / result["file"]).read_bytes() == b'{"data":{"page":2}}'


def test_a_request_without_learned_headers_goes_with_cookies(tmp_path):
    agent, page = _agent(tmp_path)
    page.answer = _Request("https://chatgpt.com/backend-api/me", b'{"id":"u"}')
    result = agent._request(page, {"path": "/backend-api/me"}, 5000)
    assert page.evaluated[0][1][2] == {} and result["app_headers"] is False and result["complete"]


def test_a_response_that_never_finishes_ends_the_request_not_the_lease(tmp_path):
    agent, page = _agent(tmp_path)
    page.answer = _Request("https://chatgpt.com/backend-api/stream")
    page.evaluate = lambda script, arg: page.evaluated.append(arg) or {"timed_out": True}
    with pytest.raises(lease_agent.CommandError, match="timed out after 1000 ms"):
        agent._request(page, {"path": "/backend-api/stream"}, 1500)
    assert page.evaluated[0][5] == 1000 and list(tmp_path.iterdir()) == []


def test_a_range_served_piece_is_never_kept_as_the_file(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/v/", "origin": "https://cdn.example",
                          "kinds": ["video"]})
    piece = _Request("https://cdn.example/v/clip.mp4", b"\x00" * 64, status=206, content_type="video/mp4")
    piece._response.headers["content-range"] = "bytes 0-63/100000"
    agent._on_finished(piece)
    entry = _list(agent, page)["entries"][0]
    assert entry["complete"] is False and entry["reason"] == "partial-content" and "file" not in entry


def test_a_stopped_capture_records_nothing_more_and_lists_what_it_had(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/"})
    agent._on_finished(_Request("https://chatgpt.com/backend-api/a"))
    assert agent._capture(page, {"action": "stop", "capture": "c1"})["total"] == 1
    agent._on_finished(_Request("https://chatgpt.com/backend-api/b"))
    assert _list(agent, page)["total"] == 1
    assert not agent._observing()


# ── request inventory ────────────────────────────────────────────────────


def test_general_path_groups_ids_and_keeps_the_route_as_written():
    assert observe.general_path("/v1/items/123456/images") == "/v1/items/{id}/images"
    assert observe.general_path("/c/6ade9003-e964-83ea-bd09-6ce2ffa02ff4") == "/c/{id}"
    assert observe.general_path("/users/alice/profile") == "/users/alice/profile"


def test_any_origin_is_http_or_https_only():
    assert observe.any_origin("https://cdn.example/x.jpg?sig=abc") == "https://cdn.example"
    assert observe.any_origin("http://a.example:8080/x") == "http://a.example:8080"
    for url in ("data:image/png;base64,AA", "blob:https://a.example/1", "https://u:p@a.example/"):
        assert observe.any_origin(url) is None


def test_inventory_lists_routes_and_never_headers_or_cookies(tmp_path):
    agent, page = _agent(tmp_path)
    with pytest.raises(lease_agent.CommandError):
        agent._inventory_op({"action": "list", "since": 0})
    agent._on_finished(_Request("https://api.example/v1/items/1"))
    assert agent._inventory_pending == []          # nothing is recorded before start
    agent._inventory_op({"action": "start"})
    for url in ("https://api.example/v1/items/111?offset=0&limit=20",
                "https://api.example/v1/items/222?offset=20&limit=20"):
        agent._on_finished(_Request(url, headers={"authorization": "Bearer x", "cookie": "s=1"}))
    listed = agent._inventory_op({"action": "list", "since": 0})
    entry = listed["entries"][0]
    assert listed["total"] == 1 and entry["path"] == "/v1/items/{id}" and entry["count"] == 2
    assert entry["last_query"] == "offset=20&limit=20"
    assert "Bearer" not in json.dumps(listed) and "s=1" not in json.dumps(listed)


# ── the operator's response rules ────────────────────────────────────────


def test_rules_parse_and_refuse_anything_but_their_shape():
    rules = observe.parse_response_rules([
        {"path": "/api/auth/session", "action": "withhold"},
        {"path": "/v1/me", "match": "prefix", "action": "remove", "fields": ["/accessToken"]}])
    assert rules[0] == {"path": "/api/auth/session", "match": "exact", "action": "withhold"}
    for bad in ([{"path": "x", "action": "withhold"}], [{"path": "/a", "action": "mask"}],
                [{"path": "/a", "action": "remove"}], [{"path": "/a", "action": "withhold", "fields": ["/x"]}],
                {"path": "/a"}):
        with pytest.raises(observe.ObserveError):
            observe.parse_response_rules(bad)


def test_rules_hold_for_every_form_a_server_treats_as_the_same_route():
    rules = observe.parse_response_rules([
        {"path": "/me", "action": "withhold"},
        {"path": "/api", "match": "prefix", "action": "withhold"}])
    for path in ("/me", "/me/", "/ME", "/me;x=1", "/m%65", "/m%2565", "//me", "/x/../me",
                 "/API/x", "/api;x/y", "/api"):
        assert observe.rule_for(rules, path) is not None, path
    assert observe.rule_for(rules, "/apix") is None and observe.rule_for(rules, "/mex") is None


def test_remove_deletes_exactly_the_named_fields_and_says_which():
    rule = {"path": "/v1/me", "match": "exact", "action": "remove",
            "fields": ["/accessToken", "/user/email", "/items/1", "/absent"]}
    body, removed = observe.apply_rule(rule, json.dumps(
        {"accessToken": "t", "user": {"email": "e", "id": 7}, "items": [1, 2, 3], "code": "keep"}).encode())
    assert json.loads(body) == {"user": {"id": 7}, "items": [1, 3], "code": "keep"}
    assert removed == ["/accessToken", "/user/email", "/items/1"]
    assert observe.apply_rule(rule, b"<html>") == (None, [])
    assert observe.apply_rule({"action": "withhold"}, b"{}") == (None, [])


def test_no_rule_means_the_body_comes_back_as_sent(tmp_path):
    agent, page = _agent(tmp_path)
    agent._capture(page, {"action": "start", "prefix": "/backend-api/"})
    body = json.dumps({"messages": [{"metadata": {"aggregate_result": {"code": "x" * 40}}}],
                       "note": JWT}).encode()
    agent._on_finished(_Request("https://chatgpt.com/backend-api/conversation/1", body))
    entry = _list(agent, page)["entries"][0]
    assert entry["complete"] is True and (tmp_path / entry["file"]).read_bytes() == body


def test_a_rule_applies_to_capture_and_request_alike(tmp_path):
    agent, page = _agent(tmp_path)
    agent._rules = {"https://chatgpt.com": observe.parse_response_rules([
        {"path": "/api/auth/session", "action": "withhold"},
        {"path": "/backend-api/me", "action": "remove", "fields": ["/accessToken"]}])}
    agent._capture(page, {"action": "start", "prefix": "/"})
    agent._on_finished(_Request("https://chatgpt.com/api/auth/session", b'{"accessToken":"t"}'))
    agent._on_finished(_Request("https://chatgpt.com/backend-api/me", b'{"accessToken":"t","id":"u1"}'))
    withheld, trimmed = _list(agent, page)["entries"]
    assert withheld["reason"] == "withheld-by-rule" and "file" not in withheld
    assert trimmed["removed"] == ["/accessToken"]
    assert json.loads((tmp_path / trimmed["file"]).read_bytes()) == {"id": "u1"}
    page.answer = _Request("https://chatgpt.com/API/auth/session/", b'{"accessToken":"t"}')
    result = agent._request(page, {"path": "/API/auth/session/"}, 5000)
    assert result["reason"] == "withheld-by-rule"


def test_the_lease_enforces_its_own_request_body_quota():
    with pytest.raises(BadRequest):
        validate_command({"op": "request", "args": {"path": "/a", "method": "POST", "body_text": "x" * 2048}},
                         observe.Quotas(request_body_bytes=1024))


def test_the_agents_own_requests_never_replace_the_apps_headers(tmp_path):
    agent, page = _agent(tmp_path)
    agent._on_finished(_Request("https://api.example/v1/a", headers={"authorization": "Bearer app",
                                                                    "origin": "https://chatgpt.com"}))
    page.url = "https://other.example/"
    page.answer = _Request("https://api.example/v1/a")
    agent._request(page, {"url": "https://api.example/v1/a"}, 5000)
    agent._on_finished(page.answer)                       # the agent's own request finishing
    assert agent._headers["https://api.example"].headers == {"authorization": "Bearer app"}


def test_evaluate_runs_in_the_pages_own_context(tmp_path):
    agent, page = _agent(tmp_path)
    calls = []

    def evaluate(script, arg, isolated_context=True):
        calls.append((arg, isolated_context))
        return {"user": "u1", "items": [1, 2]}

    page.evaluate = evaluate
    assert agent._evaluate(page, {"expression": "window.__APP_STATE__"}, 5000) == {
        "value": {"user": "u1", "items": [1, 2]}}
    assert calls[0] == (["window.__APP_STATE__", 4000], False)
    big = "x" * (300 << 10)
    page.evaluate = lambda script, arg, isolated_context=True: big
    result = agent._evaluate(page, {"expression": "document.body.innerHTML"}, 5000)
    assert result["complete"] and json.loads((tmp_path / result["file"]).read_bytes()) == big
    for body in ({"op": "evaluate", "args": {}}, {"op": "evaluate", "args": {"expression": "1", "frame": "x"}}):
        with pytest.raises(BadRequest):
            validate_command(body)

