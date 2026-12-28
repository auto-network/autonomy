"""A name that is no live session of the session table reaches no tmux command
(auto-rnem8): 404, with the name and why."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.dashboard import server, tmux_route
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import SessionLifecycleStateWriter

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")
HAND, ENDED, LIVE = "auto-zz-by-hand", "auto-zz-ended", "auto-zz-live"


def _row(name, state, session_type="container"):
    """A session born as production births it, moved on by the state writer."""
    dashboard_db.insert_session(
        tmux_name=name, session_type=session_type, project="x",
        state=state if state == "LAUNCHING" else "ACTIVE")
    if state in ("STOPPING", "ENDED"):
        assert SessionLifecycleStateWriter().transition(name, state, cause="test")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Three tmux sessions on a private server; the table knows two of them."""
    home = Path(subprocess.check_output(["mktemp", "-d", "/tmp/tl.XXXXXX"], text=True).strip())
    monkeypatch.setenv("TMUX_TMPDIR", str(home))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    monkeypatch.setattr(tmux_route, "LEGACY_HOST_TMPDIR", str(home / "none"))
    monkeypatch.setattr(tmux_route, "runtime_host", lambda _target: None)
    monkeypatch.setenv("DASHBOARD_DB", str(tmp_path / "dashboard.db"))
    monkeypatch.setattr(dashboard_db, "_conn", None)
    dashboard_db.init_db(tmp_path / "dashboard.db")
    _row(ENDED, "ENDED")
    _row(LIVE, "ACTIVE")
    real = subprocess.run
    for name in (HAND, ENDED, LIVE):
        assert real(["tmux", "-f", "/dev/null", "new-session", "-d", "-s", name,
                     "stty raw -echo; cat"]).returncode == 0
    ran = []

    def record(argv, *args, **kwargs):
        ran.append(list(argv))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    yield ran
    real(["tmux", "kill-server"], capture_output=True)
    shutil.rmtree(home, ignore_errors=True)


class _Request:
    def __init__(self, name, body=None):
        self.path_params = {"tmux_name": name, "id": name}
        self.scope = {}
        self.headers = {}
        self._body = body or {}

    async def json(self):
        return self._body


def _refused(response, name):
    assert response.status_code == 404
    assert name in json.loads(response.body)["error"]


@pytest.mark.parametrize("name", [HAND, ENDED])
def test_no_tmux_command_runs_for_a_name_that_is_no_live_session(world, name, monkeypatch):
    monkeypatch.setattr(server, "_container_exists", lambda _name: False)
    async def routes():
        for response in (
            await server.api_session_send(_Request(name, {"tmux_session": name, "message": "stray"})),
            await server.api_session_interrupt(_Request(name)),
            await server.api_session_background(_Request(name)),
            await server.api_terminal_kill(_Request(name)),
        ):
            _refused(response, name)

    asyncio.run(routes())
    assert not server._deliverable(name) and not tmux_route.deliverable(name)
    assert not [argv for argv in world if argv[0] in ("tmux", "docker")]


@pytest.mark.parametrize("there, status", [(True, 202), (False, 404), (None, 503)])
def test_an_ended_session_whose_container_lives_can_still_be_closed(world, monkeypatch, there, status):
    """A row can be ENDED while its container runs on."""
    asked = []
    monkeypatch.setattr(server, "_container_exists", lambda name: asked.append(name) or there)
    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda job: True)

    _payload, got = asyncio.run(server._stop_session(ENDED))

    assert (got, asked) == (status, [ENDED])


def test_a_table_that_cannot_be_read_is_not_no_session(world, monkeypatch):
    from tools.dashboard.plugins.summary import runtime

    def unreadable(_name):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(dashboard_db, "get_session", unreadable)

    with pytest.raises(RuntimeError):
        tmux_route.deliverable(LIVE)
    monkeypatch.setattr(runtime, "MOCK", False)
    assert runtime.session_ended(LIVE) is False


def test_a_hand_opened_terminal_is_told_why(world):
    assert "no entry for it" in server._no_session(HAND)
    assert server._no_session(ENDED) == f"session '{ENDED}' has ended"


def test_a_live_session_of_the_table_is_reached(world):
    assert server._deliverable(LIVE) and tmux_route.deliverable(LIVE)


@pytest.mark.parametrize("route", ["api_session_label", "api_session_role",
                                   "api_session_topics", "api_session_nag"])
def test_a_name_the_table_does_not_know_cannot_be_renamed(world, route):
    body = {"label": "x", "role": "x", "topics": ["x"], "enabled": False}
    _refused(asyncio.run(getattr(server, route)(_Request(HAND, body))), HAND)


def test_a_session_without_a_row_still_names_itself(world, monkeypatch):
    """A dispatched or librarian session has its token before its row."""
    monkeypatch.setattr(server, "_crosstalk_auth", lambda request: (HAND, None))
    request = _Request(HAND, {"role": "builder"})
    request.headers = {"authorization": "Bearer its-own"}

    assert asyncio.run(server.api_session_role(request)).status_code == 200


@pytest.mark.parametrize("state, kind", [("LAUNCHING", "host"), ("LAUNCHING", "container"),
                                         ("STOPPING", "container")])
def test_a_session_that_is_starting_or_stopping_is_reached(world, state, kind):
    _row(HAND, state, kind)

    assert server._tmux_session_exists(HAND) and tmux_route.deliverable(HAND)


def test_a_microvm_session_is_reached_through_its_host(world, monkeypatch):
    """Its pane is in its VM: the row is what the lookup finds here."""
    name = "auto-zz-vm"
    _row(name, "ACTIVE")
    monkeypatch.setattr(tmux_route, "runtime_host", lambda _target: "a-host")
    monkeypatch.setattr(tmux_route, "_host_connected", None)

    assert tmux_route.deliverable(name) and server._deliverable(name)
