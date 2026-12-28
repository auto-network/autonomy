"""Before anybody has set a dashboard up (tools/dashboard/first_setup.py).

Driven through the real server's middleware, with the refused routes taken
from its own route table: a route added tomorrow is covered.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import urllib.request

import pytest
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tools.dashboard import first_setup, plain_listener, server, unlock_routes
from tools.dashboard.dao import auth_db, identity_sessions
from tools.network.idkit import KeyPair

LAN = "https://192.168.1.20:8080"


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """A dashboard nobody has set up, with its own stores."""
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    (tmp_path / "orgs").mkdir(exist_ok=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("DASHBOARD_SESSION_SECRET_FILE", str(tmp_path / "session.secret"))
    monkeypatch.setenv("DASHBOARD_IDENTITY_SESSION_DB", str(tmp_path / "identity-sessions.db"))
    for name in ("DASHBOARD_MOCK", "DASHBOARD_AUTH", "GRAPH_ORG", first_setup.LOCAL_DOOR_ENV):
        monkeypatch.delenv(name, raising=False)
    state = tmp_path / "first-setup"
    state.mkdir(mode=0o700)
    monkeypatch.setattr(first_setup, "_state_dir", lambda: state)
    monkeypatch.setattr(first_setup, "active", True)
    monkeypatch.setattr(first_setup, "_wrong_codes", 0)
    unlock_routes._secret_cache.update({"path": None, "value": None})
    unlock_routes.bust_enforce_cache()
    identity_sessions.reset_for_tests()
    for name in ("_conn", "_conn_owner", "_opened"):  # put back afterwards
        monkeypatch.setattr(auth_db, name, None)
    auth_db.init_db(tmp_path / "auth.db")
    yield
    unlock_routes._secret_cache.update({"path": None, "value": None})
    unlock_routes.bust_enforce_cache()
    identity_sessions.reset_for_tests()
    GraphDB.close_all_pooled()


def _local(app):
    """What the plain listener does to a request."""
    async def marked(scope, receive, send):
        scope[first_setup.LOCAL_DOOR_KEY] = True
        await app(scope, receive, send)
    return marked


def _wide() -> TestClient:
    return TestClient(server.app, base_url=LAN, follow_redirects=False)


def _at_local_door(host="localhost") -> TestClient:
    return TestClient(_local(server.app), base_url=f"http://{host}", follow_redirects=False)


def _refused(response) -> bool:
    return (response.status_code == 302 and response.headers["location"] == first_setup.PAGE) or (
        response.status_code == 401 and response.headers.get("x-autonomy-unlock") == first_setup.PAGE)


def _routes(routes, prefix=""):
    for route in routes:
        if isinstance(route, Mount):
            yield prefix + route.path + "/x", ("GET",), route
            yield from _routes(route.routes or [], prefix + route.path)
        elif isinstance(route, Route):
            yield prefix + route.path, sorted(route.methods or ("GET", "POST")), route
        elif isinstance(route, WebSocketRoute):
            yield prefix + route.path, ("WEBSOCKET",), route


ALL = [(re.sub(r"\{[^}]*\}", "x", path), methods) for path, methods, _ in _routes(server.app.routes)]


def _set_up(client) -> None:
    from tools.dashboard.tests.test_unlock_routes import _store_identity
    _store_identity(client, KeyPair.generate())


# ── the wide listener ─────────────────────────────────────────────────


def test_every_route_but_the_ping_is_refused(fresh):
    client, reached = _wide(), []
    checked = 0
    for path, methods in ALL:
        for method in methods:
            if method == "WEBSOCKET" or path == "/api/ping":
                continue
            checked += 1
            if not _refused(client.request(method, path)):
                reached.append(f"{method} {path}")
    assert checked > 700
    assert reached == []
    assert client.get("/api/ping").status_code == 200


def test_every_web_socket_is_refused(fresh):
    sockets = [path for path, methods in ALL if methods == ("WEBSOCKET",)]
    assert sockets
    for client in (_wide(), _at_local_door()):
        for path in sockets:
            with pytest.raises(WebSocketDisconnect) as closed:
                with client.websocket_connect(path):
                    pass
            assert closed.value.code == 4401, path


@pytest.mark.parametrize("claimed", ["localhost", "127.0.0.1", "[::1]"])
def test_claiming_to_be_local_does_not_open_the_wide_listener(fresh, monkeypatch, claimed):
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
    client = _wide()
    for headers in ({"host": claimed}, {"host": claimed, "x-forwarded-for": "127.0.0.1"},
                    {"x-forwarded-host": claimed, "forwarded": f"for={claimed}"},
                    {"host": claimed, first_setup.LOCAL_DOOR_KEY: "true"}):
        assert _refused(client.get("/api/identity/status", headers=headers))


def test_the_page_says_what_to_do_and_how_to_get_a_code(fresh):
    client = _wide()
    page = client.get(first_setup.PAGE)
    assert page.status_code == 200
    assert first_setup.COMMAND in page.text
    # Clear where the code stands, in nobody's jargon.
    seen = re.sub(r"<style>.*?</style>|<script>.*?</script>", "", page.text, flags=re.S)
    assert "Look at the window where you installed Autonomy. Its last lines show it" in seen
    assert "container" not in seen and "docker ps" not in seen and "dashboard runs on" not in seen
    assert seen.index("<details>") < seen.index(first_setup.COMMAND) < seen.index("</details>")
    assert 'id="copy"' in seen and "</svg><!--/brand--> Autonomy</p>" in seen   # nobody types that line; whose page it is
    assert "location.hash" in page.text and "history.replaceState" in page.text
    assert not re.search(r"""(?:src|href)=["'](?!data:)""", page.text)  # nothing it needs is refused


# ── the code ──────────────────────────────────────────────────────────


def test_a_code_lets_one_browser_in_once(fresh):
    code = first_setup.new_code()
    assert re.fullmatch(rf"(?:[{first_setup.ALPHABET}]{{4}}-){{2}}[{first_setup.ALPHABET}]{{4}}", code)
    first, second = _wide(), _wide()
    assert first.post(first_setup.PAGE, json={"code": "AAAA-AAAA-AAAA"}).status_code == 403
    entered = first.post(first_setup.PAGE, json={"code": code.lower().replace("-", " ")})
    assert entered.status_code == 200
    cookie = entered.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie
    assert first.get("/api/identity/status").status_code == 200
    assert second.post(first_setup.PAGE, json={"code": code}).status_code == 403
    assert _refused(second.get("/api/identity/status"))
    # Another code for another browser: the first one is not let in any more.
    assert second.post(first_setup.PAGE, json={"code": first_setup.new_code()}).status_code == 200
    assert _refused(first.get("/api/identity/status"))


def test_a_code_runs_out_after_thirty_minutes(fresh, monkeypatch):
    code = first_setup.new_code()
    now = first_setup.time.time()
    monkeypatch.setattr(first_setup.time, "time", lambda: now + 30 * 60 + 1)
    assert first_setup.use_code(code) is None


def test_a_code_from_before_a_restart_does_not_work(fresh, capfd):
    old = first_setup.new_code()
    first_setup.on_start()
    printed = re.search(r"Your setup code: ([A-Z0-9-]{14}) ", capfd.readouterr().err).group(1)
    assert first_setup.use_code(old) is None
    assert first_setup.use_code(printed)


def test_a_dashboard_only_this_computer_reaches_names_no_address_for_others(fresh, monkeypatch, capfd):
    monkeypatch.setenv("AUTONOMY_DASHBOARD_BIND", "127.0.0.1")
    first_setup.on_start()
    said = capfd.readouterr().err
    assert "https://<this computer>" not in said and "only this computer reaches it" in said
    assert first_setup.use_code(re.search(r"Your setup code, if it asks for one: ([A-Z0-9-]{14}) ", said).group(1))
    monkeypatch.setenv("AUTONOMY_DASHBOARD_BIND", "")   # every interface
    first_setup.on_start()
    assert "https://<this computer>:8080/first-setup" in capfd.readouterr().err


def test_the_code_is_in_no_log(fresh, caplog):
    with caplog.at_level("DEBUG"):
        first_setup.on_start()
        code = first_setup.new_code()
        _wide().post(first_setup.PAGE, json={"code": "WRNG-WRNG-WRNG"})
        _wide().post(first_setup.PAGE, json={"code": code})
    assert code not in caplog.text and code.replace("-", "") not in caplog.text
    assert "1 wrong or expired codes" in caplog.text


def test_another_site_cannot_send_a_code(fresh):
    code = first_setup.new_code()
    sent = _wide().post(first_setup.PAGE, json={"code": code}, headers={"origin": "https://elsewhere.example"})
    assert sent.status_code == 403
    assert first_setup.use_code(code)


@pytest.mark.parametrize("body", [b"", b"[]", b"{}", b'{"code": 3}', b"x" * 5000])
def test_a_malformed_code_is_an_answer_not_a_crash(fresh, body):
    assert _wide().post(first_setup.PAGE, content=body).status_code in (400, 413)


def test_a_state_that_cannot_be_kept_lets_nobody_in(fresh, monkeypatch):
    client = _wide()
    assert client.post(first_setup.PAGE, json={"code": first_setup.new_code()}).status_code == 200

    def broken():
        raise PermissionError("no")
    monkeypatch.setattr(first_setup, "_state_dir", broken)
    assert _refused(client.get("/api/identity/status"))
    assert client.post(first_setup.PAGE, json={"code": "AAAA-AAAA-AAAA"}).status_code == 503


# ── the local door ────────────────────────────────────────────────────


def test_the_local_door_is_open_when_the_installer_checked_docker(fresh, monkeypatch):
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
    for host in ("localhost", "127.0.0.1:8088", "[::1]"):
        assert _at_local_door(host).get("/api/identity/status").status_code == 200


@pytest.mark.parametrize("bind", ["127.0.0.1", "::1"])
def test_an_address_only_this_computer_reaches_asks_for_no_code(fresh, monkeypatch, bind):
    """A page that nobody else can reach has no reason to ask."""
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
    monkeypatch.setenv(first_setup.BIND_ENV, bind)
    client = _wide()
    for name in ("localhost:8080", "127.0.0.1:8080", "[::1]:8080"):
        assert client.get("/api/identity/status", headers={"host": name}).status_code == 200, name
    # Handed on under another name (a tunnel, tailscale serve), it asks.
    for name in ("dashboard:8080", "box.tail1234.ts.net", "192.168.1.20:8080", "localhost.evil.test"):
        assert _refused(client.get("/api/identity/status", headers={"host": name})), name
    assert _refused(client.post("/api/identity/personal", json={},
                                headers={"host": "localhost:8080", "origin": "https://evil.test"}))


@pytest.mark.parametrize("mark", [
    "x-forwarded-for", "X-Forwarded-Host", "x-forwarded-proto", "forwarded", "via", "x-real-ip", "x-client-ip",
    "true-client-ip", "x-original-host", "cf-connecting-ip", "cf-ray", "cdn-loop", "tailscale-user-login",
    "Tailscale-Funnel-Request", "ngrok-skip-browser-warning"])
def test_what_a_proxy_on_this_computer_passes_on_is_asked_for_the_code(fresh, monkeypatch, mark):
    """nginx and ngrok call it "localhost" by themselves."""
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
    monkeypatch.setenv(first_setup.BIND_ENV, "127.0.0.1")
    for client, name in ((_wide(), "localhost:8080"), (_at_local_door(), "localhost")):
        assert client.get("/api/identity/status", headers={"host": name}).status_code == 200
        assert _refused(client.get("/api/identity/status", headers={"host": name, mark: "203.0.113.7"}))


@pytest.mark.parametrize("bind, checked, started", [
    ("", "checked", False), (None, "checked", False), ("0.0.0.0", "checked", False), ("192.168.1.20", "checked", False),
    ("127.0.0.1", "", False), ("127.0.0.1", "checked", True)])
def test_otherwise_its_own_port_asks_for_the_code(fresh, monkeypatch, bind, checked, started):
    from tools.dashboard.dao import auth_db

    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, checked)
    if bind is not None:
        monkeypatch.setenv(first_setup.BIND_ENV, bind)
    monkeypatch.setattr(auth_db, "any_session_started", lambda: started)
    assert _refused(_wide().get("/api/identity/status", headers={"host": "localhost:8080"}))


def test_the_local_door_asks_for_the_code_once_a_session_was_started(fresh, monkeypatch, capsys):
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
    auth_db.insert_service_token("a" * 64, "mcp")  # not a session
    assert _at_local_door().get("/api/identity/status").status_code == 200
    assert first_setup.main(["--installer"]) == 0
    assert re.fullmatch(r"[A-Z0-9-]{14} /\n", capsys.readouterr().out)

    auth_db.insert_token("b" * 64, "auto-1", "someorg")
    auth_db.revoke_token("auto-1")  # an ended one counts
    client = _at_local_door()
    assert _refused(client.get("/api/identity/status"))
    assert first_setup.main(["--installer"]) == 0
    code, path = capsys.readouterr().out.split()
    assert path == f"/first-setup#code={code}"
    assert client.post(first_setup.PAGE, json={"code": code}).status_code == 200
    assert client.get("/api/identity/status").status_code == 200


def test_a_session_list_that_cannot_be_read_asks_for_the_code(fresh, monkeypatch):
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")

    def broken():
        raise RuntimeError("unreadable")
    monkeypatch.setattr(auth_db, "any_session_started", broken)
    assert _refused(_at_local_door().get("/api/identity/status"))


@pytest.mark.parametrize("said", [None, "", "1", "true"])
def test_otherwise_the_local_door_asks_for_the_code(fresh, monkeypatch, said):
    if said is not None:
        monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, said)
    client = _at_local_door()
    assert _refused(client.get("/api/identity/status"))
    entered = client.post(first_setup.PAGE, json={"code": first_setup.new_code()})
    assert entered.status_code == 200
    assert "secure" not in entered.headers["set-cookie"].lower()  # Safari drops it on http
    assert client.get("/api/identity/status").status_code == 200


def test_the_local_door_answers_to_no_other_name(fresh, monkeypatch):
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
    for host in ("rebound.example", "localhost.example", "192.168.1.20", "dashboard:8081"):
        client = _at_local_door(host)
        assert client.get("/api/identity/status").status_code == 421
        assert client.post(first_setup.PAGE, json={"code": first_setup.new_code()}).status_code == 421


def test_another_site_cannot_use_the_open_local_door(fresh, monkeypatch):
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
    client = _at_local_door()
    for headers in ({"origin": "https://elsewhere.example"}, {"origin": "null"},
                    {"origin": "http://localhost:3000"}, {"sec-fetch-site": "cross-site"}):
        assert _refused(client.post("/api/identity/personal", json={}, headers=headers)), headers
    assert client.post("/api/identity/personal", json={},
                       headers={"origin": "http://localhost"}).status_code == 400


def test_the_plain_listener_marks_what_comes_in_by_it():
    seen = []

    async def app(scope, receive, send):
        seen.append(scope.get(first_setup.LOCAL_DOOR_KEY))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def run():
        sock = plain_listener.bind(0, "127.0.0.1")
        listener = await plain_listener.start(app, sock)
        try:
            await asyncio.to_thread(
                lambda: urllib.request.urlopen(f"http://127.0.0.1:{listener.port}/", timeout=5).read())
        finally:
            await listener.stop()
    asyncio.run(run())
    assert seen == [True]


# ── tokens ────────────────────────────────────────────────────────────


def _bearer(token):
    return {"authorization": f"Bearer {token}"}


def test_a_session_of_this_dashboard_and_the_dispatcher_get_through(fresh):
    digest = lambda token: hashlib.sha256(token.encode()).hexdigest()
    auth_db.insert_token(digest("session-token"), "auto-1", "someorg")
    dispatcher = [{"method": "POST", "path": "/api/monitor/deregister"}]
    auth_db.insert_scoped_service_token(
        digest("dispatcher-token"), "dispatcher-monitor", capabilities=dispatcher,
        application_scope="dispatcher-monitor", resource_audience="dashboard-local",
        source_approval_id="x", expires_at=None)
    auth_db.insert_scoped_service_token(
        digest("other-token"), "something-else", capabilities=dispatcher,
        application_scope="something-else", resource_audience="x",
        source_approval_id="x", expires_at=None)
    client = _wide()
    assert not _refused(client.get("/api/crosstalk/inbox", headers=_bearer("session-token")))
    assert not _refused(client.post("/api/monitor/deregister", json={}, headers=_bearer("dispatcher-token")))
    assert _refused(client.get("/api/identity/status", headers=_bearer("dispatcher-token")))
    assert _refused(client.post("/api/monitor/deregister", json={}, headers=_bearer("other-token")))
    assert _refused(client.get("/api/identity/status", headers=_bearer("made-up")))


def test_the_supervisor_announces_a_hand_over(fresh, monkeypatch):
    from tools.dashboard import reload_with_notice

    assert first_setup.RESTART_NOTICE == reload_with_notice._NOTICE_PATH
    assert first_setup.RESTART_TOKEN_HEADER.decode() == reload_with_notice._TOKEN_HEADER.lower()
    header = reload_with_notice._TOKEN_HEADER
    client = _wide()
    monkeypatch.delenv("DASHBOARD_RESTART_TOKEN", raising=False)
    assert _refused(client.post(first_setup.RESTART_NOTICE, json={}, headers={header: ""}))
    monkeypatch.setenv("DASHBOARD_RESTART_TOKEN", "the-supervisors")
    for headers in ({}, {header: ""}, {header: "made-up"}):
        assert _refused(client.post(first_setup.RESTART_NOTICE, json={}, headers=headers))
    held = {header: "the-supervisors"}
    assert client.post(first_setup.RESTART_NOTICE, json={"mode": "handoff"}, headers=held).status_code == 200
    assert _refused(client.get("/api/identity/status", headers=held))


# ── when it applies ───────────────────────────────────────────────────


def test_it_ends_when_somebody_sets_the_dashboard_up(fresh):
    client, stranger = _wide(), _wide()
    assert client.post(first_setup.PAGE, json={"code": first_setup.new_code()}).status_code == 200
    unused = first_setup.new_code()
    _set_up(client)
    assert first_setup.applies() is False
    status = client.get("/api/identity/status").json()
    assert status["first_setup"]["door"] == "code"
    assert client.get(first_setup.PAGE).headers["location"] == "/"
    # From here the sign-in page guards it, and neither the code nor the
    # browser it let in means anything.
    assert stranger.get("/").headers["location"].startswith("/unlock")
    assert first_setup.use_code(unused) is None
    client.cookies.delete(unlock_routes.SESSION_COOKIE)
    assert client.get("/").headers["location"].startswith("/unlock")
    assert first_setup.main([]) == 3


@pytest.mark.parametrize("local,door", [(True, "local"), (False, "open")])
def test_which_door_is_kept(fresh, monkeypatch, local, door):
    if local:
        monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
        client = _at_local_door()
    else:
        monkeypatch.setenv("DASHBOARD_AUTH", "off")
        client = _wide()
    _set_up(client)
    assert first_setup.recorded()["door"] == door


def test_no_session_can_write_how_it_was_set_up(fresh):
    from tools.graph import settings_ops
    with pytest.raises(settings_ops.ProtectedSettingError):
        settings_ops.upsert_by_key("autonomy.machine.first-setup", 1, "self",
                                   {"at": "2026-12-23T14:05:00Z", "door": "local"}, org="machine")


def test_a_set_up_begun_and_broken_off_counts_as_not_set_up(fresh, monkeypatch):
    client = _wide()
    assert client.post(first_setup.PAGE, json={"code": first_setup.new_code()}).status_code == 200
    assert client.post("/api/identity/personal", json={"display_name": "Alex"}).status_code == 400
    from tools.network import machine_boot

    class Invite:
        invite_id = "a" * 64
    machine_boot.mark_joining(Invite)
    unlock_routes.bust_enforce_cache()
    assert first_setup.applies() is True
    assert _refused(_wide().get("/api/identity/status"))


def test_a_store_that_cannot_be_read_stays_closed(fresh, monkeypatch):
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")

    def unreadable():
        raise RuntimeError("unreadable")
    monkeypatch.setattr(unlock_routes, "_personal_member", unreadable)
    unlock_routes.bust_enforce_cache()
    code = first_setup.new_code()
    assert first_setup.applies() is False
    for client in (_wide(), _at_local_door()):
        assert client.get("/").headers["location"].startswith("/unlock")
        client.post(first_setup.PAGE, json={"code": code})
        assert client.get("/").headers["location"].startswith("/unlock")
        assert client.get("/api/fleet").status_code in (401, 403, 404)
    assert first_setup.main([]) == 3


def test_an_enrolled_machine_is_answered_as_before(fresh, monkeypatch):
    """With the gate on or off, every GET page answers the same."""
    _set_up(_at_local_door_opened(monkeypatch))
    pages = [p for p, methods in ALL if "GET" in methods and not p.startswith(("/api/", "/static"))]
    assert pages

    def answers():
        client = _wide()
        return [(p, r.status_code, r.headers.get("location")) for p in pages
                for r in [client.get(p)]]
    with_it = answers()
    monkeypatch.setattr(first_setup, "active", False)
    assert with_it == answers()


def _at_local_door_opened(monkeypatch):
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
    return _at_local_door()


def test_a_restored_copy_forgets_how_it_was_set_up_and_still_refuses_a_second_set_up(fresh, monkeypatch):
    # A copy restored on another computer (the installer's --restore calls
    # forget_record()): the sign-in page no longer says "Set up on ..., on this
    # computer", and whether anybody may set it up depends on the identity, not
    # on that record: refused by every door.
    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, "checked")
    local = _at_local_door()
    _set_up(local)
    assert first_setup.recorded()["door"] == "local"
    assert first_setup.forget_record() is True
    assert first_setup.recorded() is None
    assert first_setup.forget_record() is False            # nothing left to forget
    assert first_setup.applies() is False
    assert "first_setup" not in local.get("/api/identity/status").json() or \
        not local.get("/api/identity/status").json()["first_setup"]
    # The local door, the wide listener, a code, the command: none sets it up again.
    assert local.get(first_setup.PAGE).headers["location"] == "/"
    stranger = _wide()
    assert stranger.get("/").headers["location"].startswith("/unlock")
    assert stranger.get(first_setup.PAGE).headers["location"] == "/"
    assert stranger.post(first_setup.PAGE, json={"code": first_setup.new_code()}).status_code != 200
    assert stranger.get("/").headers["location"].startswith("/unlock")
    assert first_setup.main([]) == 3


def test_the_installers_restore_forgets_the_record_in_a_data_folder_without_a_dashboard(tmp_path):
    # --restore fills a volume, then runs this with no dashboard and no network:
    # it says nothing and ends with 0, with the record there, gone, or never kept.
    import os
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if k not in ("AUTONOMY_DATA_ROOT", "AUTONOMY_ORGS_DIR")}
    def run(code):
        return subprocess.run([sys.executable, "-c", code], env={**env, "AUTONOMY_DATA_ROOT": str(tmp_path)},
                              capture_output=True, text=True, timeout=120)
    cli = [sys.executable, "-m", "tools.dashboard.first_setup", "--forget-record"]
    empty = tmp_path / "empty"
    empty.mkdir()
    done = subprocess.run(cli + [str(empty)], env=env, capture_output=True, text=True, timeout=120)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert list(empty.iterdir()) == []                      # nothing made where there was nothing
    assert run("from tools.dashboard import first_setup as f; f.record('local')").returncode == 0
    for _ in range(2):                                      # the second time there's nothing left
        done = subprocess.run(cli + [str(tmp_path)], env=env, capture_output=True, text=True, timeout=120)
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    seen = run("from tools.dashboard import first_setup as f; print(f.recorded())")
    assert seen.stdout.strip() == "None", seen.stderr
