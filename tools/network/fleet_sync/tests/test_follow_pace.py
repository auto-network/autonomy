"""How often a followed organization is asked (auto-7w46n): Autonomy's own feed
once an hour, one a person chose every five minutes, each at a time of its own;
at once when new; less and less while it doesn't answer. The operator's own
machines are not part of this."""
from __future__ import annotations

import asyncio

import pytest

from tools.network import fleet_sync_scheduler as fss
from tools.network.idkit import KeyPair

HOUR = 3600.0
AUTONOMY = ("11111111-2222-3333-4444-555555555555", "ab" * 32)


def _row(name, pub="cd" * 32, uuid="u"):
    return {"rendezvous": f"https://r/l/{name}", "link_pub": pub, "org_uuid": uuid,
            "added_at": "1970-01-01T00:00:00Z"}


class _Rounds:
    """A scheduler whose rounds run every 10 s of a clock the test moves."""

    def __init__(self, tmp_path, monkeypatch):
        self.now = 1_000_000.0
        self.asked: list[tuple[str, float]] = []
        self.rows = {"feed": _row("a", AUTONOMY[1], AUTONOMY[0])}
        self.status: dict[str, dict] = {}
        self.outcome = "ok"
        self.monkeypatch, self.tmp_path = monkeypatch, tmp_path
        monkeypatch.setattr(fss, "materialize_follow_scopes", lambda: [])
        monkeypatch.setattr(fss, "_enabled_follow_rows", lambda: list(self.rows.items()))
        monkeypatch.setattr("tools.graph.cross_org._platform_follow", lambda: AUTONOMY)
        self.start()

    def start(self):
        self.scheduler = fss.FleetSyncScheduler(fss.FleetSyncRuntimeConfig(
            machine_key=KeyPair.generate(), personal_root_pub=KeyPair.generate().public_hex,
            roster_entries=lambda: (), peer_addresses=lambda: {},
            personal_db_path=self.tmp_path / "personal.db"))
        self.scheduler._followed_scopes = lambda: {"feed", *self.rows}
        self.scheduler._follow_clock = lambda: self.now

        self.scheduler._store_for = lambda scope: type(
            "Store", (), {"follow_status": lambda _: self.status.get(scope)})()

        async def pull(scope, row):
            self.asked.append((scope, self.now))
            self.status[scope] = {"at": self.now, "outcome": self.outcome}
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

        self.scheduler._sync_follow_scope = pull

    def run(self, seconds):
        """The times something was asked during the next *seconds*."""
        before = len(self.asked)
        end = self.now + seconds
        while self.now < end:
            asyncio.run(self.scheduler._sync_follow_scopes(0.0))
            self.now += 10
        return self.asked[before:]


@pytest.fixture
def rounds(tmp_path, monkeypatch):
    return _Rounds(tmp_path, monkeypatch)


def test_it_is_asked_at_once_and_then_about_once_an_hour(rounds):
    asked = [at for _scope, at in rounds.run(24 * HOUR)]
    assert asked[0] == 1_000_000.0
    assert 19 <= len(asked) <= 32
    gaps = [b - a for a, b in zip(asked, asked[1:])]
    assert all(0.75 * HOUR <= gap <= 1.25 * HOUR + 10 for gap in gaps)
    assert len(set(gaps)) > 5   # not in step with every other installation


def test_one_a_person_chose_is_asked_about_every_five_minutes(rounds):
    rounds.rows = {"feed": _row("b")}
    asked = [at for _scope, at in rounds.run(HOUR)]
    assert 9 <= len(asked) <= 17
    assert all(225 <= b - a <= 385 for a, b in zip(asked, asked[1:]))


def test_the_last_try_survives_a_restart(rounds):
    first = rounds.run(600)[0][1]
    for _ in range(5):
        rounds.start()
        assert rounds.run(300) == []
    rounds.start()
    later = rounds.run(1.25 * HOUR)
    assert later and later[0][1] - first >= 0.75 * HOUR


def test_a_restart_does_not_hold_back_what_was_followed_since(rounds):
    rounds.run(600)
    rounds.rows["feed"]["added_at"] = "1970-01-12T14:00:00Z"   # after the last try
    rounds.start()
    assert rounds.run(10)


def test_a_clock_that_was_wrong_does_not_silence_it(rounds):
    rounds.run(10)
    rounds.status["feed"]["at"] = rounds.now + 10 * 365 * 24 * HOUR
    rounds.start()
    assert rounds.run(10)


def test_after_a_failure_a_restart_waits_a_minute_not_an_hour(rounds):
    rounds.outcome = "unreachable"
    rounds.run(10)
    rounds.start()
    assert rounds.run(30) == []
    assert rounds.run(60)


def test_a_new_follow_is_asked_at_once(rounds):
    rounds.run(600)
    rounds.rows["second"] = _row("b")
    assert [scope for scope, _at in rounds.run(200)] == ["second"]


def test_a_new_link_or_following_again_asks_at_once(rounds):
    rounds.run(600)
    rounds.rows["feed"] = _row("c", "ef" * 32)
    assert len(rounds.run(200)) == 1
    row = dict(rounds.rows.pop("feed"), added_at="1970-01-12T14:15:00Z")
    assert rounds.run(60) == []
    rounds.rows["feed"] = row
    assert len(rounds.run(200)) == 1


@pytest.mark.parametrize("outcome", ["unreachable", "no_frontier", RuntimeError("x")])
def test_while_it_does_not_answer_the_pauses_grow_to_an_hour(rounds, outcome):
    rounds.outcome = outcome
    asked = [at for _scope, at in rounds.run(24 * HOUR)]
    gaps = [b - a for a, b in zip(asked, asked[1:])]
    assert 45 <= gaps[0] <= 85
    assert gaps[3] > 3 * gaps[0]
    assert max(gaps) <= 1.25 * HOUR + 10
    assert len(asked) <= 40
    rounds.outcome = "ok"
    rounds.run(1.25 * HOUR + 20)
    # Answered once, a later failure starts small again.
    rounds.outcome = outcome
    later = [at for _scope, at in rounds.run(1.25 * HOUR + 200)]
    assert later[1] - later[0] <= 85


def test_one_that_fails_does_not_hold_up_another(rounds):
    rounds.outcome = RuntimeError("x")
    rounds.rows["second"] = _row("b")
    assert {scope for scope, _at in rounds.run(10)} == {"feed", "second"}
