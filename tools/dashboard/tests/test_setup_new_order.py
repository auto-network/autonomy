"""The set-up in its new order: a key before there is a password.

The browser's real ceremony code (static/js/ceremony/setup-hold.js and
network-onboarding.js, run by node) against the real server with all its
middleware: from the name to the saved password, and closed in between at
every place."""
from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import threading
import time
from types import SimpleNamespace
from pathlib import Path

import pytest
import uvicorn

from tools.dashboard import carried_hold, first_setup, identity_routes, server, start_again, unfinished_setup, unlock_routes
from tools.dashboard.tests.test_first_setup import _local, fresh  # noqa: F401 - fixture

BROWSER = Path(__file__).parent / "node_programs" / "setup_browser.mjs"
PASSWORD = "four plain words together"
HOLD = "autonomy.setup.hold"


class Browser:
    """One browser with its storage; :meth:`open` is one visit to the page."""

    def __init__(self, base: str):
        self.base, self.local, self.session, self.cookies, self.asked, self.url = base, {}, {}, {}, [], None
        self.disk = {}

    def open(self, *steps, **more):
        """Run *steps* on one page and return their answers."""
        steps = [step if isinstance(step, tuple) else (step, None) for step in steps]
        done = subprocess.run(["node", str(BROWSER)], capture_output=True, text=True, timeout=60, input=json.dumps(
            {"base": self.base, "local": self.local, "session": self.session, "disk": self.disk, "cookies": self.cookies, "steps": steps, **more}))
        assert done.returncode == 0, done.stderr[-3000:]
        out = json.loads(done.stdout)
        self.local, self.session, self.cookies, self.asked, self.url, self.disk = (
            out[k] for k in ("local", "session", "cookies", "asked", "url", "disk"))
        return [said.get("ok", said.get("error")) if "ok" in said or "error" in said else None for said in out["said"]]

    def close_tab(self):
        self.session = {}

    def forget_everything(self):
        self.local, self.session, self.cookies, self.disk = {}, {}, {}, {}


@pytest.fixture
def dashboard(fresh, tmp_path, monkeypatch):  # noqa: F811
    """The real app on a port of its own, reached as at the computer."""
    from tools import data_paths
    from tools.dashboard.dao import dashboard_db

    monkeypatch.setenv(first_setup.LOCAL_DOOR_ENV, first_setup.LOCAL_DOOR_CHECKED)
    monkeypatch.setattr(data_paths, "DATA_ROOT", tmp_path)
    dashboard_db.init_db(tmp_path / "dashboard.db")
    unfinished_setup.bust()
    ended = []
    monkeypatch.setattr(start_again, "ANSWER_WITHIN_S", 0.3)
    monkeypatch.setattr(start_again, "end_worker", lambda: (
        start_again.open_again(), unfinished_setup.begins_again(False), ended.append(True)))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(identity_routes, "_KEY_CHANGES", asyncio.Lock())        # it belongs to one loop, a dashboard's
    run = uvicorn.Server(uvicorn.Config(_local(server.app), port=port, log_level="error", lifespan="off"))
    thread = threading.Thread(target=run.run, daemon=True)
    thread.start()
    while not run.started:
        time.sleep(0.01)
    browser = Browser(f"http://localhost:{port}")
    browser.ended = ended
    yield browser
    run.should_exit = True
    thread.join(10)
    carried_hold.forget()
    if start_again._clock is not None:
        start_again._clock.cancel()             # it would end this process
    start_again.open_again()
    unfinished_setup.begins_again(False)
    unfinished_setup.bust()


def _key() -> str:
    return identity_routes._personal_member().payload["armored_private_key"]


def _begun(browser) -> None:
    (began,) = browser.open(("beginHeld", {"name": "Maya"}))
    assert isinstance(began, dict) and began["ok"] is True, (began, browser.asked)


def test_from_the_name_to_the_password(dashboard):
    _begun(dashboard)
    assert unfinished_setup.unfinished() and unfinished_setup.held(_key())
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", dashboard.local[HOLD]) and dashboard.session == {}
    state, code, stored, again = dashboard.open("heldState", "newRecovery", "storeRecovery", "newRecovery")
    assert state == {"state": "here", "name": "Maya", "recoverySaved": False, "atComputer": True, "codePage": False}
    assert code["printable"] and stored == again == {"saved": True}
    hold = dashboard.local[HOLD]
    saved, after = dashboard.open(("savePassword", PASSWORD), "heldState")
    assert saved == {"ok": True}, (saved, dashboard.asked)
    assert after["state"] == "finished" and not unfinished_setup.unfinished()
    assert HOLD not in dashboard.local and not start_again._folder().exists()
    assert _opens(PASSWORD) and not _opens(hold)


def _opens(password: str) -> bool:
    from tools.network.idkit.root_factor_policy import open_password_factor, parse_armored_envelope

    envelope = parse_armored_envelope(_key())
    assert [f["factor_id"] for f in envelope["factors"]] == ["password-1"]
    try:
        open_password_factor(envelope["root_pub"], envelope["factors"][0], password)
    except Exception:
        return False
    return True


# ── closed in between ─────────────────────────────────────────────────


def test_the_same_browser_goes_on_and_types_nothing(dashboard):
    _begun(dashboard)
    dashboard.close_tab()
    dashboard.cookies = {}                      # its sign-in ended, too
    state, saved = dashboard.open("heldState", ("savePassword", PASSWORD))
    assert state["state"] == "here" and saved == {"ok": True}, dashboard.asked


def test_a_code_shown_and_not_said_to_be_saved_is_never_stored(dashboard):
    _begun(dashboard)
    (first,) = dashboard.open("newRecovery")
    dashboard.close_tab()
    state, second = dashboard.open("heldState", "newRecovery")
    assert state["recoverySaved"] is False
    assert first["renewed"] is False and second["renewed"] is True and first["printable"] != second["printable"]


def test_another_browser_can_do_nothing_without_the_code(dashboard):
    _begun(dashboard)
    other = Browser(dashboard.base)
    state, link, saved, code = other.open(
        "heldState", "handOverLink", ("savePassword", PASSWORD), ("resumeWithRecovery", "not a code"))
    assert state["state"] == "elsewhere"
    assert link == saved == "The set-up was begun in another browser, or at another address in this one. Go on there."
    assert "recovery code" in code and unfinished_setup.held(_key())


def test_the_saved_code_goes_on_in_another_browser_and_the_first_one_is_out(dashboard):
    _begun(dashboard)
    code, _ = dashboard.open("newRecovery", "storeRecovery")
    other = Browser(dashboard.base)
    resumed, state, again = other.open(("resumeWithRecovery", code["printable"]), "heldState", "newRecovery")
    assert resumed == {"ok": True}, resumed
    assert state["state"] == "here" and state["recoverySaved"] and again == {"saved": True}
    assert dashboard.open("heldState")[0]["state"] == "elsewhere"
    assert other.open(("savePassword", PASSWORD))[0] == {"ok": True} and _opens(PASSWORD)


def test_a_browser_that_keeps_nothing_is_told_before_anything_is_made(dashboard):
    (said,) = _denied(dashboard)
    assert "can’t keep anything" in said and identity_routes._personal_member() is None


def _denied(browser):
    done = subprocess.run(["node", str(BROWSER)], capture_output=True, text=True, timeout=60, input=json.dumps(
        {"base": browser.base, "local": None, "session": None, "steps": [["beginHeld", {"name": "Maya"}]]}))
    assert done.returncode == 0, done.stderr[-2000:]
    return [json.loads(done.stdout)["said"][0]["error"]]


# ── answers that never arrive ─────────────────────────────────────────


def test_a_lost_answer_leaves_no_key_that_nobody_opens(dashboard):
    (began,) = dashboard.open(("beginHeld", {"name": "Maya"}), lose=["POST /api/identity/personal"])
    assert began["ok"] is True and dashboard.open("heldState")[0]["state"] == "here"


def test_a_password_stored_and_its_answer_lost_is_said_to_be_saved_at_the_next_try(dashboard):
    _begun(dashboard)
    lost, again = dashboard.open(("savePassword", PASSWORD), ("savePassword", PASSWORD),
                                 lose=["POST /api/identity/factor-policy/commit"])
    assert lost == "Failed to fetch" and again == {"ok": True} and _opens(PASSWORD)


def test_a_code_stored_and_its_answer_lost_counts_as_saved_at_the_next_try(dashboard):
    _begun(dashboard)
    code, lost, again = dashboard.open("newRecovery", "storeRecovery", "storeRecovery",
                                       lose=["POST /api/identity/factor-policy/commit"])
    assert lost == "Failed to fetch" and again == {"saved": True}
    assert Browser(dashboard.base).open(("resumeWithRecovery", code["printable"]))[0] == {"ok": True}


@pytest.mark.parametrize("password", ["short", "password1234", ""])
def test_a_refused_password_changes_nothing(dashboard, password):
    _begun(dashboard)
    (said,) = dashboard.open(("savePassword", password))
    assert isinstance(said, str) and unfinished_setup.held(_key())
    assert dashboard.open("heldState")[0]["state"] == "here"


def test_a_second_tap_makes_one_key(dashboard):
    _begun(dashboard)
    key = _key()
    assert dashboard.open(("beginHeld", {"name": "Maya"}))[0] == {"ok": True} and _key() == key


# ── what is answered meanwhile ────────────────────────────────────────


def test_every_route_not_named_is_refused(dashboard):
    from starlette.testclient import TestClient

    from tools.dashboard.tests.test_first_setup import ALL

    _begun(dashboard)
    client = TestClient(_local(server.app), base_url="http://localhost", follow_redirects=False)
    reached, refused = [], 0
    for path, methods in ALL:
        for method in methods:
            if method == "WEBSOCKET" or unfinished_setup.allows(method, path):
                continue
            unfinished_setup._seen.update(value=True, at=time.monotonic())
            answer = client.request(method, path, cookies=dashboard.cookies)
            if (answer.status_code == 303 and answer.headers["location"] == "/welcome"
                    or answer.status_code == 409 and (method == "HEAD" or answer.json().get("code") == unfinished_setup.ERROR)):
                refused += 1
            else:
                reached.append(f"{method} {path} {answer.status_code}")
    assert reached == [] and refused > 700


def test_the_list_names_routes_that_are_there():
    from tools.dashboard.tests.test_first_setup import ALL

    there = [(method, re.compile(re.escape(path).replace("x", "[^/]+") if path.endswith("/x") or "/x/" in path else re.escape(path)))
             for path, methods in ALL for method in methods]
    exact, shaped = unfinished_setup._allowed()
    named = exact | {(method, shape.pattern.replace("[^/]+", "x")) for method, shape in shaped}
    assert [one for one in named if not any(one[0] == method and path.fullmatch(one[1]) for method, path in there)] == []


def test_everything_a_sign_in_hands_over_is_let_through():
    """After a restart the hold signs in, and what the address runs on is
    handed over again. A refusal there is only a line in the report. One's own
    second computer (local-completion) has no unfinished set-up."""
    here = Path(server.__file__).parent / "static/js"
    phases = (here / "ceremony/signon-phases.js").read_text()
    signon = (here / "network-signon.mjs").read_text()
    prepared = signon[signon.index("async function prepareRootMaintenance("):signon.index("async function _adoptRegistryCheckpoint(")]
    posts = set(re.findall(r"url: '(/api/[^']+)'", phases + prepared)) | set(re.findall(r"\? '(/api/network/register)' : '(/api/network/renew)'", prepared)[0])
    assert "/api/network/serve-cert" in posts and "/api/network/renew" in posts
    left = {p for p in posts if not unfinished_setup.allows("POST", p)}
    assert left == {"/api/fleet/enrollment/local-completion", "/api/network/membership-checkpoint"}   # an organization's


def test_the_pages_switch_is_readable_and_no_other_setting(dashboard):
    """Unreadable reads as off: the set-up would change its order on the way."""
    import httpx

    _begun(dashboard)
    ask = {"cookies": dashboard.cookies, "timeout": 30}
    read = lambda set_id, key: httpx.get(f"{dashboard.base}/api/graph/settings-key/{set_id}", params={"key": key}, **ask).status_code  # noqa: E731
    assert read("dashboard.feature_flags", "onboarding.new_order") in (200, 404)
    assert read("autonomy.schema", "dashboard.feature_flags#1") in (200, 404)
    assert read("autonomy.workspace", "x") == read("autonomy.identity.personal", "default") == 409


def test_a_web_socket_and_a_finish_are_refused(dashboard):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    _begun(dashboard)
    client = TestClient(_local(server.app), base_url="http://localhost")
    client.cookies.update(dashboard.cookies)
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect("/ws/terminal"):
            pass
    assert closed.value.code == 4403
    for body in ({"finished": True}, {"org_step": "skipped"}):
        assert client.post("/api/onboarding/state", json=body, headers={"origin": "http://localhost"}).status_code == 409


# ── the key's own rule ────────────────────────────────────────────────


def test_the_hold_stands_alone_or_not_at_all():
    hold, other = {"factor_id": "hold"}, {"factor_id": "password-1"}
    unfinished_setup.no_longer_a_hold([hold])
    unfinished_setup.no_longer_a_hold([hold], before=[hold])
    unfinished_setup.no_longer_a_hold([other], before=[hold])
    for factors, before in (([hold, other], None), ([hold, other], [hold]), ([hold], [other])):
        with pytest.raises(ValueError):
            unfinished_setup.no_longer_a_hold(factors, before=before)


def test_nobody_puts_a_hold_into_a_finished_key(dashboard):
    from tools.network.idkit.root_factor_policy import create_password_factor, parse_armored_envelope

    _begun(dashboard)
    dashboard.open(("savePassword", PASSWORD))
    envelope = parse_armored_envelope(_key())
    factor, _seed = create_password_factor(envelope["root_pub"], "hold", "x" * 43, iterations=10000)
    import httpx
    said = httpx.post(dashboard.base + "/api/identity/factor-policy/preview", cookies=dashboard.cookies,
                      headers={"origin": dashboard.base}, json={
        "base_generation": envelope["generation"], "operations": [
            {"op": "enroll_password", "factor": factor, "access": True}]})
    assert said.status_code == 400 and "hold" in said.json()["error"], said.text


# ── beginning again ───────────────────────────────────────────────────


def test_begun_again_nobody_has_been_here(dashboard):
    from tools.graph.db import _org_db_path
    import sqlite3

    def rows(store):
        with sqlite3.connect(_org_db_path(store)) as conn:
            return sorted(conn.execute("SELECT set_id, key, payload FROM settings").fetchall())
    from tools.graph import settings_ops
    settings_ops.read_owned_set("autonomy.identity.personal", org=None)       # both stores are there
    settings_ops.read_owned_set("autonomy.machine.identity", org="machine")
    before = {store: rows(store) for store in start_again.STORES}
    _begun(dashboard)
    assert {store: rows(store) for store in start_again.STORES} != before
    other = Browser(dashboard.base)
    assert other.open("restartUnfinished")[0] == {"ok": True}, other.asked
    assert {store: rows(store) for store in start_again.STORES} == before
    assert not start_again._folder().exists()
    _wait_for_the_end(dashboard)
    assert dashboard.open("heldState")[0]["state"] == "none" and first_setup.applies()
    assert other.open(("beginHeld", {"name": "Noor"}), "heldState")[1]["name"] == "Noor"


def _wait_for_the_end(browser):
    """The worker ends (here: its stand-in is called), and the stores are free for the next."""
    import sqlite3

    from tools.graph.db import _org_db_path
    deadline = time.monotonic() + 10
    while not browser.ended and time.monotonic() < deadline:
        time.sleep(0.02)
    assert browser.ended
    for store in start_again.STORES:
        conn = sqlite3.connect(_org_db_path(store), timeout=1)
        conn.execute("BEGIN IMMEDIATE")
        conn.close()


def _again(browser, headers=None):
    import httpx
    return httpx.post(browser.base + "/api/identity/unfinished/start-again", json={"start_again": True},
                      headers={"origin": browser.base, **(headers or {})}, cookies=browser.cookies, timeout=30)


def test_a_finished_account_never_begins_again_also_from_an_old_page(dashboard):
    _begun(dashboard)
    old = Browser(dashboard.base)
    old.cookies = dict(dashboard.cookies)
    copies = start_again._folder()
    assert (copies / "personal.db").stat().st_mode & 0o077 == 0 and copies.stat().st_mode & 0o077 == 0
    dashboard.open(("savePassword", PASSWORD))
    assert not copies.exists()
    key = _key()
    assert _again(old).status_code == 409 and _key() == key and _opens(PASSWORD)


@pytest.mark.parametrize("made", ["session", "organization", "passkey"])
def test_something_made_here_is_never_put_back(dashboard, monkeypatch, made):
    _begun(dashboard)
    key = _key()
    with monkeypatch.context() as since:
        _make(since, made)
        with pytest.raises(start_again.Refused):
            start_again.start_again()
    assert _key() == key
    # Nothing was changed, so the set-up goes on.
    assert dashboard.open("heldState", ("savePassword", PASSWORD))[1] == {"ok": True}


def _make(monkeypatch, made):
    from tools.dashboard.dao import auth_db

    if made == "session":
        auth_db.insert_token("1" * 64, "a-new-session", None)
    elif made == "organization":
        monkeypatch.setattr(server, "_collaborative_orgs", lambda: ["acme"])
    else:
        monkeypatch.setattr(identity_routes, "_passkey_rows", lambda: [SimpleNamespace(key="a-new-one")])


def test_whoever_signed_in_with_the_hold_is_out_once_it_is_gone(dashboard, monkeypatch):
    from tools.dashboard import remote_access, session_handoff

    _begun(dashboard)
    monkeypatch.setattr(remote_access, "current", lambda: {"mode": "autonomy", "origin": "https://home.maya.example"})
    there = Browser(dashboard.base)                 # the same person at the final address
    there.local = dict(dashboard.local)
    _code, _stored, link = there.open("newRecovery", "storeRecovery", "handOverLink")
    assert _signed_in(dashboard) and _signed_in(there)
    assert there.open(("savePassword", PASSWORD)) == [{"ok": True}]
    assert _signed_in(there) and not _signed_in(dashboard)
    token = link.partition("#t=")[2].partition("&")[0]
    assert token and session_handoff.redeem(token, "home.maya.example") is None


def test_the_first_browser_is_out_once_the_code_was_used_elsewhere(dashboard):
    _begun(dashboard)
    code, _stored = dashboard.open("newRecovery", "storeRecovery")      # a change, too, but not of the hold
    assert _signed_in(dashboard)
    other = Browser(dashboard.base)
    assert other.open(("resumeWithRecovery", code["printable"])) == [{"ok": True}]
    assert _signed_in(other) and not _signed_in(dashboard) and other.open("heldState")[0]["state"] == "here"


def test_a_photo_goes_with_the_set_up_it_was_chosen_in(dashboard, tmp_path):
    from tools.graph import ops

    def attach(name, text):
        (tmp_path / name).write_text(text)
        return start_again.Path(ops.attach_file(str(tmp_path / name), org="personal")["file_path"])
    before = attach("before.webp", "before")
    _begun(dashboard)
    photo = attach("photo.webp", "a photo")
    assert photo.is_file() and before.is_file()
    start_again.start_again()
    assert not photo.exists() and before.is_file()


def test_how_auto_looks_and_sounds_is_kept_before_the_password_and_goes_when_it_begins_again(dashboard):
    import httpx
    from tools.dashboard import auto_choice

    _begun(dashboard)
    pip = {"figure": "flame", "voice": "pip"}
    answer = httpx.put(f"{dashboard.base}/api/auto/choice", json=pip, cookies=dashboard.cookies,
                       headers={"origin": dashboard.base}, timeout=30)
    assert answer.status_code == 200 and auto_choice.read() == {**pip, "aloud": False}
    start_again.start_again()
    assert auto_choice.read() == {"figure": "", "voice": "", "aloud": False}


@pytest.mark.parametrize("what", ["the photos", "the ticket", "the connections"])
def test_what_cannot_be_looked_for_keeps_nobody_from_beginning_again(dashboard, monkeypatch, what):
    import sqlite3

    from tools.dashboard import link_serving_supervisor
    from tools.graph.db import _org_db_path

    _begun(dashboard)

    def broken(*_a, **_kw):
        raise sqlite3.OperationalError("broken")
    if what == "the photos":
        with sqlite3.connect(_org_db_path("personal")) as conn:
            conn.execute("DROP TABLE attachments")
    elif what == "the ticket":
        monkeypatch.setattr(start_again, "_ticket", broken)
    else:
        monkeypatch.setattr(link_serving_supervisor, "get_supervisor", broken)
    start_again.start_again()
    _wait_for_the_end(dashboard)
    assert identity_routes._personal_member() is None


def test_while_it_begins_again_only_the_waiting_page_is_answered(dashboard):
    import httpx

    _begun(dashboard)
    unfinished_setup.begins_again(True)
    get = lambda path: httpx.get(dashboard.base + path, cookies=dashboard.cookies, timeout=30).status_code  # noqa: E731
    assert [get(p) for p in ("/api/ping", "/api/identity/status", "/welcome", "/static/js/schemas.js")] == [200] * 4
    for path in ("/api/identity/personal", "/api/orgs", "/api/network/remote-access/status", "/summary"):
        assert get(path) == 409, path
    for path in ("/api/identity/factor-policy/commit", "/api/identity/unlock/password", "/api/network/remote-access/publish"):
        said = httpx.post(dashboard.base + path, json={}, cookies=dashboard.cookies, headers={"origin": dashboard.base}, timeout=30)
        assert (said.status_code, said.json()["error"]) == (409, "The set-up is beginning again."), path


def test_a_tab_left_open_is_told_that_it_was_begun_again(dashboard):
    _begun(dashboard)
    old = Browser(dashboard.base)
    old.local, old.cookies = dict(dashboard.local), dict(dashboard.cookies)
    assert _again(dashboard).status_code == 200
    _wait_for_the_end(dashboard)
    assert old.open(("savePassword", PASSWORD)) == [
        "Your password wasn\u2019t saved. Setup was started over. Reload this page to continue."]


def test_a_second_tap_waits_for_the_first_and_does_nothing(dashboard, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from tools.dashboard import own_name

    _begun(dashboard)
    given = []
    monkeypatch.setattr(start_again, "ANSWER_WITHIN_S", 30.0)
    monkeypatch.setattr(own_name, "give_back", lambda **_kw: (time.sleep(0.5), given.append(True), "free")[2])
    with ThreadPoolExecutor(2) as pool:
        said = [a.json() for a in pool.map(lambda _: _again(dashboard), range(2))]
    assert sorted(a["name"] for a in said) == ["free", "none"] and all(a["ok"] for a in said) and given == [True]


@pytest.mark.parametrize("ask", ["post_personal", "post_factor_policy_commit"])
def test_whoever_waited_for_a_turn_meanwhile_is_refused(ask):
    """Let through before the mark was set, and the turn came after it."""
    from starlette.requests import Request

    async def nothing():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def both():
        turn = asyncio.Lock()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(identity_routes, "_KEY_CHANGES", turn)
            await turn.acquire()
            waits = asyncio.create_task(getattr(identity_routes, ask)(
                Request({"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}, nothing)))
            await asyncio.sleep(0.05)
            assert not waits.done()
            unfinished_setup.begins_again(True)
            turn.release()
            return await waits
    try:
        said = asyncio.run(both())
    finally:
        unfinished_setup.begins_again(False)
    assert said.status_code == 409 and json.loads(said.body)["code"] == unfinished_setup.BEGINS_AGAIN


def test_a_line_that_breaks_in_the_middle_holds_up_nobody(dashboard):
    port = int(dashboard.base.rpartition(":")[2])
    _begun(dashboard)
    cookies = "; ".join(f"{k}={v}" for k, v in dashboard.cookies.items())
    with socket.create_connection(("localhost", port), 10) as half:
        half.sendall((f"POST /api/identity/factor-policy/commit HTTP/1.1\r\nHost: localhost:{port}\r\nOrigin: {dashboard.base}\r\n"
                      f"Cookie: {cookies}\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n{{").encode())
        time.sleep(0.5)
        assert dashboard.open(("savePassword", PASSWORD)) == [{"ok": True}]


def test_it_begins_again_only_at_the_computer(dashboard):
    _begun(dashboard)
    assert _again(dashboard, {"x-forwarded-for": "10.0.0.9"}).status_code == 403
    assert _again(dashboard, {"origin": "https://elsewhere.example"}).status_code == 403
    assert unfinished_setup.held(_key())


def test_the_ticket_for_a_name_given_back_stays_on_this_computer(dashboard, monkeypatch):
    kept = [(1, "self", {"ticket": "t"})]
    written = []
    from tools.graph import settings_ops
    real = settings_ops.upsert_by_key
    _begun(dashboard)
    monkeypatch.setattr(start_again, "_ticket", lambda: kept)
    monkeypatch.setattr(settings_ops, "upsert_by_key", lambda set_id, *a, **k: written.append((set_id, *a)) if set_id == start_again.TICKET_SET else real(set_id, *a, **k))
    start_again.start_again()
    start_again.open_again()
    assert written == [(start_again.TICKET_SET, 1, "self", {"ticket": "t"})]


def test_until_the_worker_ends_nothing_of_the_old_key_can_be_written(dashboard, monkeypatch):
    """What still runs in the old worker holds the old key in memory."""
    import sqlite3

    from tools.graph.db import _org_db_path

    _begun(dashboard)
    key = _key()
    monkeypatch.setattr(start_again, "ANSWER_WITHIN_S", 30.0)
    start_again.start_again()
    try:
        for store in start_again.STORES:
            late = sqlite3.connect(_org_db_path(store), timeout=0.1)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                late.execute("DELETE FROM settings")
            assert not late.execute("SELECT 1 FROM settings WHERE payload LIKE ?", (f"%{key[60:120]}%",)).fetchone()
            late.close()
    finally:
        start_again.open_again()


def test_the_name_given_back_can_be_taken_again_after_every_start_again(dashboard, monkeypatch):
    """Its ticket is all that outlives the old set-up, and stays the same."""
    from tools.dashboard import own_name

    asked = []
    monkeypatch.setattr(own_name, "_own_label", lambda: "maya12")
    monkeypatch.setattr(own_name, "_try", lambda op, name, wait_s, **args: (
        asked.append((op, args.get("ticket"))), {"can": True, "given_back": "ticket" in args})[1])
    for _ in range(2):
        _begun(dashboard)
        assert start_again.name_after() == "free" == start_again.start_again()
        start_again.open_again()
        assert identity_routes._personal_member() is None
        dashboard.forget_everything()
    (ticket,) = own_name._tickets().values()
    assert asked == [("serve.name.give-back", None), ("serve.name.give-back", ticket)] * 2


def test_what_slipped_in_after_the_copies_were_put_back_goes_too(dashboard, monkeypatch):
    from tools.graph import settings_ops

    _begun(dashboard)
    real, slipped = start_again._shut_the_stores, []

    def late_write_first():
        if not slipped:
            slipped.append(True)
            with settings_ops.identity_write_context():
                settings_ops.upsert_by_key("autonomy.identity.personal", 1, "default", {
                    **before, "display_name": "Old"}, org=None)
        real()
    before = dict(identity_routes._personal_member().payload)
    monkeypatch.setattr(start_again, "_shut_the_stores", late_write_first)
    start_again.start_again()
    start_again.open_again()
    assert slipped and identity_routes._personal_member() is None


def test_the_folders_a_container_has_mounted_are_emptied_and_stay_the_same(tmp_path, monkeypatch):
    """A running container keeps the folder it was given: a removed one would
    leave the gate without its files for the next person's address."""
    from tools.dashboard import link_serving_supervisor, passkey_gate, service_certificate

    folders = [tmp_path / name for name in ("gate", "certificates", "key")]
    for folder in folders:
        (folder / "personas" / "old").mkdir(parents=True)
        for path in ("gate.json", ".hidden", "personas/old/tls.key"):
            (folder / path).write_text("old")
    monkeypatch.setattr(passkey_gate, "runtime_dir", lambda: folders[0])
    monkeypatch.setattr(service_certificate, "PERSONA_CERT_ROOT", folders[1])
    monkeypatch.setattr(link_serving_supervisor, "_serving_key_ramfs_dir", lambda: folders[2])
    monkeypatch.setattr(unlock_routes, "_clear_vault_snapshot", lambda: None)
    before = [folder.stat().st_ino for folder in folders]
    held = [os.open(folder, os.O_RDONLY) for folder in folders]     # as a mount holds it
    try:
        start_again._forget_in_memory()
        assert [folder.stat().st_ino for folder in folders] == before
        assert [os.listdir(folder) for folder in held] == [[], [], []]
        (folders[0] / "gate.json").write_text("new")
        assert os.listdir(held[0]) == ["gate.json"]
    finally:
        for folder in held:
            os.close(folder)
    folders[1].rmdir()
    start_again._forget_in_memory()                                 # one that never was is no trouble


def test_what_cannot_be_removed_does_not_keep_the_rest(tmp_path, monkeypatch):
    for path in ("a", "b", "old/a", "old/b", "z"):
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text("old")
    real = os.unlink

    def unlink(path, **kw):
        if os.path.basename(path) == "a":
            raise PermissionError("kept")
        real(path, **kw)
    monkeypatch.setattr(os, "unlink", unlink)
    with pytest.raises(ExceptionGroup) as said:
        start_again._empty(tmp_path)
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")) == ["a", "old", "old/a"]
    assert len(said.value.exceptions) >= 2


# ── two at once, and what an old tab still has ────────────────────────


def test_two_tabs_confirm_at_once_and_one_key_is_made(dashboard, monkeypatch):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor

    import httpx

    keep = start_again.keep
    monkeypatch.setattr(start_again, "keep", lambda: (keep(), time.sleep(0.3)))

    bodies = [_sealed_with_hold("Maya"), _sealed_with_hold("Maya")]
    with ThreadPoolExecutor(2) as pool:
        said = list(pool.map(lambda b: httpx.post(dashboard.base + "/api/identity/personal", json=b, timeout=30,
                                                  headers={"origin": dashboard.base}), bodies))
    assert sorted(r.status_code for r in said) == [200, 409], [r.text for r in said]
    said = [r.status_code for r in said]
    assert _key() == bodies[said.index(200)]["armored_private_key"]
    with sqlite3.connect(start_again._folder() / "personal.db") as copy:
        assert not copy.execute("SELECT 1 FROM settings WHERE set_id = ?", (start_again.IDENTITY_SET,)).fetchone()


def _sealed_with_hold(name):
    from tools.network.idkit import KeyPair
    from tools.network.idkit.root_factor_policy import mint_password_armor

    pair = KeyPair.generate()
    return {"display_name": name, "root_pub": pair.public_hex, "delegate_audited_public_key": "ab" * 32,
            "armored_private_key": mint_password_armor(pair, "h" * 43, factor_id="hold", iterations=10000)}


def test_an_old_hold_in_the_tab_is_never_in_the_way(dashboard):
    _begun(dashboard)
    code, _ = dashboard.open("newRecovery", "storeRecovery")
    tab = Browser(dashboard.base)
    tab.session = {HOLD: "o" * 43}
    resumed, state = tab.open(("resumeWithRecovery", code["printable"]), "heldState")
    assert resumed == {"ok": True} and state["state"] == "here" and HOLD not in tab.session
    tab.session = {HOLD: "o" * 43}
    assert tab.open("restartUnfinished")[0] == {"ok": True}
    tab.session = {HOLD: "o" * 43}
    began, state = tab.open(("beginHeld", {"name": "Noor"}), "heldState")
    assert began["ok"] is True and state["state"] == "here"


# ── a server without a screen ─────────────────────────────────────────


def test_a_code_from_the_server_counts_as_much_as_sitting_there(dashboard, capsys):
    from starlette.testclient import TestClient

    from tools.dashboard.tests.test_first_setup import LAN

    _begun(dashboard)
    laptop = TestClient(server.app, base_url=LAN, follow_redirects=False)
    assert laptop.get("/api/identity/status").json()["setup"] == {
        "unfinished": True, "at_computer": False, "code_page": True, "recovery_saved": False, "locked": False}
    again = {"json": {"start_again": True}, "headers": {"origin": LAN}}
    assert laptop.post("/api/identity/unfinished/start-again", **again).status_code == 403
    assert laptop.get("/first-setup").status_code == 200
    assert first_setup.main([]) == 0
    code = capsys.readouterr().out.strip()
    assert laptop.post("/first-setup", json={"code": code}, headers={"origin": LAN}).status_code == 200
    setup = laptop.get("/api/identity/status").json()["setup"]
    assert setup["at_computer"] is True and setup["code_page"] is False
    assert laptop.post("/api/identity/unfinished/start-again", **again).status_code == 200


def test_a_finished_account_takes_no_code(dashboard):
    from starlette.testclient import TestClient

    from tools.dashboard.tests.test_first_setup import LAN

    _begun(dashboard)
    dashboard.open(("savePassword", PASSWORD))
    assert first_setup.main([]) == 3
    laptop = TestClient(server.app, base_url=LAN, follow_redirects=False)
    assert laptop.get("/first-setup").status_code == 303


def test_begun_again_and_the_answer_lost_it_is_still_done(dashboard):
    _begun(dashboard)
    assert dashboard.open("restartUnfinished", lose=["POST /api/identity/unfinished/start-again"])[0] == {"ok": True}
    assert identity_routes._personal_member() is None
    assert _again(dashboard).json() == {"ok": True, "name": "none"}


# ── a password that nobody has is asked for nowhere ───────────────────


def test_without_a_password_every_page_leads_to_where_the_set_up_goes_on(dashboard):
    """Another browser, or this one without its sign-in: it gets the page
    that says where the set-up was begun, whatever address it was given."""
    import httpx

    _begun(dashboard)
    ask = lambda path, **kw: httpx.request(kw.pop("method", "GET"), dashboard.base + path, headers={"origin": dashboard.base}, timeout=30, **kw)  # noqa: E731
    pages = ("/summary", "/sessions", "/session/one?x=1", "/unlock", "/unlock?next=%2Fsummary")
    for cookies in ({}, dashboard.cookies):
        for path in pages:
            there = ask(path, cookies=cookies)
            assert (there.status_code, there.headers["location"]) == (303, "/welcome"), path
        assert ask("/welcome", cookies=cookies).status_code == 200              # and there it ends
    assert ask("/summary", method="HEAD").headers["location"] == "/welcome"
    for path, method in (("/pages/summary", "GET"), ("/sessions", "POST"), ("/api/identity/passkey/register", "POST")):
        refused = ask(path, method=method)
        assert refused.status_code == 409 and refused.json()["code"] == unfinished_setup.ERROR, path
        assert "x-autonomy-unlock" not in refused.headers                       # a program led to /unlock would come back here
    other = Browser(dashboard.base)
    assert other.open("heldState")[0]["state"] == "elsewhere"

    assert dashboard.open(("savePassword", PASSWORD)) == [{"ok": True}]
    for path in ("/summary", "/sessions"):                                      # at once
        assert ask(path).headers["location"].startswith("/unlock?next=")
    assert ask("/unlock").status_code == 200 and "location" not in ask("/unlock").headers
    assert ask("/pages/summary").headers["x-autonomy-unlock"] == "/unlock"


def test_a_second_computer_that_finishes_its_joining_there_is_not_sent_away(dashboard):
    import httpx

    _begun(dashboard)
    assert httpx.get(dashboard.base + "/unlock?fleet=1&next=%2Fwelcome", timeout=30).status_code == 200


# ── "Your address is ready.": into the address, not signed in ─────────


def test_that_link_is_made_for_who_is_signed_in_and_leads_to_the_password(dashboard, monkeypatch):
    import httpx

    from tools.dashboard import remote_access, session_handoff

    _begun(dashboard)
    dashboard.open(("savePassword", PASSWORD))
    monkeypatch.setattr(remote_access, "current", lambda: {"mode": "autonomy", "origin": "https://home.maya.example"})
    address = dashboard.base + "/api/network/remote-access/handoff"
    ask = {"headers": {"origin": dashboard.base}, "timeout": 30}
    assert httpx.post(address, json={"sign_in": False}, **ask).status_code == 401
    assert httpx.post(address, json={"sign_in": True}, cookies=dashboard.cookies, **ask).status_code == 400
    link = dashboard.open("openAddress")[0]
    token = link.partition("#t=")[2]
    assert link.startswith("https://home.maya.example/oauth2/handoff#t=") and "h=" not in link
    assert session_handoff.redeem(token, "home.maya.example")["sign_in"] is False
    # Behind the gate they stand as anybody without a sign-in does.
    gate_only = {"autonomy_gate": "x"}
    assert httpx.get(dashboard.base + "/api/orgs", cookies=gate_only, **ask).status_code == 401
    assert httpx.get(dashboard.base + "/summary", cookies=gate_only, **ask).headers["location"].startswith("/unlock")
    outside = Browser(dashboard.base)
    assert outside.open("heldState")[0]["state"] == "finished" and "autonomy_dashboard_session" not in outside.cookies


def test_the_hold_is_on_the_disk_before_the_key_is_stored(dashboard):
    """The computer is switched off right after the choice: a browser has not
    written its localStorage by then."""
    (lost,) = dashboard.open(("beginHeld", {"name": "Maya"}), drop=["POST /api/identity/personal"])
    assert "ok" not in lost and len(dashboard.disk) == 1 and identity_routes._personal_member() is None
    _begun(dashboard)
    dashboard.local, dashboard.session, dashboard.cookies = {}, {}, {}
    (state,) = dashboard.open("heldState")
    assert state["state"] == "here" and dashboard.local[HOLD] in dashboard.disk
    assert dashboard.open(("savePassword", PASSWORD)) == [{"ok": True}]
    assert dashboard.local == dashboard.disk == {}


def test_a_browser_without_a_database_goes_on_as_it_can(dashboard):
    dashboard.disk = None
    _begun(dashboard)
    assert dashboard.open("heldState", ("savePassword", PASSWORD))[1] == {"ok": True} and _opens(PASSWORD)


def test_only_a_hold_that_does_not_fit_means_another_browser(dashboard):
    _begun(dashboard)
    assert dashboard.open("heldState", no_crypto=True)[0] == "crypto is away"
    assert dashboard.open("heldState")[0]["state"] == "here"


def test_on_a_tailnet_the_link_leads_to_the_page_with_the_hold(dashboard, monkeypatch):
    """No sign-in can be carried there, and nothing is tried from outside."""
    from tools.dashboard import remote_access

    _begun(dashboard)
    origin = "https://maya.example-net.ts.net"
    monkeypatch.setattr(remote_access, "stored", lambda: {"mode": "tailscale", "origin": origin, "recorded": True})
    (link,) = dashboard.open("handOverLink")
    assert re.fullmatch(re.escape(origin) + r"/welcome#h=[A-Za-z0-9_-]{43}", link) and dashboard.local[HOLD] not in link
    assert not [route for route in dashboard.asked if "handoff" in route]
    # Finished: the address alone; one signs in there with the password.
    assert dashboard.open(("savePassword", PASSWORD), "openAddress")[1] == f"{origin}/"
    assert not [route for route in dashboard.asked if "handoff" in route]


@pytest.mark.parametrize("asked", ["looks", "goes to the address", "saves the code", "saves the password", "types the code"])
def test_after_the_computer_was_restarted_the_vault_opens_too(dashboard, monkeypatch, asked):
    """The browser's sign-in outlives it, the open vault doesn't."""
    from tools.dashboard import remote_access
    from tools.graph import settings_ops

    def restart():
        settings_ops.set_personal_delegate_audited_key(None)
        assert _signed_in(dashboard) and not settings_ops.personal_delegate_audited_is_warm()
    monkeypatch.setattr(settings_ops, "_personal_delegate_audited_key", None)
    monkeypatch.setattr(remote_access, "stored", lambda: {"mode": "tailscale", "origin": "https://maya.example-net.ts.net", "recorded": True})
    _begun(dashboard)
    code, _saved = dashboard.open("newRecovery", "storeRecovery") if asked == "types the code" else (None, None)
    restart()
    browser = dashboard
    if asked == "types the code":
        browser = Browser(dashboard.base)
        browser.cookies = dict(dashboard.cookies)       # signed in once, without the hold
        assert browser.open("heldState")[0]["state"] == "elsewhere" and not settings_ops.personal_delegate_audited_is_warm()
    said = browser.open(*{"looks": ["heldState"], "goes to the address": ["handOverLink"], "saves the code": ["newRecovery", "storeRecovery"],
                          "saves the password": [("savePassword", PASSWORD)],
                          "types the code": [("resumeWithRecovery", (code or {}).get("printable"))]}[asked])
    assert "request failed" not in str(said) and settings_ops.personal_delegate_audited_is_warm(), (said, browser.asked)


def test_a_vault_that_stays_shut_is_not_asked_at_every_look(dashboard, monkeypatch):
    from tools.graph import settings_ops

    _begun(dashboard)
    monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: False)
    dashboard.open("heldState", "heldState", "heldState")
    assert dashboard.asked.count("POST /api/identity/unlock/password 200") == 1


def test_a_page_left_open_overnight_goes_on(dashboard, monkeypatch):
    from tools.dashboard import remote_access

    _begun(dashboard)
    monkeypatch.setattr(remote_access, "current", lambda: {"mode": "autonomy", "origin": "https://home.maya.example"})
    monkeypatch.setattr(remote_access, "stored", lambda: {"mode": "autonomy", "origin": "https://home.maya.example", "recorded": True})
    night, hold = "the sign-in runs out", dashboard.local[HOLD]
    _code, link, stored, saved = dashboard.open(
        "newRecovery", night, "handOverLink", night, "storeRecovery", night, ("savePassword", PASSWORD))
    assert re.fullmatch(r"https://home\.maya\.example/oauth2/handoff#t=[^&]+&h=[A-Za-z0-9_-]{43}", link) and hold not in link
    assert stored == {"saved": True} and saved == {"ok": True} and _opens(PASSWORD), dashboard.asked


def _link(dashboard, monkeypatch) -> str:
    """What the computer's browser opens at a Tailnet, led to this test's app."""
    from tools.dashboard import remote_access

    monkeypatch.setattr(remote_access, "stored", lambda: {"mode": "tailscale", "origin": "https://maya.example-net.ts.net", "recorded": True})
    return dashboard.base + dashboard.open("handOverLink")[0].partition(".ts.net")[2]


def test_the_first_question_at_the_final_address_already_knows_the_hold(dashboard, monkeypatch):
    """At a Tailnet the link leads straight to the page, and no sign-in comes along."""
    _begun(dashboard)
    there = Browser(dashboard.base)
    url = _link(dashboard, monkeypatch).replace("/welcome#", "/welcome?a=1#step&")
    (looks,) = there.open("two looks at once", url=url)
    assert [look["state"] for look in looks] == ["here", "here"]
    assert there.session == dashboard.local and there.local == {}
    assert there.url == f"{dashboard.base}/welcome?a=1#step" and "autonomy_dashboard_session" in there.cookies
    # Opened in the browser that has it for good, the link doesn't make it the tab's.
    kept = dict(dashboard.local)
    assert dashboard.open("heldState", url=_link(dashboard, monkeypatch))[0]["state"] == "here"
    assert (dashboard.local, dashboard.session) == (kept, {})
    # Loaded anew the tab still has it.
    assert there.open("heldState", ("savePassword", PASSWORD))[1] == {"ok": True} and _opens(PASSWORD)


def test_a_second_look_never_takes_the_hold_for_the_key_of_a_link(dashboard, monkeypatch):
    """The first one has put the hold in the key's place by the time the second goes on."""
    _begun(dashboard)
    there = Browser(dashboard.base)
    looks, after = there.open("two looks, the disk slower for the second", "heldState", url=_link(dashboard, monkeypatch))
    assert [look["state"] for look in (*looks, after)] == ["here"] * 3
    assert there.session == dashboard.local
    assert sum("carry/take" in asked for asked in there.asked) == 1


def test_a_link_never_carries_the_hold_and_opens_once(dashboard, monkeypatch):
    _begun(dashboard)
    url, hold = _link(dashboard, monkeypatch), dashboard.local[HOLD]
    key = url.partition("#h=")[2]
    ((name, (sealed, _until)),) = carried_hold._open.items()
    assert hold not in url and not {key, hold} & {name, sealed} and key not in name + sealed
    assert Browser(dashboard.base).open("heldState", url=url)[0]["state"] == "here"
    later = Browser(dashboard.base)
    state, saved = later.open("heldState", ("savePassword", PASSWORD), url=url)
    assert state["state"] == "elsewhere" and saved != {"ok": True} and later.session == {}
    # The computer's own browser goes on and makes another one.
    assert Browser(dashboard.base).open("heldState", url=_link(dashboard, monkeypatch))[0]["state"] == "here"


@pytest.mark.parametrize("what", ["ten minutes are over", "the dashboard was restarted", "the password was saved"])
def test_a_link_that_came_too_late_opens_nothing(dashboard, monkeypatch, what):
    _begun(dashboard)
    if what == "ten minutes are over":
        monkeypatch.setattr(carried_hold, "OPEN_S", 0)
    url = _link(dashboard, monkeypatch)
    if what == "the dashboard was restarted":
        carried_hold.forget()
    elif what == "the password was saved":
        assert dashboard.open(("savePassword", PASSWORD)) == [{"ok": True}] and carried_hold._open == {}
    (state,) = Browser(dashboard.base).open("heldState", url=url)
    assert state["state"] == ("finished" if what == "the password was saved" else "elsewhere")


@pytest.mark.parametrize("how", ["drop", "away"])
def test_a_link_stays_whole_while_the_dashboard_did_not_answer(dashboard, monkeypatch, how):
    """The line breaks, or something on the way answers in its place."""
    _begun(dashboard)
    there = Browser(dashboard.base)
    url = _link(dashboard, monkeypatch)
    said, again = there.open("heldState", "heldState", url=url, **{how: ["POST /api/identity/unfinished/carry/take"]})
    assert "state" not in said and again["state"] == "here"


def test_who_may_hand_over_and_who_may_take(dashboard):
    import httpx

    _begun(dashboard)
    ask = lambda path, body, **kw: httpx.post(f"{dashboard.base}/api/identity/unfinished/{path}", json=body, headers={"origin": dashboard.base}, timeout=30, **kw)  # noqa: E731
    name, sealed = "ab" * 32, "x" * 95
    assert ask("carry", {"name": name, "sealed": sealed}).status_code == 401
    for bad in ({}, {"name": "ab", "sealed": sealed}, {"name": name, "sealed": "x" * 5000}, {"name": name, "sealed": {"a": 1}}):
        assert ask("carry", bad, cookies=dashboard.cookies).status_code == 400
    for n in range(12):
        assert ask("carry", {"name": f"{n:064x}", "sealed": sealed}, cookies=dashboard.cookies).status_code == 200
    assert len(carried_hold._open) == carried_hold.MAX_OPEN
    first, second, never = (ask("carry/take", {"name": n}).json() for n in (f"{11:064x}", f"{11:064x}", "cd" * 32))
    assert first == {"ok": True, "sealed": sealed} and second == never == {"ok": True, "sealed": None}


def test_two_tabs_of_one_browser_never_lose_the_hold_of_the_key_that_was_made(dashboard):
    """They share their storage, and each has its own try there."""
    _begun(dashboard)
    assert list(dashboard.local) == [HOLD]                      # the try took its place
    hold = dashboard.local[HOLD]
    # The other tab wrote its own meanwhile, before or after this one's key.
    dashboard.local = {HOLD + ".try.a": "x" * 43, HOLD + ".try.b": hold}
    state, saved = dashboard.open("heldState", ("savePassword", PASSWORD))
    assert state["state"] == "here" and saved == {"ok": True} and dashboard.local == {}


def test_a_tab_that_came_second_goes_on_with_the_first_ones_key(dashboard):
    _begun(dashboard)
    key = _key()
    dashboard.local[HOLD + ".try.a"] = "x" * 43
    began, state = dashboard.open(("beginHeld", {"name": "Maya"}), "heldState")
    assert began["ok"] is True and state["state"] == "here" and _key() == key


def _signed_in(browser) -> bool:
    import httpx
    return httpx.get(browser.base + "/api/identity/session", cookies=browser.cookies, timeout=30).json()["unlocked"] is True


def test_sign_ins_that_cannot_be_ended_leave_everything_as_it_was(dashboard, monkeypatch):
    from tools.dashboard.dao import identity_sessions

    def broken(**_kw):
        raise identity_sessions.SessionStoreError("broken")
    _begun(dashboard)
    key = _key()
    from tools.dashboard import own_name
    asked = []
    monkeypatch.setattr(own_name, "give_back", lambda **kw: asked.append(kw) or "free", raising=False)
    monkeypatch.setattr(identity_sessions, "revoke_all", broken)
    assert _again(dashboard).status_code == 500 and asked == []
    time.sleep(0.6)
    assert _key() == key and dashboard.ended == [] and dashboard.open("heldState")[0]["state"] == "here"


@pytest.mark.parametrize("what", ["nobody waits for the answer", "memory can't be cleared", "always something slips in",
                                  "a copy can't be put back"])
def test_once_begun_the_worker_ends_whatever_happens(dashboard, monkeypatch, what):
    import sqlite3

    def broken(*_a, **_kw):
        raise sqlite3.OperationalError("broken")

    def slips():
        raise start_again._SlippedIn("personal")
    _begun(dashboard)
    assert _signed_in(dashboard)
    cleared = []
    forget_in_memory = start_again._forget_in_memory
    monkeypatch.setattr(start_again, "_forget_in_memory", lambda: (cleared.append(True), forget_in_memory()))
    raises = None
    if what == "memory can't be cleared":
        monkeypatch.setattr(start_again, "_forget_in_memory", lambda: (cleared.append(True), broken()))
    elif what == "always something slips in":
        monkeypatch.setattr(start_again, "_shut_the_stores", slips)
        raises = start_again._SlippedIn
    elif what == "a copy can't be put back":
        monkeypatch.setattr(start_again, "_put_back", broken)
        raises = sqlite3.OperationalError
    if raises:
        with pytest.raises(raises):
            start_again.start_again()
    else:
        start_again.start_again()               # called by itself: no answer, no task after it
    _wait_for_the_end(dashboard)
    assert not _signed_in(dashboard) and cleared
    there = identity_routes._personal_member()
    if what == "a copy can't be put back":
        assert there is not None and start_again._folder().is_dir()      # it can be tried again
    else:
        assert there is None
        assert Browser(dashboard.base).open(("beginHeld", {"name": "Noor"}))[0]["ok"] is True


def test_a_tab_with_an_old_hold_finds_the_one_another_tab_has_kept(dashboard):
    _begun(dashboard)
    dashboard.session = {HOLD: "o" * 43}
    state, saved = dashboard.open("heldState", ("savePassword", PASSWORD))
    assert state["state"] == "here" and saved == {"ok": True} and dashboard.session == {}


def test_a_try_stays_as_long_as_its_key_may_still_come(dashboard):
    """The answer never came, and nobody is here yet: the store may be under way."""
    said = dashboard.open(("beginHeld", {"name": "Maya"}), drop=["POST /api/identity/personal"])[0]
    assert said == "Failed to fetch"
    assert [name for name in dashboard.local if name.startswith(HOLD + ".try.")]


def test_a_sign_in_while_the_name_is_given_back_does_not_outlive_the_key(dashboard, monkeypatch):
    from tools.dashboard import own_name

    _begun(dashboard)
    late = Browser(dashboard.base)
    late.local = dict(dashboard.local)

    asked = []

    def give_back(**_kw):
        asked.append(late.open("heldState")[0])
        return "free"
    monkeypatch.setattr(own_name, "give_back", give_back, raising=False)
    assert start_again.start_again() == "free"
    _wait_for_the_end(dashboard)
    assert asked == ["The set-up is beginning again."]
    assert identity_routes._personal_member() is None and not _signed_in(late)
