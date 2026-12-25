"""The Spend screen's seven days: what adds up, what is an estimate, what isn't known."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from agents import use_gate
from tools.dashboard import billing, model_prices
from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.tokens import week
from tools.dashboard.plugins.tokens.entrypoints import api
from tools.dashboard.plugins.tokens.tests.test_api import _request

MODEL = "claude-haiku-5-5"
ONE = model_prices.weight(MODEL, (0, 0, 0, 1_000_000))      # what a million written tokens weigh
NOW = datetime(2026, 12, 23, 20, tzinfo=timezone.utc).timestamp()


def midnights(now, zone):
    """What the page works out."""
    today = datetime.fromtimestamp(now, ZoneInfo(zone)).replace(hour=0, minute=0, second=0, microsecond=0)
    return [(today - timedelta(days=6 - i)).timestamp() for i in range(8)]


CHICAGO = midnights(NOW, "America/Chicago")
WORK, SCAN, REVIEW = use_gate.SESSION_USE, "librarian.disclosure_scanner", use_gate.QUESTION_REVIEW_USE
label = {WORK: "Sessions", SCAN: "Checks for private information", REVIEW: "Question reviews"}.get


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(use_gate, "hits", lambda *, since: {SCAN: [CHICAGO[3] + 5, CHICAGO[3] + 9]})
    monkeypatch.setattr(use_gate, "starts_by_hour", lambda bounds: {SCAN: [[0] * 24] * 6 + [[2] + [0] * 23]})
    dashboard_db.init_db(tmp_path / "dashboard.db")
    n = iter(range(10**6))

    def add(day, millions=0.0, *, use=WORK, name="s1", paid_by="plan", account="a1", hour=12, **more):
        dashboard_db.record_usage_events([{"event_key": str(next(n)), "tmux_name": name, "at": CHICAGO[day] + hour * 3600, "account": account, "org": "acme", "harness": "claude",
                                           "model": MODEL, "output_tokens": int(millions * 1_000_000), "use": use, "paid_by": paid_by, **more}])
    yield add
    dashboard_db.reset_conn()


def _account(percent=None, *, harness="claude", alias="Work", ends=NOW + 86400, at="2026-12-23T19:00:00Z"):
    return {"harness": harness, "alias": alias, "reading": {"weekly_used_percent": percent, "weekly_resets_at": ends, "updated_at": at}}


def _whole(accounts, *, machines=1):
    data = week.local(dashboard_db.get_conn(), bounds=CHICAGO, readings=week.readings_of(accounts, NOW), now=NOW)
    return week.build([{"label": f"m{i}", "data": data} for i in range(machines)], bounds=CHICAGO, accounts=accounts, label_of=label)


def test_a_day_is_the_operators_own_also_when_the_clock_changes():
    assert datetime.fromtimestamp(CHICAGO[6], timezone.utc).isoformat() == "2026-12-23T06:00:00+00:00" and CHICAGO[7] - CHICAGO[6] == 86400
    march = midnights(datetime(2027, 3, 16, 12, tzinfo=timezone.utc).timestamp(), "America/Chicago")            # changes on the 14th
    assert week.bounds_of(",".join(map(str, march))) == march
    for bad in ("", "1,2", "a,b,c,d,e,f,g,h", ",".join(map(str, reversed(march))), ",".join(["nan"] * 8), ",".join(str(i * 3600) for i in range(8))):
        with pytest.raises(ValueError, match="eight midnights"):
            week.bounds_of(bad)
    assert [round((b - a) / 3600) for a, b in zip(march, march[1:])] == [24, 24, 24, 24, 23, 24, 24]


def test_a_day_in_hundredths_of_a_week(db):
    """20 % used for 2 million: a week holds 10, and a day with one of them is 10 %."""
    db(5, 1), db(6, 1)
    got = _whole({"a1": _account(20)})
    assert [d["sessions"] for d in got["days"]] == [0, 0, 0, 0, 0, 10, 10] and got["week_known"] and got["estimated"]
    db(6, 5, hour=13.9)                                     # after the reading: it doesn't make the week smaller
    assert _whole({"a1": _account(20)})["days"][6]["sessions"] == 60


def test_sessions_background_and_what_nobody_named_are_three(db):
    db(6, 1), db(6, 2, use=SCAN, name="", run_id="r1"), db(6, 1, use=SCAN, name="", run_id="r1"), db(6, 1, use=SCAN, name="", run_id="r2"), db(6, 1, use=None, name="old")
    db(5, 1, use=use_gate.CHILD_SESSION_USE, name="s2")
    got = _whole({"a1": _account(70)})
    hours = got["days"][6].pop("hours")
    assert len(hours) == 24 and [i for i, h in enumerate(hours) if any(h.values())] == [12] and hours[12] == {"sessions": 10, "background": 40, "unknown": 10}
    assert got["days"][6] == {"at": CHICAGO[6], "sessions": 10, "background": 40, "unknown": 10, "calls": 5, "uncounted": 0} and got["days"][5]["sessions"] == 10
    (agent,) = got["background"]["agents"]
    assert (agent["label"], agent["runs"][6], agent["used"][6], agent["cost"], agent["where"]["m0"][6], agent["hit"], agent["hours"][6][:2]) == ("Checks for private information", 2, 40, None, 2, [3], [2, 0])


def test_a_model_without_a_price_is_said_and_never_silently_nothing(db):
    """On 23 December 2026 more than half of a machine's calls were of such a model, and their share stood there as nothing."""
    db(6, 1), db(6, 3, name="s2", model="claude-new-9"), db(6, 3, name="s2", model="claude-new-9"), db(6, 1, model="claude-haiku-5.5"), db(5, 1, use=SCAN, name="", run_id="r", model="")
    got = _whole({"a1": _account(20)})
    assert [(d["calls"], d["uncounted"]) for d in got["days"]] == [(0, 0)] * 5 + [(1, 1), (4, 2)]


def test_work_of_a_plan_nobody_can_measure_is_no_share_of_the_others(db):
    """Codex gave no reading: its 9,000 calls stood in the Claude plans' week."""
    db(6, 1), db(6, 50, name="s2", account="x1", harness="codex", model="gpt-6.3-astra"), db(6, 7, use=SCAN, name="", run_id="r", account="x1", harness="codex", model="gpt-6.3-astra")
    got = _whole({"a1": _account(10), "x1": _account(None, harness="codex", alias="Codex")})
    assert (got["days"][6]["sessions"], got["days"][6]["background"], got["days"][6]["calls"], got["days"][6]["uncounted"]) == (10, 0, 3, 2)
    assert {s["label"]: s["used"] and s["used"][6] for s in got["sessions"]} == {"s1": 10, "s2": None} and got["background"]["agents"][0]["used"] is None
    assert _whole({"a1": _account(10), "x1": _account(50, harness="codex")})["days"][6]["uncounted"] == 0


def test_a_call_without_an_account_or_of_one_that_is_gone_goes_by_its_provider(db):
    db(6, 1), db(6, 1, account=None), db(6, 1, account="signed-out"), db(6, 1, account=None, harness=None), db(6, 1, account=None, harness=None, model="gpt-6-sol")
    got = _whole({"a1": _account(10)})
    assert (got["days"][6]["sessions"], got["days"][6]["uncounted"]) == (40, 1)


def test_a_computer_that_is_off_does_not_make_the_week_smaller(db):
    """What it had settled counts for the size of the week; the day bars are only of those that answer."""
    db(6, 1)
    entry = {"org": "acme", "account": "a1", "model": MODEL, "input_tokens": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0, "output_tokens": 9_000_000, "turns": 1}
    accounts = {"a1": _account(10)}
    readings = week.readings_of(accounts, NOW)
    rows = [("2026-12-20", "off", [entry]), ("2026-12-20", "here", [entry]), ("2026-12-10", "off", [entry]), ("2026-12-20", "off", [{**entry, "paid_by": "api"}])]
    absent = week.settled_work(rows, machines={"off"}, readings=readings)
    assert absent == {"a1": pytest.approx(9 * ONE)}
    data = week.local(dashboard_db.get_conn(), bounds=CHICAGO, readings=readings, now=NOW)
    build = lambda absent: week.build([{"label": "Desk", "data": data}], bounds=CHICAGO, accounts=accounts, label_of=label, absent=absent)["days"][6]["sessions"]  # noqa: E731
    assert (build({}), build(absent)) == (10, 1)
    since = readings["a1"][0]                                       # a day the week began in the middle of
    begins = datetime.fromtimestamp(since, timezone.utc)
    part = week.settled_work([(begins.date().isoformat(), "off", [entry])], machines={"off"}, readings=readings)["a1"] / (9 * ONE)
    assert part == pytest.approx(1 - (begins.hour * 3600 + begins.minute * 60) / 86400)


def test_dollars_and_minutes_stay_apart_from_the_plan(db):
    db(6, 1), db(6, 9, use=REVIEW, name="", paid_by="api", account=None, cost_usd=0.02), db(6, 9, use=REVIEW, name="", paid_by="api", account=None)
    db(6, use="voice.dictation", name="", paid_by="local", account=None, duration_ms=90_000), db(6, use="session.openrouter", name="s1", paid_by="api", account=None, cost_usd=1.5)
    got = _whole({"a1": _account(10)})
    assert got["days"][6]["sessions"] == 10 and got["days"][6]["background"] == 0
    (agent,) = got["background"]["agents"]
    assert agent["used"] is None and agent["cost"][6] == 0.02 and agent["unknown"][6] == 1
    assert [x["minutes"][6] for x in got["local"]] == [1.5]
    (session,) = got["sessions"]
    assert session["used"][6] == 10 and session["cost"][6] == 1.5 and session["plan"] == "Work"


def test_no_plan_that_can_be_told_means_no_share_and_not_zero(db):
    db(6, 1)
    for account in (_account(None), _account(2), _account(50, ends=NOW - 60), _account(50, at="2026-12-01T00:00:00Z"), {"harness": "claude", "alias": "Work"}):
        got = _whole({"a1": account})
        assert got["week_known"] is False and got["days"][6]["sessions"] is None and got["sessions"][0]["used"] is None
    assert _whole({"a1": _account(50, at="")})["week_known"] is False


def test_a_week_whose_use_fell_is_told_from_what_came_after(db):
    """80 % used, then the provider lowers it to 10: the heavy work before says nothing about the 10."""
    db(4, 80); db(6, 10, hour=10)
    whole = {"a1": _account(20)}
    assert week.sizes(whole, {"a1": 90.0})["a1"] == 450                 # what the bare reading would say
    fell = _account(20)
    fell["reading"].update(weekly_fell_at=int(CHICAGO[6]), weekly_fell_to=10)
    since, until = week.readings_of({"a1": fell}, NOW)["a1"]
    assert since == CHICAGO[6] and until > since
    here = week.local(dashboard_db.get_conn(), bounds=CHICAGO, readings={"a1": (since, until)}, now=NOW)["read"]
    size = week.sizes({"a1": fell}, here)["a1"]
    assert size == pytest.approx(10 * here["a1"])                       # ten points of it
    fell["reading"]["weekly_used_percent"] = 11                         # one point tells too little
    assert week.sizes({"a1": fell}, here) == {}
    fell["reading"]["weekly_fell_at"] = NOW - 9 * 86400                 # of a week that is over
    assert week.readings_of({"a1": fell}, NOW)["a1"][0] == fell["reading"]["weekly_resets_at"] - week.WEEK_S


def test_a_plan_that_cannot_be_told_yet_counts_like_the_others_of_its_provider(db):
    db(6, 1)
    alone, beside, other = _whole({"a1": _account(10)}), _whole({"a1": _account(10), "a2": _account(1)}), _whole({"a1": _account(10), "x": _account(1, harness="codex")})
    assert [g["days"][6]["sessions"] for g in (alone, beside, other)] == [10, 5, 10]


def test_two_machines_add_up_and_a_session_is_where_it_ran(db):
    db(6, 1), db(6, 1, use=SCAN, name="", run_id="r1")
    got = _whole({"a1": _account(40)}, machines=2)
    assert got["days"][6]["sessions"] == 20 and got["background"]["agents"][0]["runs"][6] == 2 and got["background"]["agents"][0]["where"]["m1"][6] == 1
    assert [s["id"] for s in got["sessions"]] == ["s1@m0", "s1@m1"]


def test_the_named_ones_and_the_others_are_the_whole_day(db, monkeypatch):
    monkeypatch.setattr(week, "NAMED", 3)
    for i in range(6):
        db(6, 1 + i, name=f"b{i}")
    db(2, 1, name="quiet")                                  # the only one of its day stays named beside a busy one
    got = _whole({"a1": _account(50)})
    assert {s["id"] for s in got["sessions"]} == {"b5@m0", "b4@m0", "quiet@m0"} and got["others"]["n"] == 4
    assert sum(s["used"][6] for s in got["sessions"]) + got["others"]["used"][6] == pytest.approx(got["days"][6]["sessions"], abs=0.05)


def test_every_day_is_fresh_the_ones_that_are_over_too(db):
    db(5, 1), db(6, 1)
    conn, read = dashboard_db.get_conn(), lambda now: week.local(conn, bounds=CHICAGO, readings={}, now=now)["uses"][0]["plans"]["a1"]
    first = read(NOW)
    db(5, 1), db(6, 1)
    assert read(NOW + 60)[5:] == [[2 * x for x in day] for day in first[5:]]


def _paid(**figures):
    """An account as billing.accounts.shown gives it."""
    text = {"every": None, "resets_at": None, **{k: figures.pop(k) for k in ("every", "resets_at") if k in figures}}
    return {"id": "openrouter", "name": "OpenRouter", "as_of": 1, "unexplained": None, **text, **{k: billing.figure(figures.get(k)) for k in billing.FIGURES}}


def test_what_is_left_of_a_plan_and_of_what_is_paid(db):
    db(6, 1), db(2, 1, account="a2")
    accounts = {"a1": _account(40), "a2": _account(None, alias="Personal"), "a3": _account(100, alias="Spare")}
    data = week.local(dashboard_db.get_conn(), bounds=CHICAGO, readings={}, now=NOW)
    got = week.left([{"label": "Desk", "data": data}, {"label": "Home", "data": {"plans": ["a1"]}}], accounts=accounts,
                    paid=[_paid(limit=10.0, left_of_limit=2.5, balance=9.0, today=0.4, every="monthly", resets_at="2027-01-01T00:00:00Z")])
    assert [(x["name"], x["left"], x.get("on")) for x in got] == [("Work", 60, ["Desk", "Home"]), ("Personal", None, ["Desk"]), ("Spare", 0, []), ("OpenRouter", 2.5, None)]
    assert got[3]["unexplained"] is None and got[3]["of"] == 10
    assert got[3]["used"] == 7.5
    # A balance that ends before the limit says nothing of what was used of it.
    assert week.left([], accounts={}, paid=[_paid(limit=10.0, left_of_limit=9.0, balance=0.4)])[0]["used"] is None
    broke = week.left([], accounts={}, paid=[_paid(balance=-0.02)])
    assert broke[0]["left"] == 0 and broke[0]["of"] is None and week.left([], accounts={}, paid=[]) == []


def test_the_most_background_work_could_use_in_a_day(db):
    """Two runs of one and three million: at worst every allowed run is like the heavier day's."""
    db(5, 1, use=SCAN, name="", run_id="r1"), db(6, 3, use=SCAN, name="", run_id="r2"), db(6, 6)
    accounts, limit = {"a1": _account(100)}, {"use": SCAN, "per_day": 4, "state": "on"}
    data = week.local(dashboard_db.get_conn(), bounds=CHICAGO, readings=week.readings_of(accounts, NOW), now=NOW)
    most = lambda controls, machines=1: week.build([{"label": f"m{i}", "data": data} for i in range(machines)], bounds=CHICAGO, accounts=accounts,  # noqa: E731
                                                   label_of=label, controls={SCAN: controls})["background"]["most_in_a_day"]
    assert most([limit]) == 120 and most([limit, {**limit, "state": "stopped"}]) == 240 and most([]) is None        # no limit, nothing to say
    assert most([limit], machines=2) == 120                         # twice the runs, of a week twice as large


def _screen(monkeypatch, machines, *, settled=lambda months: [], **parts):
    monkeypatch.setattr(api.time, "time", lambda: NOW)

    async def there():
        return machines

    async def running(now):
        return {"by_kind": {"sessions": 1, "background": 0, "hours": []}, "machines": [{"label": m["label"], "reachable": m["label"] != "Attic"} for m in machines]}
    for name, value in {"_machines": there, "_running": running, "_accounts": lambda: {"a1": _account(40)}, "_uses": lambda: ([], {}),
                        "_paid_at": lambda: {}, "_paid": lambda recorded: [], "_refuse_unless_operator": lambda request: None, **parts}.items():
        monkeypatch.setattr(api, name, value)
    monkeypatch.setattr(api.history, "settled", settled)
    monkeypatch.setattr(api, "_machine_ids", lambda pubs: {f"id-{p}" for p in pubs})
    return json.loads(asyncio.run(api.get_screen(_request(("days=" + ",".join(map(str, CHICAGO))).encode()))).body)


def test_the_screen_joins_the_machines_and_names_one_that_does_not_answer(db, monkeypatch):
    db(6, 1), db(6, 0, use=REVIEW, name="", paid_by="api", account=None, cost_usd=0.25, provider="openrouter")
    asked = []

    async def peer(machine, path, params):
        asked.append((path, params))
        if machine["label"] == "Attic":
            return {**machine, "data": None, "error": "HTTP 404"}   # still runs older code
        got = await api.get_week_local(_request("&".join(f"{k}={v}" for k, v in params.items()).encode()))
        return {**machine, "data": json.loads(got.body)}
    three = [{"machine_pub": x, "local": x == "a", "label": n} for x, n in (("a", "Desk"), ("b", "Home"), ("c", "Attic"))]
    from tools.dashboard.billing import accounts as paid
    monkeypatch.setattr(paid, "accounts", lambda: {"or": {"provider": "openrouter", "credential": "k"}})
    monkeypatch.setattr(paid, "readings", lambda: {"or": {"as_of": int(NOW - 1800), "today": billing.figure(0.6), "limit": billing.figure(10), "left_of_limit": billing.figure(7), "balance": billing.figure(3)}})
    real = {"_paid": api._paid, "_paid_at": api._paid_at}
    got = _screen(monkeypatch, three, _ask_peer=peer, **real)
    assert got["machines"] == [{"label": "Desk", "missing": []}, {"label": "Home", "missing": []}, {"label": "Attic", "missing": ["days", "working"]}]
    assert sorted((x["id"], x["session"]) for x in got["sessions"]) == [("s1@Desk", "s1@a"), ("s1@Home", "s1@b")]                 # its address has the machine's key
    assert got["days"][6]["sessions"] == 40 and len(asked) == 2     # 40 % in all: both machines' work, on both
    assert got["left"][0]["on"] == ["Desk", "Home"] and got["left"][1]["left"] == 3 and got["left"][1]["unexplained"] is None       # Attic didn't say what it recorded
    got = _screen(monkeypatch, three[:2], _ask_peer=peer, **real)
    assert got["left"][1]["unexplained"] == pytest.approx(0.1) and got["history"]["year"]["bars"][-1]["sessions"] == 0 and "week" not in got


def test_a_part_that_cannot_be_read_is_none_and_the_rest_shows(db, monkeypatch):
    def broken(months):
        raise OSError("locked")
    db(6, 1)
    got = _screen(monkeypatch, [{"machine_pub": "a", "local": True, "label": "Desk"}], settled=broken)
    assert got["history"] is None and got["days"][6]["sessions"] == 40 and got["working"]["sessions"] == 1
    # With a computer off as well nobody knows how large the week is: no share rather than a wrong one.
    async def off(machine, path, params):
        return {**machine, "data": None, "error": "timed out"}
    got = _screen(monkeypatch, [{"machine_pub": "a", "local": True, "label": "Desk"}, {"machine_pub": "b", "local": False, "label": "Home"}], settled=broken, _ask_peer=off)
    assert got["days"][6]["sessions"] is None and got["week_known"] is False and got["machines"][1]["missing"] == ["days"]


def test_what_is_asked_wrongly_is_refused(monkeypatch):
    monkeypatch.setattr(api, "_refuse_unless_operator", lambda request: None)
    good = "days=" + ",".join(map(str, CHICAGO))
    assert asyncio.run(api.get_screen(_request(b"days=1,2"))).status_code == 400
    for bad in ("", good + "&readings=[1]", good + "&paid_at=soon", good + "&paid_at=[1]"):
        assert asyncio.run(api.get_week_local(_request(bad.encode()))).status_code == 400


def test_a_session_whose_work_cannot_be_weighed_is_named_beside_the_heavy_ones(db, monkeypatch):
    monkeypatch.setattr(week, "NAMED", 3)
    for i in range(6):
        db(6, 1 + i, name=f"b{i}")
    db(6, 9, name="new", model="claude-new-9")
    got = _whole({"a1": _account(50)})
    assert {s["label"]: s["used"] is None for s in got["sessions"]} == {"b5": False, "b4": False, "new": True}


def test_no_kind_of_work_goes_by_our_name_for_it():
    names = {"summary.page": "Page summaries"}
    assert [api._plain(use, names) for use in ("summary.page", "librarian.disclosure_scan", "summary.org-overview", "odd")] == [
        "Page summaries", "Checks for private information", "Org overview", "Odd"]


def test_only_the_operator_sees_it():
    for handler in (api.get_screen, api.get_week_local, api.get_plan, api.get_plan_local):
        assert asyncio.run(handler(_request(b""))).status_code == 403


def test_a_limit_that_was_reached_is_remembered_after_it_runs_again(tmp_path, monkeypatch):
    import sqlite3

    from agents import dispatch_db
    monkeypatch.setattr(dispatch_db, "_get_conn", lambda: sqlite3.connect(tmp_path / "dispatch.db"))
    monkeypatch.setattr(use_gate, "_setting", lambda *a: None)
    monkeypatch.setattr(use_gate, "limits", lambda org, use, kind: (2, 9))
    assert [use_gate.admit("x", org="acme", now=NOW + i).allowed for i in range(4)] == [True, True, False, False]
    use_gate.resume("x", org="acme", by="operator", now=NOW + 9)
    assert use_gate.hits(since=NOW) == {"x": [NOW + 2]} and use_gate.hits(since=NOW + 5000) == {}
    november = midnights(datetime(2026, 11, 3, 12, tzinfo=timezone.utc).timestamp(), "America/Chicago")     # 1 November has 25 hours
    for at in (november[4] + 60, november[4] + 24.5 * 3600, november[5] + 60, november[7] - 60):
        use_gate.admit(f"z{at}", org="acme", now=at)
    hours = [[sum(h) for h in zip(*days)] for days in zip(*use_gate.starts_by_hour(november).values())]
    assert [sum(day) for day in hours] == [0, 0, 0, 0, 2, 1, 1] and (hours[4][0], hours[4][23], hours[5][0], hours[6][23]) == (1, 1, 1, 1)


def test_a_limit_stops_the_work_also_when_the_day_cannot_be_remembered(tmp_path, monkeypatch):
    """The page's note stands in the same step as the stop: it must never undo it."""
    import sqlite3

    from agents import dispatch_db

    def store():
        conn = sqlite3.connect(tmp_path / "dispatch.db")
        conn.execute("CREATE TABLE IF NOT EXISTS use_hits (wrong TEXT)")
        return conn
    monkeypatch.setattr(dispatch_db, "_get_conn", store)
    monkeypatch.setattr(use_gate, "_setting", lambda *a: None)
    monkeypatch.setattr(use_gate, "limits", lambda org, use, kind: (1, 9))
    assert [use_gate.admit("x", org="acme", now=NOW + i).allowed for i in range(3)] == [True, False, False]
    assert use_gate.is_stopped("x", org="acme") and use_gate.overview(NOW + 9)[0]["by"] == "limit"


def _shape(x):
    """The names in an answer; of a list, those of its first that has any."""
    if isinstance(x, dict):
        return {k: _shape(v) for k, v in x.items()}
    return next((s for s in map(_shape, x) if s), None) if isinstance(x, list) else None


def test_the_pages_invented_state_has_the_names_of_a_real_answer(db, monkeypatch):
    """The page's own test draws jsdom/screen_state.json. A name only one of the two has is a page that works in its test alone."""
    from pathlib import Path
    db(6, 1), db(6, 1, name="s2", use="session.openrouter", paid_by="api", account=None, cost_usd=0.5), db(6, 1, use=SCAN, name="", run_id="r1")
    db(6, use=REVIEW, name="", paid_by="api", account=None), db(6, use="voice.dictation", name="", paid_by="local", account=None, duration_ms=90_000)
    row = {"org": "acme", "use": SCAN, "kind": "run", "stopped": False, "by": "", "at": None, "per_hour": 1, "per_day": 9, "last_hour": 0, "last_day": 1}
    entry = {"org": "acme", "account": "a1", "model": MODEL, "input_tokens": 1, "cache_creation_tokens": 0, "cache_read_tokens": 0, "output_tokens": 9, "turns": 1}

    async def running_(now):
        return api.running.merge([{"label": "Desk", "machine_pub": "a", "local": True, "data": {
            "running": 1, "spans": [], "since": None, "queued": [], "delayed": [], "started": {}, "approved": []}}], now=now)
    real = _screen(monkeypatch, [{"machine_pub": "a", "local": True, "label": "Desk"}], settled=lambda months: [("2026-12-22", "id-a", [entry])], _running=running_,
                   _uses=lambda: ([row], {}), _paid=lambda recorded: [_paid(today=0.6, limit=10.0, left_of_limit=7.0, balance=3.0)])
    drawn = json.loads((Path(__file__).parent / "jsdom" / "screen_state.json").read_text())
    for state in (real, drawn):
        for agent in state["background"]["agents"]:
            agent["where"], agent["unknown"] = {}, []
        for rows in (state["sessions"], state["background"]["agents"]):
            rows[:] = [{k: next((x[k] for x in rows if x.get(k)), None) for k in {k for x in rows for k in x}}]
        state["left"] = {x["kind"]: x for x in state["left"]}
    assert _shape(real) == _shape(drawn)
