"""auto-8q7oe.5: the lease agent's request checks (the browser itself is proven on the node)."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from tools.browser_broker import lease_agent
from tools.browser_broker.lease_agent import (
    OPS, BadRequest, LeaseHandler, parse_target, secret_ok, validate_command, window_args,
)

SECRET = "s" * 48


def test_secret_check():
    assert secret_ok(SECRET, SECRET)
    assert not secret_ok(None, SECRET)
    assert not secret_ok("", SECRET)
    assert not secret_ok(SECRET[:-1], SECRET)
    assert not secret_ok("", "")  # an unset secret admits nobody


def test_operation_list_is_exact():
    # The governing contract (operator, 2026-10-28): normal browser authority.
    # evaluate runs the agent's JavaScript in the page's own context; what
    # stays protected is the credential itself (no raw CDP, no init scripts,
    # no cookie export command, and every command refused while the lease is
    # locked for sign-in).
    assert OPS == {"goto", "snapshot", "screenshot", "click", "fill", "type", "press",
                   "wait", "url", "title", "text", "download", "tabs", "tab", "frames", "fetch",
                   "capture", "request", "inventory", "evaluate", "tab_new", "tab_close",
                   "notifications", "permission"}
    for op in ("eval", "script", "add_init_script", "cdp", "cookies", "cookies_summary", "query",
               "fetch_url"):
        with pytest.raises(BadRequest):
            validate_command({"op": op, "args": {}})


@pytest.mark.parametrize("body", [
    None, [], {"op": "url", "extra": 1}, {"op": "url", "args": []},
    {"op": "goto", "args": {"url": "javascript:alert(1)"}},
    {"op": "goto", "args": {"url": "file:///etc/passwd"}},
    {"op": "goto", "args": {"url": "chrome://settings"}},
    {"op": "goto", "args": {"url": "https://a.example", "expression": "1"}},
    {"op": "click", "args": {}},
    {"op": "click", "args": {"target": {"ref": "e1", "css": "a"}}},
    {"op": "click", "args": {"target": {"ref": "x1"}}},
    {"op": "click", "args": {"target": {"js": "document.body"}}},
    {"op": "click", "args": {"target": {"role": "Button!", "name": "x"}}},
    {"op": "click", "args": {"target": {"css": "a"}, "timeout_ms": 600_000}},
    {"op": "click", "args": {"target": {"css": "a"}, "timeout_ms": True}},
    {"op": "fill", "args": {"target": {"label": "Email"}}},
    {"op": "press", "args": {"key": "Enter; rm"}},
    {"op": "wait", "args": {}},
    {"op": "wait", "args": {"text": "a", "ms": 5}},
    {"op": "wait", "args": {"ms": 0}},
    {"op": "screenshot", "args": {"full_page": "yes"}},
])
def test_malformed_commands_are_refused(body):
    with pytest.raises(BadRequest):
        validate_command(body)


def test_well_formed_commands_parse():
    assert validate_command({"op": "goto", "args": {"url": "https://example.com/"}}) == (
        "goto", {"url": "https://example.com/", "timeout_ms": 30_000})
    op, args = validate_command({"op": "fill", "args": {
        "target": {"role": "textbox", "name": "Email"}, "value": "", "timeout_ms": 5000}})
    assert (op, args["target"], args["value"], args["timeout_ms"]) == (
        "fill", ("role", "textbox", "Email"), "", 5000)
    assert validate_command({"op": "press", "args": {"key": "Control+A"}})[1]["key"] == "Control+A"
    assert validate_command({"op": "wait", "args": {"ms": 250}})[1]["ms"] == 250
    assert validate_command({"op": "text"})[1] == {"timeout_ms": 30_000}
    assert parse_target({"ref": "e12"}) == ("ref", "e12")
    assert parse_target({"ref": "f10e142"}) == ("ref", "f10e142")
    assert parse_target({"css": "#main"}) == ("css", "#main")


def test_chrome_never_ignores_certificate_errors_and_keeps_its_sandbox():
    # Lease pages can reach the dashboard on autonomy-browser; its TLS certificate
    # is what keeps them out, so certificate errors must never be ignored.
    options = lease_agent.launch_options(40000, "1920x1080x24")
    assert options["ignore_https_errors"] is False
    assert options["chromium_sandbox"] is True
    flags = " ".join(options["args"])
    for forbidden in ("--ignore-certificate-errors", "--ignore-certificate-errors-spki-list",
                      "--allow-insecure-localhost", "--no-sandbox", "--disable-web-security",
                      "--disable-dev-shm-usage", "--disable-layer-tree-host-memory-pressure",
                      "--remote-debugging-address"):
        assert forbidden not in flags
    assert "--disable-dev-shm-usage" in options["ignore_default_args"]
    source = (Path(lease_agent.__file__)).read_text()
    assert "ignore_https_errors=True" not in source and "ignore-certificate-errors" not in source


def test_window_fills_the_screen():
    assert window_args("1920x1080x24") == ["--window-position=0,0", "--window-size=1920,1080"]
    assert window_args("") == []
    assert window_args("big") == []


class _FakeAgent:
    def __init__(self):
        self.submitted = []
        self._notifications = lease_agent.notifications.Ring()

    def health(self):
        return {"browser": True, "context": True, "page": False, "healthy": False}

    def submit(self, op, args, timeout_s):
        self.submitted.append(op)
        return {"ok": True, "result": op}

    def abort(self):
        return {"stopped": True, "running": False}


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(lease_agent, "EXPIRY_FILE", tmp_path / "expiry")
    agent = _FakeAgent()
    handler = type("H", (LeaseHandler,), {"agent": agent, "secret": SECRET})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", agent, tmp_path
    httpd.shutdown()


def _call(base, method, path, body=None, secret=SECRET):
    headers = {"Content-Type": "application/json"}
    if secret is not None:
        headers["X-Lease-Secret"] = secret
    request = urllib.request.Request(base + path, method=method, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


@pytest.mark.parametrize("secret", [None, "", "wrong", SECRET + "x"])
@pytest.mark.parametrize("method,path", [
    ("GET", "/health"), ("POST", "/command"), ("POST", "/abort"), ("POST", "/expiry"), ("GET", "/nope"),
    ("GET", "/notifications"),
])
def test_every_endpoint_requires_the_secret(server, secret, method, path):
    base, agent, _ = server
    status, body = _call(base, method, path, {"op": "url"} if method == "POST" else None, secret)
    assert (status, body) == (401, {"error": "unauthorized"})
    assert agent.submitted == []


def test_commands_health_and_expiry(server):
    base, agent, tmp_path = server
    assert _call(base, "POST", "/command", {"op": "title"}) == (200, {"ok": True, "result": "title"})
    assert _call(base, "POST", "/command", {"op": "eval", "args": {}})[0] == 400
    assert agent.submitted == ["title"]
    assert _call(base, "GET", "/health")[0] == 503
    assert _call(base, "POST", "/abort", {}) == (200, {"stopped": True, "running": False})
    assert _call(base, "POST", "/expiry", {"expires_at": 1_900_000_000}) == (
        200, {"expires_at": 1_900_000_000.0})
    assert float((tmp_path / "expiry").read_text()) == 1_900_000_000.0
    for bad in ("soon", -1, True, None):
        assert _call(base, "POST", "/expiry", {"expires_at": bad})[0] == 400


def test_the_broker_reads_notifications_without_the_command_queue(server):
    base, agent, _ = server
    agent._notifications.add("T", '<a href="https://a.example/">a.example</a>\n\nB')
    agent._notifications.add("U", "plain")
    status, page = _call(base, "GET", "/notifications?since=1")
    assert status == 200 and [e["title"] for e in page["notifications"]] == ["U"]
    assert _call(base, "GET", "/notifications")[1]["next"] == 2
    assert _call(base, "GET", "/notifications?since=x")[0] == 404
    assert agent.submitted == []


def test_seccomp_profile_adds_only_the_namespace_rule():
    profile = json.loads((Path(__file__).parents[1] / "image" / "seccomp-chrome.json").read_text())
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
    added = [r for r in profile["syscalls"] if "autonomy-browser" in r.get("comment", "")]
    assert added == [profile["syscalls"][-1]]
    assert (sorted(added[0]["names"]), added[0]["action"]) == (
        ["clone", "setns", "unshare"], "SCMP_ACT_ALLOW")
    assert "args" not in added[0] and "includes" not in added[0]


def test_lock_endpoint_and_locked_commands(server):
    base, agent, _ = server
    agent.locked = False

    def set_locked(locked):
        agent.locked = locked
        return {"locked": locked, "stopped": True, "running": False}

    def submit(op, args, timeout_s):
        if agent.locked:
            raise lease_agent.Locked()
        agent.submitted.append(op)
        return {"ok": True, "result": op}

    agent.set_locked, agent.submit = set_locked, submit
    assert _call(base, "POST", "/lock", {"locked": True})[1]["locked"] is True
    assert _call(base, "POST", "/command", {"op": "title"}) == (409, {"error": "locked"})
    assert _call(base, "POST", "/lock", {"locked": "yes"})[0] == 400
    assert _call(base, "POST", "/lock", {"locked": False})[1]["locked"] is False
    assert _call(base, "POST", "/command", {"op": "title"})[0] == 200
    assert agent.submitted == ["title"]
    assert _call(base, "POST", "/lock", {"locked": True}, secret="wrong")[0] == 401


def test_a_locked_agent_refuses_even_a_queued_command():
    agent = lease_agent.LeaseAgent.__new__(lease_agent.LeaseAgent)
    agent._locked = __import__("threading").Event()
    agent._locked.set()
    with pytest.raises(lease_agent.Locked):
        agent.submit("title", {"timeout_ms": 1000}, 1)


# ── sign-in page rules (auto-8q7oe.9) ──────────────────────────────────


def test_exact_origin_parses_urls_and_bare_hostnames():
    assert lease_agent.exact_origin("www.eversource.com") == ("https", "www.eversource.com", 443)
    assert lease_agent.exact_origin("https://Login.Example.com/path?q=1") == ("https", "login.example.com", 443)
    assert lease_agent.exact_origin("https://login.example.com:8443") == ("https", "login.example.com", 8443)
    assert lease_agent.exact_origin("http://login.example.com") == ("http", "login.example.com", 80)
    for bad in ("", "javascript:alert(1)", "https://", "ftp://x", "https://x:99999"):
        assert lease_agent.exact_origin(bad) is None


@pytest.mark.parametrize("url,ok", [
    ("https://login.example.com/signin", True),
    ("http://login.example.com/signin", False),          # HTTP on the credential's host
    ("https://login.example.com:8443/signin", False),     # another port
    ("https://evil.login.example.com/signin", False),     # a subdomain
    ("https://example.com/signin", False),                # the parent domain
    ("https://login.example.com.evil.net/signin", False),
])
def test_same_https_origin_is_exact(url, ok):
    assert lease_agent.same_https_origin(url, ("https", "login.example.com", 443)) is ok


def test_an_http_credential_origin_never_matches():
    assert not lease_agent.same_https_origin("http://x.example/", ("http", "x.example", 80))


LABEL = {"kind": "label", "name": "Email"}
SUBMIT = {"kind": "role", "role": "button", "name": "Sign in"}
PASSWORD_FIELD = {"target": {"kind": "label", "name": "Password"}, "value": {"secret": "password"}}


def test_login_request_is_a_login_function_with_semantic_targets_on_https():
    good = {"origin": "https://login.example.com:443", "function": "form-fill-submit",
            "args": {"fields": [{"target": LABEL, "value": {"text": "me@example.com"}},
                                PASSWORD_FIELD],
                     "check": [{"kind": "label", "name": "Remember this device"}],
                     "submit": SUBMIT, "success_text": ["Welcome"]}}
    parsed = lease_agent.parse_login_request(good)
    assert parsed["origin"] == ("https", "login.example.com", 443)
    assert parsed["function"] == "form-fill-submit" and len(parsed["steps"]) == 1
    assert parsed["steps"][0]["check"] == [{"kind": "label", "name": "Remember this device"}]
    steps = {"origin": "https://login.example.com", "function": "form-fill-submit-steps",
             "args": {"steps": [{"fields": [{"target": {"kind": "name", "name": "username"},
                                             "value": {"text": "me"}}],
                                 "submit": {"kind": "role", "role": "button", "name": "Next"}},
                                {"fields": [PASSWORD_FIELD], "submit": SUBMIT}]}}
    assert len(lease_agent.parse_login_request(steps)["steps"]) == 2
    args = good["args"]
    for bad in (
        {**good, "origin": "http://login.example.com"},
        {**good, "function": "run-script"},
        {**good, "args": {**args, "fields": [{"target": {"kind": "css", "name": "#pw"},
                                              "value": {"secret": "password"}}]}},
        {**good, "args": {**args, "submit": {"kind": "role", "name": "Sign in"}}},  # no role
        {**good, "args": {**args, "fields": [{"target": LABEL, "value": {"text": "x"}}]}},  # no password
        {**good, "args": {**args, "fields": [{"target": LABEL, "value": {"secret": "otp"}}]}},
        {**good, "args": {**args, "fields": [{"target": {"kind": "name", "name": "a\"]"},
                                              "value": {"secret": "password"}}]}},
        {**good, "args": {**args, "success_text": "Welcome"}},
        {**good, "args": {**args, "script": "x"}},
        {**steps, "args": {"steps": []}},
    ):
        with pytest.raises(BadRequest):
            lease_agent.parse_login_request(bad)


def test_frames_takes_nothing():
    assert validate_command({"op": "frames"})[0] == "frames"
    with pytest.raises(BadRequest):
        validate_command({"op": "frames", "args": {"url": "x"}})


# ── tab control (operator ruling 2026-10-04) ─────────────────────────────


@pytest.mark.parametrize("body", [
    {"op": "tabs", "args": {"index": 0}},
    {"op": "tab", "args": {}},
    {"op": "tab", "args": {"index": 0, "target_id": "A" * 32}},
    {"op": "tab", "args": {"index": -1}},
    {"op": "tab", "args": {"index": True}},
    {"op": "tab", "args": {"index": "1"}},
    {"op": "tab", "args": {"index": lease_agent.MAX_TABS}},
    {"op": "tab", "args": {"target_id": "abc; rm -rf /"}},
    {"op": "tab_new", "args": {"url": "file:///etc/passwd"}},
    {"op": "tab_new", "args": {"index": 0}},
    {"op": "tab_close", "args": {"index": 0, "target_id": "A" * 32}},
    {"op": "tab_close", "args": {"index": -1}},
    {"op": "tab_close", "args": {"url": "https://a.example/"}},
    {"op": "notifications", "args": {"since": -1}},
    {"op": "permission", "args": {"action": "grant"}},
    {"op": "permission", "args": {"action": "allow", "permissions": ["notifications"]}},
    {"op": "permission", "args": {"action": "get", "origin": "https://a.example/path"}},
    {"op": "permission", "args": {"action": "get", "origin": "file:///etc"}},
    {"op": "permission", "args": {"action": "grant", "permissions": ["Not A Name"]}},
    {"op": "permission", "args": {"action": "grant", "permissions": []}},
    {"op": "notifications", "args": {"since": True}},
    {"op": "notifications", "args": {"origin": "https://a.example"}},
])
def test_malformed_tab_commands_are_refused(body):
    with pytest.raises(BadRequest):
        validate_command(body)


def test_tab_commands_parse():
    assert validate_command({"op": "tabs"})[0] == "tabs"
    assert validate_command({"op": "tab", "args": {"index": 2}})[1]["index"] == 2
    tid = "0123456789ABCDEF0123456789ABCDEF"
    assert validate_command({"op": "tab", "args": {"target_id": tid}})[1]["target_id"] == tid
    assert "url" not in validate_command({"op": "tab_new"})[1]
    assert validate_command({"op": "tab_new", "args": {"url": "https://a.example/"}})[1]["url"] \
        == "https://a.example/"
    assert validate_command({"op": "tab_close"})[0] == "tab_close"
    assert validate_command({"op": "tab_close", "args": {"index": 1}})[1]["index"] == 1


class _Frame:
    def __init__(self, detached=False):
        self.detached = detached

    def is_detached(self):
        return self.detached


class _Page:
    def __init__(self, tid, url, visible=False, detached=False, closed=False, hung=False):
        self.tid, self.url, self.visible, self.closed = tid, url, visible, closed
        self.hung = hung
        self.main_frame = _Frame(detached)
        self.fronted = False

    def is_closed(self):
        return self.closed

    def evaluate(self, expression):
        if self.main_frame.detached:
            raise RuntimeError("Frame was detached")
        return "visible" if self.visible else "hidden"

    def title(self):
        return f"title of {self.url}"

    def bring_to_front(self):
        self.fronted = True

    def on(self, event, handler):
        pass

    def goto(self, url, **kwargs):
        self.url = url

    def close(self):
        self.closed = True


class _Session:
    def __init__(self, page):
        self.page = page

    def send(self, method):
        return {"targetInfo": {"targetId": self.page.tid}}

    def detach(self):
        pass


class _Context:
    def __init__(self, pages):
        self.pages = pages

    def new_cdp_session(self, page):
        return _Session(page)

    def new_page(self):
        page = _Page("NEW" + "0" * 29, "about:blank", visible=True)
        self.pages.append(page)
        return page


class _Cdp:
    """Chrome's CDP as the agent now uses it for visibility and titles:
    bounded calls, and the /json target list."""

    def __init__(self, context):
        self.context = context

    def call(self, target_id, method, params=None, timeout=2.0):
        page = next(p for p in self.context.pages if p.tid == target_id)
        if page.hung:
            raise TimeoutError(f"no reply in {timeout}s")  # a tab in a script loop
        return {"result": {"result": {"value": page.evaluate("document.visibilityState")}}}

    def targets(self):
        return [{"id": p.tid, "title": p.title(), "url": p.url, "type": "page"}
                for p in self.context.pages]


def _agent(tmp_path, pages, current):
    agent = lease_agent.LeaseAgent(tmp_path / "profile", tmp_path / "downloads")
    agent._context = _Context(pages)
    agent.cdp = _Cdp(agent._context)
    agent.page, agent.page_target_id = current, current.tid
    return agent


def test_a_detached_page_is_replaced_by_the_visible_tab(tmp_path):
    """The SJC-2 failure: the pinned page was a transient Google runner whose
    frame detached; every command failed. Now the next command retargets."""
    runner = _Page("A" * 32, "https://sodar.example/runner", detached=True)
    hidden = _Page("B" * 32, "https://other.example/")
    portal = _Page("C" * 32, "https://billing.example/", visible=True)
    agent = _agent(tmp_path, [runner, hidden, portal], runner)
    assert agent._need_page() is portal
    assert agent.page_target_id == "C" * 32


def test_with_nothing_visible_the_newest_live_tab_is_used(tmp_path):
    closed = _Page("A" * 32, "https://a.example/", closed=True)
    older = _Page("B" * 32, "https://b.example/")
    newer = _Page("C" * 32, "https://c.example/")
    agent = _agent(tmp_path, [closed, older, newer], closed)
    assert agent._need_page() is newer


def test_a_healthy_current_page_is_kept(tmp_path):
    mine = _Page("A" * 32, "https://a.example/")
    front = _Page("B" * 32, "https://b.example/", visible=True)
    agent = _agent(tmp_path, [mine, front], mine)
    assert agent._need_page() is mine  # no hand-back: the agent's own choice stands


def test_handing_control_back_follows_the_operators_tab(tmp_path):
    mine = _Page("A" * 32, "https://a.example/")
    operators = _Page("B" * 32, "https://portal.example/", visible=True)
    agent = _agent(tmp_path, [mine, operators], mine)
    agent.set_locked(True)
    agent.set_locked(False)
    assert agent._need_page() is operators
    operators.visible, mine.visible = False, True
    assert agent._need_page() is operators  # followed once, then the choice is kept


def test_tabs_lists_every_page_and_tab_selects_one(tmp_path):
    a = _Page("A" * 32, "https://a.example/")
    b = _Page("B" * 32, "https://b.example/")
    gone = _Page("C" * 32, "https://c.example/", detached=True)
    agent = _agent(tmp_path, [a, b, gone], a)
    listed = agent.tabs()
    assert [(t["index"], t["target_id"], t["current"]) for t in listed] == [
        (0, "A" * 32, True), (1, "B" * 32, False), (2, "C" * 32, False)]
    assert agent.select_tab({"index": 1})["target_id"] == "B" * 32
    assert agent.page is b and b.fronted and agent.page_target_id == "B" * 32
    assert agent.select_tab({"target_id": "A" * 32})["index"] == 0
    with pytest.raises(lease_agent.CommandError):
        agent.select_tab({"index": 5})
    with pytest.raises(lease_agent.CommandError):
        agent.select_tab({"index": 2})  # detached
    with pytest.raises(lease_agent.CommandError):
        agent.select_tab({"target_id": "D" * 32})


def test_a_hung_tab_cannot_block_retargeting(tmp_path):
    """Review of d168cd064: visibility is asked over CDP with a 0.3 s bound,
    so a tab stuck in a script loop is skipped instead of freezing the
    command thread (abort() could not free a Playwright evaluate)."""
    gone = _Page("A" * 32, "https://a.example/", closed=True)
    looping = _Page("B" * 32, "https://loop.example/", visible=True, hung=True)
    front = _Page("C" * 32, "https://c.example/", visible=True)
    agent = _agent(tmp_path, [gone, looping, front], gone)
    assert agent._need_page() is front
    assert [t["title"] for t in agent.tabs()] == [  # closed tabs are not listed
        "title of https://loop.example/", "title of https://c.example/"]


# ── snapshot must not emit field values (incident 2026-10-04) ─────────────

_strip = lease_agent.LeaseAgent._strip_field_values


def test_strip_keeps_structure_drops_inline_value():
    snap = ('- heading "Sign in"\n'
            '- textbox "Email" [ref=e1]: person@example.com\n'
            '- button "Log in"')
    out = _strip(snap)
    assert "person@example.com" not in out
    assert '- textbox "Email" [ref=e1]' in out
    assert '- heading "Sign in"' in out and '- button "Log in"' in out


def test_strip_placeholder_value_on_child_line():
    # Playwright 1.63's most common shape: the value is a - text: child.
    snap = ('- textbox "Password" [ref=e2]:\n'
            '  - /placeholder: Enter password\n'
            '  - text: hunter2\n'
            '- button "Log in"')
    out = _strip(snap)
    assert "hunter2" not in out
    assert '- textbox "Password" [ref=e2]' in out
    assert '- button "Log in"' in out


def test_strip_unnamed_field():
    out = _strip('- textbox [ref=e5]: s3kret')
    assert "s3kret" not in out and '- textbox [ref=e5]' in out


def test_strip_quoted_key_with_colon_in_name():
    snap = "- 'textbox \"Password: required\" [ref=e2]': hunter2"
    out = _strip(snap)
    assert "hunter2" not in out
    assert 'textbox "Password: required"' in out  # the key is preserved


def test_strip_contenteditable_subtree():
    snap = ('- textbox "Body" [ref=e9]:\n'
            '  - paragraph:\n'
            '    - text: secret body\n'
            '- link "Home"')
    out = _strip(snap)
    assert "secret body" not in out
    assert '- textbox "Body" [ref=e9]' in out and '- link "Home"' in out


def test_strip_long_name_omitted_inline_value():
    # createKey omits a name over 900 chars -> unnamed node with inline value.
    secret = "z" * 32
    out = _strip(f"- textbox [ref=e1]: {secret}")
    assert secret not in out and '- textbox [ref=e1]' in out


def test_strip_escaped_and_show_password_values():
    snap = ('- textbox "Password": "@Pa\\\\ss\\"9"\n'
            '- searchbox "Find": plain text')
    out = _strip(snap)
    assert "@Pa" not in out and "plain text" not in out
    assert '- textbox "Password"' in out and '- searchbox "Find"' in out


def test_strip_is_a_noop_without_text_entry_fields():
    snap = '- heading "Hello"\n- link "Docs"\n- button "Go"'
    assert _strip(snap) == snap


def test_strip_preserves_trailing_newline():
    assert _strip('- textbox "x": y\n').endswith('"x"\n')


def test_chrome_uses_the_host_gpu_only_when_the_lease_was_given_it(monkeypatch):
    monkeypatch.delenv("BROWSER_GPU", raising=False)
    assert "--enable-unsafe-swiftshader" in lease_agent.chrome_args()
    assert "--use-angle=gl" not in lease_agent.chrome_args()
    monkeypatch.setenv("BROWSER_GPU", "wsl")
    args = lease_agent.chrome_args()
    assert "--use-angle=gl" in args and "--enable-unsafe-swiftshader" not in args
    assert "--hide-crash-restore-bubble" in args


def test_pointer_path_is_curved_eased_and_ends_on_target():
    import random
    rng = random.Random(7)
    path = lease_agent.pointer_path((100.0, 100.0), (900.0, 500.0), rng)
    assert 8 <= len(path) <= 40
    assert path[-1] == pytest.approx((900.0, 500.0))
    steps = [((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in zip(path, path[1:])]
    # eased: the middle steps are longer than the first and last
    assert max(steps) > 2 * steps[0] and max(steps) > 2 * steps[-1]
    # a short hop still moves in several steps
    assert len(lease_agent.pointer_path((10.0, 10.0), (12.0, 11.0), rng)) == 8


def test_start_clears_a_stale_profile_lock(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "SingletonLock").symlink_to("deadhost-31")
    (profile / "SingletonCookie").symlink_to("123")
    agent = lease_agent.LeaseAgent(profile_dir=profile, download_dir=tmp_path / "dl")

    class Stop(Exception):
        pass

    def no_browser():
        raise Stop
    import sys, types
    fake = types.ModuleType("patchright.sync_api")
    fake.sync_playwright = no_browser
    monkeypatch.setitem(sys.modules, "patchright", types.ModuleType("patchright"))
    monkeypatch.setitem(sys.modules, "patchright.sync_api", fake)
    with pytest.raises(Stop):
        agent.start()
    assert not (profile / "SingletonLock").is_symlink()
    assert not (profile / "SingletonCookie").is_symlink()


def test_origins_with_a_backslash_or_userinfo_are_refused():
    # WHATWG (Chrome) reads https://evil.example\@good.example/ as evil.example;
    # urlparse reads good.example. Neither form is ever acted on.
    for value in ("https://evil.example\\@good.example/x", "https://good.example\\x",
                  "https://user:pw@good.example/", "https://user@good.example/"):
        assert lease_agent.exact_origin(value) is None
        assert not lease_agent.same_https_origin(value, ("https", "good.example", 443))
    assert lease_agent.exact_origin("https://good.example/x") == ("https", "good.example", 443)


def test_the_username_may_be_a_vaulted_secret_but_the_password_is_required():
    base = {"origin": "https://a.example", "function": "form-fill-submit",
            "args": {"fields": [{"target": {"kind": "placeholder", "name": "Login ID"},
                                 "value": {"secret": "username"}},
                                {"target": {"kind": "label", "name": "Password"},
                                 "value": {"secret": "password"}}],
                     "submit": {"kind": "role", "role": "button", "name": "Log in"},
                     "frame": "https://login.a.example"}}
    parsed = lease_agent.parse_login_request(base)
    assert parsed["frame"] == ("https", "login.a.example", 443)
    only_username = {**base, "args": {**base["args"], "fields": base["args"]["fields"][:1]}}
    with pytest.raises(BadRequest):
        lease_agent.parse_login_request(only_username)
    for frame in ("http://login.a.example", "not a url", 5,
                  "https://evil.example/ (form on https://www.chase.com) usable by personal/x",
                  "https://login.a.example/path", "https://login.a.example/?q=1"):
        with pytest.raises(BadRequest):
            lease_agent.parse_login_request({**base, "args": {**base["args"], "frame": frame}})



def test_passkey_steps_may_click_without_filling_and_never_type_a_password():
    ok = {"origin": "https://www.amazon.com", "function": "passkey-steps", "args": {"steps": [
        {"fields": [{"target": {"kind": "name", "name": "email"}, "value": {"secret": "username"}}],
         "submit": {"kind": "role", "role": "button", "name": "Continue"}},
        {"fields": [], "submit": {"kind": "role", "role": "button", "name": "Sign in with a passkey"}}]}}
    assert len(lease_agent.parse_login_request(ok)["steps"]) == 2
    with_password = {**ok, "args": {"steps": [{"fields": [
        {"target": {"kind": "name", "name": "password"}, "value": {"secret": "password"}}],
        "submit": {"kind": "role", "role": "button", "name": "Go"}}]}}
    with pytest.raises(BadRequest):
        lease_agent.parse_login_request(with_password)
    # a password login still needs its fields
    with pytest.raises(BadRequest):
        lease_agent.parse_login_request({**ok, "function": "form-fill-submit-steps"})


def test_capture_and_request_without_the_operators_rules_are_refused(server):
    """An older dashboard driving a newer image would otherwise record bodies
    with no rules applied."""
    base, agent, _ = server
    for body in ({"op": "capture", "args": {"action": "start", "prefix": "/v1/"}},
                 {"op": "request", "args": {"path": "/v1/x"}},
                 {"op": "fetch", "args": {"url": "https://a.example/x"}}):
        status, reply = _call(base, "POST", "/command", body)
        assert status == 400 and "rules" in reply["error"]
        status, _ = _call(base, "POST", "/command", {**body, "rules": {}})
        assert status == 200
    assert agent.submitted == ["capture", "request", "fetch"]


def test_secure_sign_in_types_only_into_a_fresh_document(tmp_path, monkeypatch):
    """Whatever an earlier evaluate left in the page (a key listener, a
    field poll) dies with the old document before any secret is typed."""
    agent = lease_agent.LeaseAgent(profile_dir=tmp_path / "p", download_dir=tmp_path)
    order = []

    class Locator:
        def count(self):
            return 1

    class Frame:
        url = "https://login.example/"

        def is_detached(self):
            return False

    class Page:
        url = "https://login.example/"
        main_frame = Frame()
        frames = [main_frame]

        def reload(self, **kwargs):
            order.append("reload")

        def wait_for_timeout(self, ms):
            pass

    page = Page()
    monkeypatch.setattr(agent, "_need_page", lambda: page)
    monkeypatch.setattr(agent, "_login_target", lambda frame, spec: Locator())

    def fill(page_, frame, origin, field, credentials):
        order.append("fill")
        return {"authenticated": False, "reason": "stop-here"}

    monkeypatch.setattr(agent, "_fill_field", fill)
    monkeypatch.setattr(agent, "login_cleanup", lambda: {"cleaned": True})
    req = lease_agent.parse_login_request({
        "origin": "https://login.example", "function": "form-fill-submit",
        "args": {"fields": [{"target": {"kind": "name", "name": "password"},
                             "value": {"secret": "password"}}],
                 "submit": {"kind": "role", "role": "button", "name": "Sign in"}}})
    agent.login_submit(req, {"password": "pw"})
    assert order == ["reload", "fill"]


def test_evaluate_is_bounded_well_below_a_sign_in():
    assert validate_command({"op": "evaluate", "args": {"expression": "1", "timeout_ms": 30_000}})
    with pytest.raises(BadRequest):
        validate_command({"op": "evaluate", "args": {"expression": "1", "timeout_ms": 30_001}})



def test_tab_new_opens_selects_and_loads(tmp_path):
    a = _Page("A" * 32, "https://a.example/", visible=True)
    agent = _agent(tmp_path, [a], a)
    opened = agent.new_tab({"url": "https://b.example/", "timeout_ms": 1000})
    new = agent._context.pages[-1]
    assert opened == {"index": 1, "target_id": new.tid, "url": "https://b.example/"}
    assert agent.page is new and new.fronted


def test_tab_close_closes_the_selected_tab_and_follows_the_visible_one(tmp_path):
    a = _Page("A" * 32, "https://a.example/", visible=True)
    b = _Page("B" * 32, "https://b.example/")
    agent = _agent(tmp_path, [a, b], b)
    result = agent.close_tab({})
    assert b.closed and not a.closed
    assert result == {"closed": True, "open": 1, "current_url": "https://a.example/"}
    assert agent.page is a


def test_tab_close_by_index_and_target_id(tmp_path):
    a = _Page("A" * 32, "https://a.example/", visible=True)
    b = _Page("B" * 32, "https://b.example/")
    c = _Page("C" * 32, "https://c.example/")
    agent = _agent(tmp_path, [a, b, c], a)
    agent.close_tab({"index": 1})
    assert b.closed
    agent.close_tab({"target_id": "C" * 32})
    assert c.closed and not a.closed
    with pytest.raises(lease_agent.CommandError):
        agent.close_tab({"index": 3})
    with pytest.raises(lease_agent.CommandError):
        agent.close_tab({"target_id": "D" * 32})


def test_closing_the_last_tab_leaves_a_blank_one(tmp_path):
    a = _Page("A" * 32, "https://a.example/", visible=True)
    agent = _agent(tmp_path, [a], a)
    result = agent.close_tab({})
    assert a.closed
    assert result["open"] == 1 and result["current_url"] == "about:blank"


def test_notifications_reads_the_ring(tmp_path):
    a = _Page("A" * 32, "https://a.example/", visible=True)
    agent = _agent(tmp_path, [a], a)
    assert validate_command({"op": "notifications"})[1]["since"] == 0
    agent._notifications.add("Hi", '<a href="https://a.example/">a.example</a>\n\nthere')
    out = agent.run("notifications", validate_command({"op": "notifications"})[1])
    assert out["next"] == 1 and out["notifications"][0]["origin"] == "https://a.example"
    assert agent.run("notifications", {"since": 1, "timeout_ms": 1})["notifications"] == []


class _PermissionContext(_Context):
    def __init__(self, pages):
        super().__init__(pages)
        self.overrides = {}

    def grant_permissions(self, names, origin):
        # As Playwright does: the names are recorded before Chrome refuses one,
        # and every later grant for the origin sends them again.
        recorded = set(self.overrides.get(origin, [])) | set(names)
        self.overrides[origin] = sorted(recorded)
        if "no-such-thing" in recorded:
            raise RuntimeError("Unknown permission: no-such-thing")

    def clear_permissions(self):
        self.overrides = {}


def test_permission_grants_resets_and_survives_a_bad_name(tmp_path):
    a = _Page("A" * 32, "https://a.example/inbox", visible=True)
    agent = _agent(tmp_path, [a], a)
    agent._context = _PermissionContext([a])
    a.evaluate = lambda expression, names=None, isolated_context=True: {n: "granted" for n in names}
    grant = lambda **kw: agent.run("permission", validate_command(
        {"op": "permission", "args": {"action": "grant", **kw}})[1])
    out = grant(permissions=["notifications"])               # the selected tab's origin
    assert out == {"origin": "https://a.example", "granted": ["notifications"],
                   "state": {"notifications": "granted"}}
    grant(permissions=["geolocation"], origin="https://b.example")
    assert agent._context.overrides == {"https://a.example": ["notifications"],
                                        "https://b.example": ["geolocation"]}
    with pytest.raises(lease_agent.CommandError):
        grant(permissions=["no-such-thing"])
    assert agent._granted["https://a.example"] == {"notifications"}   # unchanged by the failure
    assert agent._context.overrides["https://a.example"] == ["notifications"]
    grant(permissions=["camera"])                            # a later grant still works
    assert agent._context.overrides["https://a.example"] == ["camera", "notifications"]
    agent.run("permission", validate_command({"op": "permission", "args": {"action": "reset"}})[1])
    assert agent._context.overrides == {"https://b.example": ["geolocation"]}
