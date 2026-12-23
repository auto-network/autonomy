"""Rows made again from the run directories, when the database has no live
session: a session can write the file inside its directory, so the file does
not decide whose row it is, nor that it is a host terminal."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from tools.dashboard import session_monitor as sm


@pytest.fixture
def seed(monkeypatch, tmp_path):
    """Runs the seed over ``{run directory: what its file says}``; the rows."""
    from tools.dashboard.dao import dashboard_db

    rows = {}
    monkeypatch.setattr(sm, "__file__", str(tmp_path / "tools" / "dashboard" / "session_monitor.py"))
    monkeypatch.setattr(sm, "count_live", lambda: 0)
    monkeypatch.setattr(dashboard_db, "upsert_session",
                        lambda tmux_name, session_type, **_k: rows.update({tmux_name: session_type}))
    monitor = sm.SessionMonitor()
    monkeypatch.setattr(monitor, "_eager_create_missing_sources", lambda: 0)

    def run(live, runs):
        monkeypatch.setattr(sm.tmux_route, "list_sessions_result",
                            lambda **_k: SimpleNamespace(returncode=0, stdout="\n".join(live)))
        for name, said in runs.items():
            sessions = tmp_path / "data" / "agent-runs" / name / "sessions"
            (sessions / "-workspace-repo").mkdir(parents=True)
            (sessions / ".session_meta.json").write_text(json.dumps(said))
            (sessions / "-workspace-repo" / "0a.jsonl").write_text('{"type": "user"}\n')
        asyncio.run(monitor.seed_from_filesystem())
        return rows
    return run


STAMP = "20261223-050000"


def test_a_file_does_not_make_a_host_terminal(seed):
    assert seed(["auto-1"], {f"auto-1-{STAMP}": {"tmux_session": "auto-1", "type": "host"}}) == {"auto-1": "container"}


def test_a_file_does_not_name_another_session(seed):
    assert seed(["auto-1", "host-1"], {f"auto-1-{STAMP}": {"tmux_session": "host-1", "type": "host"}}) == {}


def test_a_host_terminal_is_one_again_whatever_its_file_says(seed):
    assert seed(["host-1", "auto-1"], {f"host-1-{STAMP}": {"tmux_session": "host-1", "type": "container"},
                                       f"auto-1-{STAMP}": {"tmux_session": "auto-1", "type": "terminal"}}) == {
        "host-1": "host", "auto-1": "terminal"}
