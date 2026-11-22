"""The idle nag tells a session it is spinning when its last three firings
came about one interval apart (tools/dashboard/nag_density.py)."""
import pytest

from tools.dashboard import nag_density as nd

INTERVAL = 600.0


def _firings(*minutes):
    return [m * 60.0 for m in minutes]


def test_density_is_interval_over_average_time_between_nags():
    assert nd.density(_firings(0, 10, 20), INTERVAL) == pytest.approx(1.0)
    assert nd.density(_firings(0, 12.5, 25), INTERVAL) == pytest.approx(0.8)
    assert nd.density(_firings(0, 20, 40), INTERVAL) == pytest.approx(0.5)


def test_no_density_until_three_firings():
    assert nd.density(_firings(0, 10), INTERVAL) is None
    assert nd.nag_text("check in", _firings(0, 10), INTERVAL) == "check in"


def test_spinning_session_gets_the_escalated_text_then_the_message():
    text = nd.nag_text("check in", _firings(0, 10.2, 20.4), INTERVAL)
    assert text.startswith("This nag has fired 3 times in 20 minutes")
    assert "graph set-nag --off" in text
    assert text.endswith("\n\ncheck in")


def test_working_session_gets_the_plain_message():
    # 11.2 minutes apart on average: 89% density, under the threshold.
    assert nd.nag_text("check in", _firings(0, 11.2, 22.4), INTERVAL) == "check in"
    # One long working stretch among the three.
    assert nd.nag_text("check in", _firings(0, 10.2, 50), INTERVAL) == "check in"


def test_history_keeps_the_last_three_and_survives_bad_storage():
    history = []
    for minute in (0, 10, 20, 30):
        history = nd.append_firing(history, minute * 60.0)
    assert history == _firings(10, 20, 30)
    assert nd.parse_history("[1, 2, 3, 4]") == [2.0, 3.0, 4.0]
    assert nd.parse_history(None) == []
    assert nd.parse_history("not json") == []


@pytest.fixture
def db(tmp_path, monkeypatch):
    db_path = tmp_path / "dashboard.db"
    monkeypatch.setenv("DASHBOARD_DB", str(db_path))
    from tools.dashboard.dao import dashboard_db
    dashboard_db._conn = None
    dashboard_db._DB_PATH = db_path
    dashboard_db.init_db(db_path)
    yield dashboard_db
    if dashboard_db._conn:
        dashboard_db._conn.close()
        dashboard_db._conn = None


def _history(db, name):
    row = db.get_conn().execute(
        "SELECT nag_history FROM tmux_sessions WHERE tmux_name=?", (name,)
    ).fetchone()
    return nd.parse_history(row["nag_history"])


def test_firings_are_stored_and_changing_the_nag_clears_them(db):
    db.upsert_session("s-1", "container", "autonomy")
    db.update_nag_config("s-1", enabled=True, interval=10)
    db.update_nag_last_sent("s-1", 1200.0, _firings(0, 10, 20))
    assert _history(db, "s-1") == _firings(0, 10, 20)
    db.update_nag_config("s-1", enabled=False)
    assert _history(db, "s-1") == []
