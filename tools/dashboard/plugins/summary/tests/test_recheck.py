"""A session is asked whether its open questions still need an answer."""
import time
from types import SimpleNamespace

import pytest

from tools.dashboard.plugins.summary import asks, recheck, runtime
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env

H = 3600
START = 1_800_000_000.0


class World:
    def __init__(self, monkeypatch):
        self.e = Env()
        self.look = {"times": [], "ended": False, "up": True, "changed": 0.0}
        self.acted = 0.0
        monkeypatch.setattr(asks, "now_iso", lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.e.now)))
        self.r = self.new()

    def new(self):
        return recheck.Rechecks(self.e.svc, look=lambda org, refs: ({r: self.look for r in refs if self.look}, self.acted))

    def ask(self, q="q1", session="s1", old=False, **kw):
        raw = {**GOOD, "id": q, "ask": f"Should {q} go ahead now?", **kw}
        self.e.svc.submit("autonomy", session, f"{session}@alpha", "B", raw, subject=f"{session}@tag")
        self.e.svc.tick("autonomy")
        key = f"{session}@tag:{q}"
        row = self.e.store.get("autonomy", key)
        assert row["state"] == "shown"
        if old:
            row.pop("recheck")
            self.e.store.write("autonomy", key, row)
        return key

    def run(self, hours, step=60):
        until = self.e.now + hours * H
        while self.e.now < until:
            self.e.now += step
            self.r.tick("autonomy")

    def acts(self):
        self.acted = self.e.now

    def rec(self, key):
        return self.e.store.get("autonomy", key).get("recheck") or {}

    def page(self, key):
        return asks.page_ask(self.e.svc.card("autonomy", key), key).get("recheck")

    def keep(self, key, reason="the desk rule waits for it"):
        return recheck.keep(self.e.svc, "autonomy", key, reason)


@pytest.fixture
def w(monkeypatch):
    return World(monkeypatch)


def test_once_three_hours_after_the_question_in_one_message_for_all(w):
    a, b = w.ask("q1"), w.ask("q2")
    w.run(1)
    w.acts()
    w.run(1.9)
    assert w.e.sent == []
    w.run(0.2)
    assert len(w.e.sent) == 1 and "q1 " in w.e.sent[0] and "q2 " in w.e.sent[0] and "Do they still need" in w.e.sent[0]
    assert w.page(a) is None and w.rec(b)["delivered_at"]
    w.keep(a), w.keep(b)
    w.acts()
    w.run(30)
    assert len(w.e.sent) == 1                    # nothing changed: not daily either


def test_after_the_operator_wrote_at_most_once_in_three_hours(w):
    key = w.ask()
    w.run(0.5)
    w.look["times"] = [w.e.now]
    w.run(0.05)
    assert w.e.sent == []                       # the session reads that first
    w.run(0.1)
    assert len(w.e.sent) == 1
    w.keep(key)
    w.run(0.5)
    w.acts()
    w.look["times"].append(w.e.now)
    w.run(1)
    assert len(w.e.sent) == 1
    w.run(2)
    assert len(w.e.sent) == 2
    assert w.rec(key)["log"][-1]["what"] == "asked: wrote"


def test_words_from_before_the_question_are_no_reason(w):
    w.look["times"] = [w.e.now - 60]
    w.ask()
    w.run(2.9)
    assert w.e.sent == []


@pytest.mark.parametrize("changes", [False, True])
def test_daily_only_if_something_changed(w, changes):
    key = w.ask()
    w.run(1)
    w.acts()
    w.run(2.1)
    w.keep(key)
    w.run(1)
    w.acts()
    if changes:
        w.look["changed"] = w.e.now
    w.run(18)
    assert len(w.e.sent) == 1
    w.run(6)
    assert len(w.e.sent) == (2 if changes else 1)


def test_nobody_is_woken_before_the_operator_did_something_again(w):
    key = w.ask()
    w.run(12)
    assert w.e.sent == []
    w.acts()
    w.run(0.1)
    assert len(w.e.sent) == 1
    w.keep(key)
    w.look["times"], w.look["changed"] = [w.e.now + 60], w.e.now + 60
    w.run(40)
    assert len(w.e.sent) == 1
    w.acts()
    w.run(0.1)
    assert len(w.e.sent) == 2


def test_an_older_question_waits_until_they_write_there(w):
    old = w.ask("q1", old=True)
    w.run(1)
    w.acts()
    w.run(40)
    assert w.e.sent == []
    new = w.ask("q2")
    w.run(1)
    w.acts()
    w.run(3)
    assert len(w.e.sent) == 1 and "q1 " not in w.e.sent[0]          # the new one's hours are not the old one's
    w.keep(new)
    w.acts()
    w.look["times"] = [w.e.now]
    w.run(4)
    assert len(w.e.sent) == 2 and "q1 " in w.e.sent[1] and w.rec(old)["asked_at"]


def asked(w, *keys):
    w.look["times"] = [w.e.now + 1]
    w.run(0.2)
    assert all(w.rec(k)["asked_at"] for k in keys)


def test_no_reply_in_an_hour_and_any_reply_ends_it(w):
    a, b, c = w.ask("q1"), w.ask("q2"), w.ask("q3")
    asked(w, a, b, c)
    w.run(0.8)
    assert w.page(a) is None
    w.run(0.2)
    since = w.e.store.get("autonomy", a)["created_at"]
    assert w.page(a) == {"state": "silent", "since": since, "counts": False}
    assert w.keep(a)["status"] == "kept" and w.page(a) is None
    w.e.svc.withdraw("autonomy", b)
    w.ask("q3", why="Two members still wait at the desk.")
    assert w.page(c) is None
    assert [x["what"] for x in w.rec(c)["log"]] == ["asked: wrote", "no reply", "asked again"]


def test_a_withdrawal_in_reply_is_counted_as_one(w):
    key = w.ask()
    asked(w, key)
    w.e.svc.withdraw("autonomy", key)
    assert w.rec(key)["log"][-1]["what"] == "withdrawn"


@pytest.mark.parametrize("kw", [{"holds_up": "Saturday's workshop can't be announced"}, {"why": "It deletes the old loans."}])
def test_what_holds_work_up_or_cannot_be_undone_stays_in_the_count(w, kw):
    key = w.ask(**kw)
    asked(w, key)
    w.run(1.1)
    assert w.page(key)["state"] == "silent" and w.page(key)["counts"] is True


def test_the_hour_stands_still_while_the_machine_is_down(w):
    key = w.ask()
    asked(w, key)
    w.look["up"] = False
    w.run(5)
    assert w.page(key) is None
    w.look["up"] = True
    w.run(0.7)
    assert w.page(key) is None
    w.run(0.4)
    assert w.page(key)["state"] == "silent"


def test_so_it_does_while_this_machine_was_down_and_a_restart_forgets_little(w):
    key = w.ask()
    asked(w, key)
    w.run(0.6)
    w.e.now += 5 * H
    w.r = w.new()
    w.run(0.2)
    assert w.page(key) is None and w.rec(key)["waited"] >= 1800
    w.run(0.4)
    assert w.page(key)["state"] == "silent"


def test_a_session_unknown_here_is_neither_asked_nor_late(w):
    key = w.ask()
    asked(w, key)
    w.look = None
    w.run(5)
    assert w.page(key) is None


def test_the_hour_runs_from_delivery_or_else_from_the_first_attempt(w):
    key = w.ask()
    w.e.live = False
    asked(w, key)
    w.run(0.6)
    w.e.live = True
    w.run(0.1)
    assert len(w.e.sent) == 1
    w.run(0.7)
    assert w.page(key) is None
    w.run(0.4)
    assert w.page(key)["state"] == "silent"
    other = w.ask("q9", session="s2")
    w.e.live = False
    asked(w, other)
    w.run(1)
    assert w.page(other)["state"] == "silent"


def test_an_ended_session_is_not_written_to_and_is_asked_when_it_is_back(w):
    key = w.ask()
    w.look["ended"] = True
    asked(w, key)
    w.run(1.1)
    assert w.page(key)["state"] == "ended" and w.e.sent == []
    w.acts()
    w.run(30)
    assert w.e.sent == []
    w.look["ended"] = False
    w.run(0.1)
    assert len(w.e.sent) == 1 and w.page(key) is None


def test_a_third_keep_with_nothing_new_confirms_nothing(w):
    key, first = w.ask(), ""
    for n in range(1, 4):
        w.run(0.5)
        w.acts()
        w.look["times"] = [w.e.now]
        w.run(4)
        assert len(w.e.sent) == n
        out = w.keep(key)
        first = first or w.rec(key)["kept_at"]
        assert out["keeps"] == n and w.keep(key)["keeps"] == n     # said twice, it counts once
    assert "no longer counts" in out["note"]
    assert w.page(key) == {"state": "kept", "since": first, "counts": False}
    w.e.now += 60
    w.look["changed"] = w.e.now
    w.acts()
    w.look["times"] = [w.e.now + 1]
    w.run(4)
    assert w.keep(key)["keeps"] == 1 and w.page(key) is None


@pytest.mark.parametrize("reason", ["", "  ", "yes", None])
def test_keep_says_what_waits_for_it(w, reason):
    key = w.ask()
    assert w.keep(key, reason)["status"] == "rejected" and not w.rec(key).get("kept_at")


def test_keeping_changes_nothing_the_operator_sees(w):
    key = w.ask()
    before = w.page(key), asks.page_ask(w.e.svc.card("autonomy", key), key)
    w.run(1)
    w.keep(key, "Saturday's desk rule waits for it")
    assert (w.page(key), asks.page_ask(w.e.svc.card("autonomy", key), key)) == before
    assert w.rec(key)["waits_for"] == "Saturday's desk rule waits for it"


def test_an_answer_to_one_out_of_date_reaches_the_session_with_a_warning(w):
    key = w.ask()
    asked(w, key)
    w.run(1.1)
    w.e.svc.answer("autonomy", key, "coord", "", "op")
    assert "have not confirmed it since" in w.e.sent[-1] and "say so on the card" in w.e.sent[-1]
    other = w.ask("q2")
    w.e.svc.answer("autonomy", other, "coord", "", "op")
    assert "confirmed" not in w.e.sent[-1]


def test_the_operators_switch_stops_every_message_and_the_hour(w):
    key, other = w.ask(), working(w, "q2")
    asked(w, key)
    w.e.sent.clear()
    on = [False]
    w.r.on = lambda: on[0]
    w.acts()
    w.run(9)
    assert w.e.sent == [] and w.page(key) is None
    on[0] = True
    w.run(1.1)
    assert w.page(key)["state"] == "silent" and any("no new words" in m for m in w.e.sent)


def test_a_switch_that_cannot_be_read_counts_as_off(monkeypatch):
    from tools.graph import settings_ops
    row = {"payload": {"enabled": False}}
    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **k: row)
    assert runtime.rechecks_on() is True        # nothing said: on
    row["payload"]["rechecks"] = False
    assert runtime.rechecks_on() is False
    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **k: None)
    assert runtime.rechecks_on() is True        # no row at all

    def broken(*a, **k):
        raise OSError("database is locked")
    monkeypatch.setattr(settings_ops, "read_set_key", broken)
    assert runtime.rechecks_on() is False


def test_an_answer_during_the_hour_ends_it(w):
    key = w.ask()
    asked(w, key)
    w.e.svc.answer("autonomy", key, "coord", "", "op")
    w.run(2)
    assert not w.rec(key).get("state") and w.keep(key) == {"status": "answered"}


def test_the_dashboards_own_cards_are_never_rechecked(w):
    w.e.svc.file_own("autonomy", "tag", "alpha", {**GOOD, "id": "own"}, {"kind": "x"})
    w.look["times"] = [w.e.now + 1]
    w.run(5)
    assert w.e.sent == []


def test_who_takes_a_question_over_stands_by_it(w):
    key = w.ask()
    asked(w, key)
    w.run(1.1)
    w.e.svc.release("autonomy", "s1", "s2@alpha", "tag")
    assert w.page(key) is None and w.rec(key)["log"][-1]["what"] == "taken over"


def test_an_older_graph_sends_the_command_as_a_question(w):
    out = w.e.svc.submit("autonomy", "s1", "s1@alpha", "B", {"ask": "keep q1 the desk rule waits for it"}, subject="s1@tag")
    assert out["status"] == "rejected" and "older than this command" in out["error"]


def test_what_is_known_of_each_session(monkeypatch):
    """Words to one session of a project count for the others in it; a machine
    that lists no session is not up; an overview is something new."""
    refs = ["s1@alpha", "s2@alpha", "s3@beta"]
    found = {"s1@alpha": {"times": [], "ended": False}, "s2@alpha": {"times": [50.0], "ended": False},
             "s3@beta": {"times": [70.0], "ended": False}}
    monkeypatch.setattr(runtime, "_attention_look", lambda org, r, since: found)
    monkeypatch.setattr(runtime, "machine_label", lambda: "Alpha")
    monkeypatch.setattr(runtime, "_sessions_everywhere", lambda: {"s1@alpha": {}})
    monkeypatch.setattr(runtime, "_projects_load", lambda org: {"desk": {"members": [{"session": "s1"}, {"session": "s2"}]}})
    monkeypatch.setattr(runtime, "newest_overviews", lambda org, names: {"s1": {"at": "2026-12-22T10:00:00Z"}})
    e, said = Env(), []
    monkeypatch.setattr(runtime, "ask_service", lambda: e.svc)
    monkeypatch.setattr(runtime, "message_service", lambda: SimpleNamespace(current=lambda org: said))
    got, acted = runtime._recheck_look("autonomy", refs)
    assert acted == 70.0                        # they wrote to s3
    e.svc.answers.all = lambda org: {"q": {"at": "2026-12-22T09:00:00Z", "dismissed_at": "2026-12-22T09:30:00Z"}}
    assert runtime._recheck_look("autonomy", refs)[1] == asks._ts("2026-12-22T09:30:00Z")
    said.append(("m", {"at": "2026-12-22T09:45:00Z"}))
    assert runtime._recheck_look("autonomy", refs)[1] == asks._ts("2026-12-22T09:45:00Z")
    assert got["s1@alpha"] == {"times": [50.0], "ended": False, "up": True, "changed": asks._ts("2026-12-22T10:00:00Z")}
    assert got["s3@beta"] == {"times": [70.0], "ended": False, "up": False, "changed": 0.0}


def test_only_its_own_session_keeps_a_question(monkeypatch):
    import asyncio
    import json

    from tools.dashboard.plugins.summary import librarian
    from tools.dashboard.plugins.summary.entrypoints import api
    e = Env()
    monkeypatch.setattr(librarian, "subject", lambda s: f"{s}@tag")
    monkeypatch.setattr(runtime, "ask_service", lambda: e.svc)
    e.submit({**GOOD, "id": "q1"})
    e.svc.tick("autonomy")

    def send(session, body):
        monkeypatch.setattr(api, "_caller_session", lambda _r: (session, "autonomy"))

        async def read():
            return body
        out = asyncio.run(api.post_keep(SimpleNamespace(path_params={"ask_id": "q1"}, json=read)))
        return out.status_code, json.loads(out.body)
    assert send("s2", {"reason": "the desk rule waits for it"}) == (200, {"status": "missing"})
    assert send("s1", {"reason": ""})[0] == 400
    assert send("s1", [])[0] == 400
    assert send("s1", {"reason": "the desk rule waits for it"}) == (200, {"status": "kept", "keeps": 0})


# ── a card with work under way ──────────────────────────────────────────

WORDS = {"headline": "Two of the three rules are in, and the desk already uses them.",
         "detail": "I checked every loan since October against both rules and none was refused wrongly. The third rule needs the list of "
                   "volunteers, which I read next. Nothing changes for members until all three are in."}


def working(w, q="q1"):
    key = w.ask(q)
    w.e.svc.answer("autonomy", key, "coord", "", "op")
    w.e.sent.clear()
    return key


def test_a_quiet_card_reminds_its_session_once_until_it_reports(w):
    key = working(w)
    w.run(0.9)
    w.acts()
    w.run(0.05)
    assert w.e.sent == []
    w.run(0.2)
    assert len(w.e.sent) == 1 and "no new words for over an hour" in w.e.sent[0] and "q1" in w.e.sent[0]
    w.acts()
    w.run(5)
    assert len(w.e.sent) == 1
    w.e.svc.progress("autonomy", key, step=1, **WORDS)
    w.e.svc.tick("autonomy")
    w.run(0.5)
    w.acts()
    w.run(0.4)
    assert len(w.e.sent) == 1
    w.run(0.3)
    assert len(w.e.sent) == 2


@pytest.mark.parametrize("how", ["dismissed", "older than a week"])
def test_nobody_is_reminded_of_a_card_that_has_left_the_page(w, how):
    key = working(w)
    w.e.svc.dismiss("autonomy", key) if how == "dismissed" else setattr(w.e, "now", w.e.now + 8 * 24 * H)
    w.acts()
    w.run(2)
    assert w.e.sent == [] and asks.gone(w.e.svc.card("autonomy", key), w.e.now)


def test_nobody_is_reminded_while_the_operator_is_away(w):
    working(w)
    w.run(9)
    assert w.e.sent == []
    w.acts()
    w.run(0.1)
    assert len(w.e.sent) == 1


@pytest.mark.parametrize("change", [
    lambda a: a["work"].update(state="done"), lambda a: a["work"].update(state="failed"), lambda a: a["work"].update(quiet=True),
    lambda a: a["work"].update(yours=True), lambda a: a.update(dismissal=True), lambda a: a.update(delivery="waiting")])
def test_a_card_that_owes_no_words_is_left_alone(w, change):
    key = working(w)
    row = w.e.store.get("autonomy", key)
    change(row["answer"])
    assert recheck.quiet_since(row) == 0.0


def test_a_reminder_that_did_not_arrive_is_tried_again(w):
    working(w)
    w.run(1.1)
    w.e.live = False
    w.acts()
    w.run(0.2)
    w.e.live = True
    w.run(0.05)
    assert len(w.e.sent) == 1


@pytest.mark.parametrize("held", [False, True])
def test_the_status_writers_never_say_that_an_uncounted_question_waits(w, held):
    key = w.ask(**({"holds_up": "Saturday's workshop can't be announced"} if held else {}))
    row = w.e.svc.card("autonomy", key)
    before = recheck.state_of(row)
    asked(w, key)
    w.run(1.1)
    row = w.e.svc.card("autonomy", key)
    assert (asks.told_state(row) == recheck.UNCOUNTED_STATE) is not held
    assert (recheck.state_of(row) != before) is not held             # a change, so what they wrote is written anew
