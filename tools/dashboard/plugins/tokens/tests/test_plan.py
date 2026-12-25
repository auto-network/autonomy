"""One plan over its last seven days: the readings that are kept, the sums the
page is read from, and the line between them."""
import asyncio
import json
import random
from pathlib import Path

import pytest

from tools.dashboard import harness_usage_settings as hus, model_prices
from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.tokens import plan, week
from tools.dashboard.plugins.tokens.entrypoints import api
from tools.dashboard.plugins.tokens.tests.test_api import _request

MODEL = "claude-haiku-5-5"
ONE = model_prices.weight(MODEL, (0, 0, 0, 1_000_000))
NOW = 1_798_160_400.0
ENDS = int(NOW + 4 * 86400)
H = 3600


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_refuse_unless_operator", lambda request: None)
    dashboard_db.init_db(tmp_path / "dashboard.db")
    n = iter(range(10**6))

    def add(at, millions=1.0, *, name="s1", use="session.work", account="a1", key=None, **more):
        event = {"event_key": key or str(next(n)), "tmux_name": name, "at": at, "account": account, "org": "acme", "harness": "claude",
                 "model": MODEL, "output_tokens": int(millions * 1_000_000), "use": use, **more}
        dashboard_db.record_usage_events([event])
    yield add
    dashboard_db.reset_conn()


def _same(conn):
    """The sums say exactly what the calls say."""
    keys = "account harness tmux_name run_id use paid_by org model".split()
    calls = conn.execute(f"SELECT CAST(at / 900 AS INT), {', '.join(f'COALESCE({k}, char(0x20, 0x20))' for k in keys)}, COUNT(*), SUM(output_tokens), ROUND(SUM(COALESCE(cost_usd, 0)), 6), SUM(cost_usd IS NULL), SUM(COALESCE(duration_ms, 0)) "
                         f"FROM token_usage WHERE kind = 'usage' GROUP BY 1, {', '.join(str(i + 2) for i in range(len(keys)))}").fetchall()
    sums = conn.execute(f"SELECT slot, {', '.join(keys)}, calls, output_tokens, ROUND(cost_usd, 6), cost_unknown, duration_ms FROM token_usage_sums").fetchall()
    return sorted(tuple("" if v == "  " else v for v in r) for r in calls) == sorted(map(tuple, sums))


def test_the_sums_follow_every_way_a_call_is_written_and_corrected(db):
    conn, rnd = dashboard_db.get_conn(), random.Random(3)
    for i in range(300):
        db(NOW - rnd.random() * 86400, rnd.random(), name=rnd.choice(["s1", "s2", ""]), use=rnd.choice([None, "session.work", "librarian.x"]), account=rnd.choice(["a1", None]),
           key=str(rnd.randrange(120)), paid_by=rnd.choice(["plan", "api"]), cost_usd=rnd.choice([None, 0.25]), duration_ms=rnd.choice([None, 40]), run_id=rnd.choice([None, "r"]))
    assert _same(conn) and conn.execute("SELECT COUNT(*) FROM token_usage_sums").fetchone()[0] > 20
    conn.execute("UPDATE token_usage SET use = 'session.child' WHERE use IS NULL")
    conn.execute("UPDATE token_usage SET account = 'a9', at = at + 5000 WHERE tmux_name = 's2'")
    conn.execute("DELETE FROM token_usage WHERE event_key < '3'")
    conn.commit()
    db(NOW, key="limit", kind="limit")
    assert _same(conn)
    conn.execute("DELETE FROM token_usage"), conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM token_usage_sums").fetchone()[0] == 0


def test_a_database_from_before_is_added_up_once_and_the_sums_do_not_grow(db, tmp_path, monkeypatch):
    conn = dashboard_db.get_conn()
    monkeypatch.setattr(dashboard_db.time, "time", lambda: NOW)
    for name in ("add", "take", "change"):
        conn.execute(f"DROP TRIGGER token_usage_sums_{name}")
    conn.execute("DROP TABLE token_usage_sums"), conn.execute("DELETE FROM token_usage_settled"), conn.commit()
    db(NOW - 40 * 86400), db(NOW - 86400), db(NOW - 86400 + 1)
    dashboard_db._ensure_usage_sums(conn)
    dashboard_db._ensure_usage_sums(conn)
    assert [r[0] for r in conn.execute("SELECT calls FROM token_usage_sums")] == [2]
    assert [tuple(r) for r in conn.execute("SELECT day, touched FROM token_usage_settled ORDER BY day")] == [("2026-11-15", 1), ("2026-12-24", 1)]        # each day there is, none of those between
    db(NOW)
    assert dashboard_db.prune_usage_sums(conn, now=NOW + 9.5 * 86400) == 1
    assert [r[0] for r in conn.execute("SELECT calls FROM token_usage_sums")] == [1] and conn.execute("SELECT COUNT(*) FROM token_usage").fetchone()[0] == 4


def test_a_first_start_without_the_sums_starts_all_the_same_and_they_come_later(tmp_path, monkeypatch):
    def locked(conn):
        raise dashboard_db.sqlite3.OperationalError("database is locked")
    with monkeypatch.context() as m:
        m.setattr(dashboard_db, "_ensure_usage_sums", locked)
        dashboard_db.init_db(tmp_path / "d.db")
    conn = dashboard_db.get_conn()
    try:
        dashboard_db.record_usage_events([{"event_key": "k", "tmux_name": "s", "at": dashboard_db.time.time(), "model": MODEL, "output_tokens": 5}])
        dashboard_db.prune_usage_sums(conn, now=dashboard_db.time.time())
        assert _same(conn) and conn.execute("SELECT calls FROM token_usage_sums").fetchone()[0] == 1
        conn.execute("DROP TABLE token_usage_sums"), conn.commit()          # its triggers stay: the next sweep makes both anew
        dashboard_db.prune_usage_sums(conn, now=dashboard_db.time.time())
        assert _same(conn)
    finally:
        dashboard_db.reset_conn()


def test_any_stretch_of_time_is_exact(db):
    conn, rnd = dashboard_db.get_conn(), random.Random(5)
    times = [NOW - rnd.random() * 4 * H for _ in range(200)]
    for at in times:
        db(at, 0.01)
    for a, b in [(NOW - 3 * H - 77, NOW - 13), (NOW - 100, NOW - 50), (NOW - 1000, NOW - 850), (NOW - H, NOW)]:
        assert week.worked(conn, "a1", a, b) == pytest.approx(sum(a <= t < b for t in times) * 0.01 * ONE)


def test_only_changes_are_kept_and_seven_days_of_them():
    points = []
    for i in range(20 * 24 * 4):                          # twenty days, four readings an hour, a new percent each second hour
        got = hus.with_reading(points, NOW + i * 900, float(i // 8 % 90), ENDS + i % 2)
        points = points if got is None else got
    last = points[-1]["at"]
    assert len(points) <= 7 * 12 + 2 and points[1]["at"] >= last - hus.HISTORY_KEPT_S > points[0]["at"]
    assert hus.with_reading(points, last - 5, 99.0, ENDS) is None                         # one that comes late
    assert hus.with_reading(points, last + 5, points[-1]["used_percent"], ENDS) is None   # nothing new
    assert len(hus.with_reading(points, last + 5, points[-1]["used_percent"], ENDS + 7 * 86400)) > 0      # as much, of another week
    hus.DashboardHarnessUsageHistoryV1.validate({"points": points})


def _p(at, used, ends=ENDS):
    return {"at": int(at), "used_percent": used, "resets_at": ends}


def test_the_line_goes_through_every_reading_and_with_the_work_between_them():
    slot = lambda at, w: [at, w, 1, 0]                    # noqa: E731
    a = NOW - 4 * H
    [line] = plan.line([_p(a, 10), _p(a + 2 * H, 30)], [slot(a, 3.0), slot(a + 900, 0.0), slot(a + H, 1.0)], size=None, now=NOW)
    assert line == [[a, 10.0], [a + 900, 25.0], [a + 1800, 25.0], [a + H + 900, 30.0], [a + 2 * H, 30.0], [NOW, 30.0]]


def test_a_reset_and_a_new_week_begin_a_new_stretch():
    a, new = NOW - 30 * H, int(NOW - 20 * H)
    line = plan.line([_p(a, 80, new), _p(new + 2 * H, 5), _p(new + 6 * H, 60), _p(new + 8 * H, 1), _p(new + 9 * H, 9)],
                     [[new - 1800, 2.0, 1, 0], [new + 7 * H, 4.0, 1, 0]], size=100.0, now=NOW)
    assert [s[0] for s in line] == [[a, 80.0], [new, 0.0], [new + 8 * H, 1.0]]
    assert line[0][-1] == [new, 82.0] and line[0][-2] == [new - 900, 82.0] and line[1][-1] == [new + 8 * H, 64.0] and line[2][-1] == [NOW, 9.0]      # what came after the last reading, by its work
    assert plan.line([], [], size=None, now=NOW) == []
    old = plan.line([_p(NOW - 9 * 86400, 3, ENDS)], [], size=None, now=NOW)
    assert old == [[[NOW - 7 * 86400, 3.0], [NOW, 3.0]]]


@pytest.fixture
def fleet(db, monkeypatch):
    reading = {"key": "claude:a1", "updated_at": "2026-12-25T01:00:00Z", "weekly_used_percent": 50.0, "weekly_resets_at": ENDS, "weekly_fell_at": NOW - 10 * H, "weekly_fell_to": 0.0}
    machines = [{"label": "Desk", "machine_pub": "aa" * 32, "local": True}]
    monkeypatch.setattr(api, "_accounts", lambda: {"a1": {"account": "a1", "alias": "Work", "harness": "claude", "reading": reading}})
    monkeypatch.setattr(api, "_uses", lambda: ([], {"librarian.x": "Checks"}))
    monkeypatch.setattr(api.time, "time", lambda: NOW)
    monkeypatch.setattr(hus, "history_of", lambda key: [_p(NOW - 20 * H, 70), _p(NOW - 10 * H, 0), _p(NOW - H, 50)] if key == "claude:a1" else [])

    async def here():
        return machines
    monkeypatch.setattr(api, "_machines", here)
    return machines, reading


def _get(account="a1"):
    r = asyncio.run(api.get_plan(_request(f"account={account}".encode())))
    return r.status_code, json.loads(r.body)


def test_the_page_of_one_plan(db, fleet):
    db(NOW - 15 * H, 9), db(NOW - 5 * H, 3), db(NOW - 4 * H, 1, name="s2"), db(NOW - 4 * H, 1, name="run", use="librarian.x"), db(NOW - 4 * H, 7, account="a2")
    status, got = _get()
    assert status == 200 and (got["name"], got["used"], got["reset"], got["begins"], got["missing"]) == ("Work", 50.0, True, NOW - 10 * H, [])
    assert [(w["label"], w["used"]) for w in got["who"]] == [("s1", 30.0), ("s2", 10.0), ("Checks", 10.0)]     # what makes the 50, and nothing from before the reset
    assert [s[1] for s in got["slots"]] == [90.0, 30.0, 20.0] and got["who"][0]["session"] == "s1@" + "aa" * 32
    assert [s[0][1] for s in got["line"]] == [70.0, 0.0] and got["line"][1][-1] == [NOW, 50.0]
    assert _get("a7")[0] == 404


def test_a_computer_that_does_not_answer_is_said_and_no_share_is_made_up(db, fleet, monkeypatch):
    machines, _ = fleet
    machines.append({"label": "Home", "machine_pub": "bb" * 32, "local": False})

    async def silent(machine, path, params):
        assert path == "/api/tokens/plan/local" and params["begins"] == NOW - 10 * H
        return {**machine, "data": None, "error": "x"}
    monkeypatch.setattr(api, "_ask_peer", silent)
    monkeypatch.setattr(api, "_settled", lambda now: None)
    db(NOW - 5 * H, 3)
    got = _get()[1]
    assert got["missing"] == ["Home"] and got["who"][0]["used"] is None and got["line"][1][-1] == [NOW, 50.0]


def test_without_a_reading_there_is_no_line_and_no_percent(db, fleet):
    fleet[1].update(weekly_used_percent=None, weekly_resets_at=None, weekly_fell_at=None, updated_at=None, key="claude:none")
    db(NOW - 5 * H, 3)
    got = _get()[1]
    assert (got["used"], got["line"], got["reset"], got["slots"][0][1]) == (None, [], False, None)


@pytest.mark.parametrize("query", ["", "account=a1", "account=a1&begins=x&read_at=1", "account=a1&begins=nan&read_at=1"])
def test_a_machine_is_asked_properly(db, query):
    assert asyncio.run(api.get_plan_local(_request(query.encode()))).status_code == 400


def test_the_pages_invented_plan_is_what_the_code_answers(db, fleet):
    from tools.dashboard.plugins.tokens.tests.jsdom import plan_state
    drawn = json.loads((Path(plan_state.__file__).parent / "plan_state.json").read_text())
    assert drawn == json.loads(json.dumps(plan_state.make()))
    db(NOW - 5 * H, 3)
    assert set(_get()[1]) == set(drawn) and set(_get()[1]["who"][0]) == set(drawn["who"][0])


def test_a_computer_in_no_fleet_has_the_page_and_links_that_lead_somewhere(db, fleet):
    fleet[0][0].update(machine_pub="", label="This machine")
    db(NOW - 5 * H, 3)
    got = _get()[1]
    assert got["missing"] == [] and got["who"][0]["session"] == "s1" and got["who"][0]["used"] == 50.0
