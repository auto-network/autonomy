"""The set-up in its new order: a key before there is a password.

The browser's real ceremony code (static/js/ceremony/setup-hold.js and
network-onboarding.js, run by node) against the real server with all its
middleware: from the name to the saved password, and closed in between at
every place."""
from __future__ import annotations

import json
import re
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from tools.dashboard import first_setup, identity_routes, server, start_again, unfinished_setup, unlock_routes
from tools.dashboard.tests.test_first_setup import _local, fresh  # noqa: F401 - fixture

BROWSER = Path(__file__).parent / "node_programs" / "setup_browser.mjs"
PASSWORD = "four plain words together"
HOLD = "autonomy.setup.hold"


class Browser:
    """One browser with its storage; :meth:`open` is one visit to the page."""

    def __init__(self, base: str):
        self.base, self.local, self.session, self.cookies, self.asked, self.url = base, {}, {}, {}, [], None

    def open(self, *steps, **more):
        """Run *steps* on one page and return their answers."""
        steps = [step if isinstance(step, tuple) else (step, None) for step in steps]
        done = subprocess.run(["node", str(BROWSER)], capture_output=True, text=True, timeout=60, input=json.dumps(
            {"base": self.base, "local": self.local, "session": self.session, "cookies": self.cookies, "steps": steps, **more}))
        assert done.returncode == 0, done.stderr[-3000:]
        out = json.loads(done.stdout)
        self.local, self.session, self.cookies, self.asked, self.url = (out[k] for k in ("local", "session", "cookies", "asked", "url"))
        return [said.get("ok", said.get("error")) if "ok" in said or "error" in said else None for said in out["said"]]

    def close_tab(self):
        self.session = {}

    def forget_everything(self):
        self.local, self.session, self.cookies = {}, {}, {}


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
    monkeypatch.setattr(start_again, "end_worker", lambda: ended.append(True))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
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
    assert state == {"state": "here", "name": "Maya", "recoverySaved": False, "atComputer": True}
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
