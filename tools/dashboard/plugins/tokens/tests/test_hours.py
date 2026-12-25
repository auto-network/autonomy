"""What a few sessions used in the last twelve hours."""
import asyncio
import json

import pytest

from tools.dashboard.plugins.tokens import week
from tools.dashboard.plugins.tokens.entrypoints import api
from tools.dashboard.plugins.tokens.tests.test_plan import ENDS, H, NOW, db  # noqa: F401

THIS = NOW // H * H


@pytest.fixture
def fleet(db, monkeypatch):  # noqa: F811
    """One plan, half used since ten hours ago; and this machine."""
    machines = [{"label": "Desk", "machine_pub": "aa" * 32, "local": True}]
    reading = {"updated_at": "2026-12-25T01:00:00Z", "weekly_used_percent": 50.0, "weekly_resets_at": ENDS, "weekly_fell_at": NOW - 10 * H, "weekly_fell_to": 0.0}
    monkeypatch.setattr(api, "_accounts", lambda: {"a1": {"account": "a1", "alias": "Work", "harness": "claude", "reading": reading}})
    monkeypatch.setattr(api.time, "time", lambda: NOW)
    monkeypatch.setattr(api, "_hours_kept", (0.0, None, {}))

    async def here():
        return machines
    monkeypatch.setattr(api, "_machines", here)
    return machines


class _Asked:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return json.loads(self.body)


def _ask(items, handler=None):
    r = asyncio.run((handler or api.post_hours)(_Asked(json.dumps(items))))
    return r.status_code, json.loads(r.body)


def _items(**items):
    return _ask({"items": items})[1]


def test_twelve_hours_the_one_that_runs_last_in_the_measure_of_the_page(db, fleet):  # noqa: F811
    db(THIS - 3 * H + 5, 3), db(THIS - 3 * H + 3000, 1, name="s2"), db(THIS - H, 1, name="other"), db(THIS - 12 * H, 9), db(THIS - 11 * H, 2, use="librarian.x")
    got = _items(page=["s1", "s2", "s2"], yard=["s2"], quiet=["nobody"], empty=[])
    # Five million since the reset are the half: a million is ten percent.
    assert {k: {i: p for i, p in enumerate(v) if p} for k, v in got["items"].items()} == {"page": {0: 20.0, 8: 40.0}, "yard": {8: 10.0}, "quiet": {}, "empty": {}}
    assert got["from"] == THIS - 11 * H and got["missing"] == [] and all(len(v) == 12 for v in got["items"].values())


def test_a_session_is_looked_for_on_its_own_computer(db, fleet, monkeypatch):  # noqa: F811
    fleet.append({"label": "Home", "machine_pub": "bb" * 32, "local": False})
    asked = []

    async def peer(machine, path, params, body=None):
        asked.append((path, body["sessions"]))
        one = {"a1": [0.0] * 11 + [week._weight("claude-haiku-5-5", (0, 0, 0, 1_000_000))]}
        return {**machine, "data": {"sessions": {"s1": one, "s2": one}, "unmeasured": ["s1"], "read": {"a1": 0.0}}}
    monkeypatch.setattr(api, "_ask_peer", peer)
    db(THIS - 2 * H, 5), db(THIS - 2 * H, 3, name="s2", account="a2")
    got = _items(page=["s1@desk", "s2@Home", "s3"], yard=["s4@" + "BB" * 32])
    assert asked == [("/api/tokens/hours/local", ["s2", "s3", "s4"])]
    assert got["items"]["page"][-3:] == [50.0, 0.0, 10.0] and not any(got["items"]["yard"])       # s1 there is another one
    _items(page=["s3", "s2@home", "s1@Desk"], yard=["s4@" + "BB" * 32])
    assert len(asked) == 1                                                       # the same question within minutes


def test_a_computer_that_does_not_answer_is_named_and_asked_again(db, fleet, monkeypatch):  # noqa: F811
    fleet.append({"label": "Home", "machine_pub": "bb" * 32, "local": False})
    asked = []

    async def silent(machine, path, params, body=None):
        asked.append(path)
        return {**machine, "data": None, "error": "x"}
    monkeypatch.setattr(api, "_ask_peer", silent)
    monkeypatch.setattr(api, "_settled", lambda now: None)
    db(THIS - H, 1)
    for _ in range(2):
        got = _items(page=["s1"])
    assert got["missing"] == ["Home"] and got["items"] == {"page": None} and len(asked) == 2


def test_twelve_zeros_mean_that_nobody_worked(db, fleet):  # noqa: F811
    db(THIS - H, 1), db(THIS - H, 1, name="key", paid_by="api", account=None, cost_usd=0.5), db(THIS - H, 1, name="new", model="claude-new-9"), db(THIS - H, 1, name="other", account="x9", harness="codex")
    got = _items(key=["key"], new=["new"], other=["other"], mixed=["key", "s1"], nobody=["s7"])["items"]
    assert (got["key"], got["new"], got["other"]) == (None, None, None) and got["mixed"][10] > 0 and got["nobody"] == [0.0] * 12


@pytest.mark.parametrize("body", [None, [], {}, {"items": {}}, {"items": ["s1"]}, {"items": {"a": "s1"}}, {"items": {"a": [1]}}, {"items": {"a": [""]}}, {"items": {"a": ["s" * 301]}},
                                  {"items": {"a": [f"s{i}" for i in range(41)]}}, {"items": {str(i): [] for i in range(31)}}])
def test_what_makes_no_question(db, fleet, body):  # noqa: F811
    assert _ask(body)[0] == 400


def test_a_machine_says_its_part_of_the_week_also_without_any_of_them(db):  # noqa: F811
    db(NOW - H, 1)
    status, got = _ask({"sessions": [], "readings": {"a1": [NOW - 2 * H, NOW]}}, api.post_hours_local)
    assert status == 200 and got["sessions"] == {} and got["read"]["a1"] > 0
    assert _ask({"sessions": []}, api.post_hours_local)[0] == 400 and _ask(None, api.post_hours_local)[0] == 400
