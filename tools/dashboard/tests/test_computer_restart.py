"""Which sessions were at work when they were found gone, and whether the computer restarted."""
import json
import time
from types import SimpleNamespace

import pytest

from tools.dashboard import computer_restart
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY
from tools.dashboard.tests.test_liveness_sweep import _seed_live, db, monitor  # noqa: F401


@pytest.fixture
def boot(monkeypatch):
    b = SimpleNamespace(id="one", release="6.8.0-generic")
    monkeypatch.setattr(computer_restart.platform, "uname", lambda: SimpleNamespace(release=b.release))
    monkeypatch.setattr(computer_restart, "BOOT_ID", SimpleNamespace(read_text=lambda: b.id + "\n"))
    return b


def look(path, *running):
    return computer_restart.Restart(path, set(running))


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(computer_restart, "_LOOKS", {})


def test_another_boot_id_is_a_restart_and_the_same_one_is_none(boot, tmp_path):
    f = tmp_path / "boot"
    assert not look(f, "a").ended("a")                      # never looked before: not known
    assert not look(f, "a").ended("a")                      # the dashboard started again, the computer didn't
    boot.id = "two"
    r = look(f, "a", "b")
    assert [r.ended(x) for x in ("a", "c", "b")] == [True, False, True]
    assert not look(f, "a").ended("a")                      # all decided: that restart is over


def test_a_dashboard_that_ends_before_all_are_decided_still_knows_it(boot, tmp_path):
    f = tmp_path / "boot"
    look(f)
    boot.id = "two"
    assert look(f, "a", "b").ended("a")
    again = look(f, "b")
    assert again.ended("b") and not look(f, "b").ended("b")


@pytest.mark.parametrize("release", ["5.15.167.4-microsoft-standard-WSL2", "6.10.14-linuxkit", "6.12.13-orbstack-00304"])
def test_in_a_virtual_machine_nothing_is_said_of_the_computer(boot, tmp_path, release):
    look(tmp_path / "boot")
    boot.id, boot.release = "two", release
    assert not look(tmp_path / "boot", "a").ended("a")


async def _gone(monitor, monkeypatch, *names):  # noqa: F811
    monkeypatch.setattr(monitor, "_check_tmux", lambda name: name not in names)
    for _ in range(monitor._LIVENESS_MISS_THRESHOLD):
        await monitor._sweep_tmux_liveness(dashboard_db.get_live_sessions(), time.time())


def _stopped():
    return {r[0]: json.loads(r[1]) for r in dashboard_db.get_conn().execute("SELECT tmux_name, stopped FROM tmux_sessions WHERE stopped != ''")}


@pytest.mark.asyncio
@pytest.mark.parametrize("restarted", [True, False])
async def test_only_what_was_at_work_is_kept(db, monitor, monkeypatch, boot, restarted):  # noqa: F811
    computer_restart.look()
    computer_restart._LOOKS.clear()                                             # the dashboard starts again
    boot.id = "two" if restarted else "one"
    _seed_live("tool", "thinks", "idle", "limit", "lives")
    conn = dashboard_db.get_conn()
    for name, attention, blocked in (("tool", "tool_running", ""), ("thinks", "thinking", ""), ("idle", "idle", ""), ("limit", "thinking", "usage limit"), ("lives", "thinking", "")):
        conn.execute("UPDATE tmux_sessions SET attention=?, blocked=? WHERE tmux_name=?", (attention, blocked, name))
    conn.commit()
    await _gone(monitor, monkeypatch, "tool", "thinks", "idle", "limit")
    assert {k: v["restart"] for k, v in _stopped().items()} == {"tool": restarted, "thinks": restarted}
    assert dashboard_db.get_session("tool")["state"] == "ENDED" and dashboard_db.get_session("lives")["state"] == "ACTIVE"


def test_whoever_finds_it_gone_first_keeps_it(db, boot):  # noqa: F811
    """Not only the sweep: a list that is opened right after the restart marks it as well."""
    computer_restart.look()
    computer_restart._LOOKS.clear()
    boot.id = "two"
    _seed_live("a", "b")
    conn = dashboard_db.get_conn()
    conn.execute("UPDATE tmux_sessions SET attention='thinking'")
    conn.execute("UPDATE tmux_sessions SET type='dispatch' WHERE tmux_name='b'")
    conn.commit()
    for name in ("a", "b", "nobody"):
        dashboard_db.mark_dead(name)
    assert {k: v["restart"] for k, v in _stopped().items()} == {"a": True}


@pytest.mark.parametrize("left", ["dispatch", "librarian", "agentic", "microvm"])
def test_what_nobody_decides_here_does_not_keep_the_restart_alive(db, boot, left):  # noqa: F811
    """A session that dies much later didn't end with the computer."""
    computer_restart.look()
    computer_restart._LOOKS.clear()
    _seed_live("left-over")
    conn = dashboard_db.get_conn()
    conn.execute("UPDATE tmux_sessions SET backend='microvm'" if left == "microvm" else f"UPDATE tmux_sessions SET type='{left}'")
    conn.commit()
    boot.id = "two"
    computer_restart.look()
    computer_restart._LOOKS.clear()                                             # and the dashboard starts once more
    _seed_live("later")
    conn.execute("UPDATE tmux_sessions SET attention='thinking' WHERE tmux_name='later'")
    conn.commit()
    dashboard_db.mark_dead("later")
    assert {k: v["restart"] for k, v in _stopped().items()} == {"later": False}


def test_a_death_is_recorded_even_when_the_note_fails(db, boot, monkeypatch):  # noqa: F811
    _seed_live("a")
    monkeypatch.setattr(computer_restart, "look", lambda: 1 / 0)
    dashboard_db.mark_dead("a")
    assert dashboard_db.get_session("a")["state"] == "ENDED" and _stopped() == {}


@pytest.mark.asyncio
async def test_it_stays_through_a_resume_that_fails_and_goes_when_it_runs(db, monitor, monkeypatch, boot):  # noqa: F811
    _seed_live("a")
    dashboard_db.get_conn().execute("UPDATE tmux_sessions SET attention='thinking'")
    await _gone(monitor, monkeypatch, "a")
    for state in ("LAUNCHING", "FAILED", "LAUNCHING"):
        assert STATE_AUTHORITY.transition("a", state, cause="t") and set(_stopped()) == {"a"}, state
    assert STATE_AUTHORITY.transition("a", "ACTIVE", cause="t") and _stopped() == {}


def test_closing_a_session_at_work_is_no_stopping(db, boot):  # noqa: F811
    _seed_live("a")
    dashboard_db.get_conn().execute("UPDATE tmux_sessions SET attention='tool_running'")
    for state in ("STOPPING", "ENDED"):
        assert STATE_AUTHORITY.transition("a", state, cause="closed")
    assert _stopped() == {}
