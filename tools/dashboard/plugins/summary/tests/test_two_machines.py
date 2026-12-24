"""An answer is never lost between two machines (found 2026-12-22).

Two dashboards, each with its own copy of every row. As the sync engine does,
a sync keeps, for each row, the write with the newest timestamp of its
author's clock. The session and its card live on SJC; the operator answers on
Home."""
import copy
import itertools
import random
from datetime import datetime, timedelta, timezone

import pytest

from tools.dashboard.plugins.summary import answers, asks, messages, runtime, successor, updates
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, OPEN

KEY = "s1@sjc:q1"
WORDS = updates.EXAMPLE["working"]
T0 = datetime(2026, 12, 22, 20, 0, 0, tzinfo=timezone.utc)


class Copy:
    """One machine's copy of one set: each row with its author's timestamp."""

    def __init__(self, machine, schema):
        self.m, self.schema, self.rows_, self.stamp = machine, schema, {}, {}

    def rows(self, org, prefix=None):
        return [(k, dict(v)) for k, v in sorted(self.rows_.items()) if prefix is None or k.startswith(prefix + ":")]

    def all(self, org):
        return dict(self.rows(org))

    def get(self, org, key):
        return dict(self.rows_[key]) if key in self.rows_ else None

    def write(self, org, key, row):
        from tools.dashboard.plugins.summary.entrypoints import schemas
        runtime.validate_row(getattr(schemas, self.schema), row)
        # Never older than a row this machine has received: the engine refuses
        # such a write until its clock is past it.
        newest = max((s[0] for s in self.stamp.values()), default=self.m.now())
        self.rows_[key], self.stamp[key] = dict(row), (max(self.m.now(), newest + timedelta(microseconds=1)), self.m.name)
        self.m.writers.setdefault((self.schema, key), set()).add(self.m.name)


class Machine:
    def __init__(self, world, name, skew=0):
        self.world, self.name, self.skew, self.writers, self.heard = world, name, skew, world.writers, []
        self.asks, self.ops = Copy(self, "SessionAskV1"), Copy(self, "AskAnswerV1")
        self.msgs, self.replies = Copy(self, "SessionMessageV1"), Copy(self, "SessionMessageReplyV1")
        self.svc = asks.AskService(self.asks, notify=lambda *a: True, deliver=self.deliver, clock=lambda: self.now().timestamp(),
                                   answers=self.ops, tag=lambda: name)
        self.heirs = Copy(self, "SessionSuccessorV1")
        self.after = successor.SuccessionService(self.heirs, self.svc, ended=lambda n: n in world.ended, of_org=lambda o, n: n not in world.others,
                                                 here=lambda: {"home": "Home", "sjc": "SJC"}[name], tag=lambda: name)
        self.mail = messages.MessageService(self.msgs, self.replies, deliver=self.deliver, clock=lambda: self.now().timestamp(),
                                            tag=lambda: name, follow=self.after.follow)

    def now(self):
        return self.world.t + timedelta(seconds=self.skew)

    def deliver(self, ref, text, cid):
        if ref.partition("@")[0] in self.world.ended or not self.world.session_runs:
            return False
        self.world.heard.append((ref, text))
        return True


class World:
    def __init__(self, monkeypatch, home_skew=0, sjc_skew=0):
        self.t, self.writers, self.heard, self.session_runs, self.ended, self.others = T0, {}, [], True, set(), set()
        self.home, self.sjc = Machine(self, "home", home_skew), Machine(self, "sjc", sjc_skew)
        self.on = self.sjc
        monkeypatch.setattr(asks, "now_iso", lambda: self.on.now().strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.at(self.sjc).submit("autonomy", "s1", "s1@SJC", "B", GOOD, subject="s1@sjc")
        self.at(self.sjc).tick("autonomy")
        self.sync()

    def at(self, machine):
        """Do the next thing on *machine*, a second later."""
        self.t += timedelta(seconds=1)
        self.on = machine
        return machine.svc

    def sync(self):
        for name in ("asks", "ops", "msgs", "replies", "heirs"):
            a, b = getattr(self.home, name), getattr(self.sjc, name)
            for k in set(a.rows_) | set(b.rows_):
                src, dst = (a, b) if a.stamp.get(k, (datetime.min.replace(tzinfo=timezone.utc), "")) >= \
                    b.stamp.get(k, (datetime.min.replace(tzinfo=timezone.utc), "")) else (b, a)
                dst.rows_[k], dst.stamp[k] = copy.deepcopy(src.rows_[k]), src.stamp[k]       # nothing is shared, inside a row either

    def settle(self):
        for _ in range(3):
            self.sync()
            self.t += timedelta(seconds=70)
            self.passes()
        self.sync()

    def passes(self):
        """One pass of the asks loop on each machine (entrypoints/api.py)."""
        for m in (self.sjc, self.home):
            self.at(m).tick("autonomy")
            m.after.tick("autonomy")
            m.mail.tick("autonomy", f"@{m.name}:")

    def card(self, m):
        return m.svc.card("autonomy", KEY)

    def one_writer_each(self):
        return {k: v for k, v in self.writers.items() if len(v) > 1} == {}


SKEWS = [(0, 0), (-60, 0), (60, 0), (0, -60)]


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("told", [True, False])
def test_an_answer_survives_whatever_the_other_machine_writes_and_in_either_order(monkeypatch, home, sjc, told):
    """Before: the session's machine wrote the card before the answer synced,
    and the answer was gone."""
    for order in itertools.permutations(["answer", "resend", "sync"]):
        w = World(monkeypatch, home, sjc)
        for what in order:
            if what == "answer":
                out = w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
                assert out["status"] == "answered" and w.card(w.home)["state"] == "answered"
                if told:                                             # the other machine hears of it before the sync
                    w.at(w.sjc).apply("autonomy", KEY, out["op"])
            elif what == "resend":                                   # any write of the card by its own machine
                w.at(w.sjc).submit("autonomy", "s1", "s1@SJC", "B", {**GOOD, "why": "Reworded."}, subject="s1@sjc")
                w.at(w.sjc).tick("autonomy")
            else:
                w.sync()
        w.settle()
        for m in (w.home, w.sjc):
            c = w.card(m)
            assert (c["state"], c["answer"]["option"], c["answer"]["delivery"]) == ("answered", "coord", "delivered"), (order, m.name)
        assert sum("Answer from the operator" in t for _r, t in w.heard) == 1, order
        assert w.one_writer_each()


@pytest.mark.parametrize("home,sjc", SKEWS)
def test_reports_and_the_answer_meet(monkeypatch, home, sjc):
    w = World(monkeypatch, home, sjc)
    early = w.at(w.sjc).progress("autonomy", KEY, step=1, **WORDS)
    assert early["status"] == "no answer yet" and "try again" in early["error"]
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    w.sync()
    assert w.at(w.sjc).progress("autonomy", KEY, step=1, **WORDS)["status"] == "ok"    # before its loop came round
    w.settle()
    for m in (w.home, w.sjc):
        a = w.card(m)["answer"]
        assert a["work"]["state"] == "working" and a["work"]["update"]["headline"] == WORDS["headline"]
        assert a["work"]["at"] > a["at"]                                              # so it shows as new, whatever the clock
    assert w.at(w.home).progress("autonomy", KEY, step=2)["status"] == "elsewhere" and w.one_writer_each()


def test_the_session_machine_is_away_when_they_answer(monkeypatch):
    w = World(monkeypatch)
    w.at(w.home).answer("autonomy", KEY, "own-words", "Block them, but not the drill.", "op")
    page = asks.page_ask(w.card(w.home), KEY)
    assert page["state"] == "sent" and page["answer"]["text"] == "Block them, but not the drill."
    w.t += timedelta(minutes=30)                                                      # nothing syncs
    page = asks.page_ask(w.card(w.home), KEY)
    assert page["state"] == "undelivered" and "saved" in page["answer"]["work"]["note"] and w.heard == []
    w.settle()                                                                        # it comes back
    assert "Block them, but not the drill." in w.heard[0][1] and w.card(w.home)["answer"]["delivery"] == "delivered"
    assert w.one_writer_each()


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("told", [True, False])
def test_taken_back_and_answered_again_is_never_the_older_answer(monkeypatch, home, sjc, told):
    w = World(monkeypatch, home, sjc)

    def tell(out):
        if told and out.get("op"):
            w.at(w.sjc).apply("autonomy", KEY, out["op"])
        return out
    first = tell(w.at(w.home).answer("autonomy", KEY, "coord", "", "op"))
    if not told:
        w.sync()
        w.at(w.sjc).tick("autonomy")
    tell(w.at(w.home).revert("autonomy", KEY))
    assert w.card(w.home)["state"] == "shown"
    second = tell(w.at(w.home).answer("autonomy", KEY, "own-words", "Only the drill.", "op"))
    w.at(w.sjc).apply("autonomy", KEY, first["op"])                                   # the older word arrives late, again
    w.settle()
    for m in (w.home, w.sjc):
        a = w.card(m)["answer"]
        assert a["text"] == "Only the drill." and a["at"] == second["op"]["at"] > first["op"]["at"]
    said = [t.split(":")[0][:38] for _r, t in w.heard]
    assert said == ["Answer from the operator to your quest", "The operator took back their answer “B", "Answer from the operator to your quest"]
    assert w.one_writer_each()


def test_taken_back_before_the_session_ever_heard_says_nothing_to_it(monkeypatch):
    w = World(monkeypatch)
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    w.at(w.home).revert("autonomy", KEY)
    w.settle()
    assert w.heard == [] and w.card(w.sjc)["state"] == w.card(w.home)["state"] == "shown"


def test_put_away_is_the_operators_and_a_new_answer_brings_it_back(monkeypatch):
    w = World(monkeypatch)
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    w.at(w.home).dismiss("autonomy", KEY)
    w.settle()
    assert w.card(w.sjc)["dismissed"] and w.card(w.home)["answer"]["delivery"] == "delivered"
    w.at(w.home).revert("autonomy", KEY)
    w.at(w.home).answer("autonomy", KEY, "author", "", "op")
    w.settle()
    assert not w.card(w.home)["dismissed"] and w.card(w.sjc)["answer"]["option"] == "author"


def test_a_card_answered_before_this_keeps_working(monkeypatch):
    w = World(monkeypatch)
    row = w.sjc.asks.get("autonomy", KEY)
    old = {**answers.first_answer(row, {"option": "coord", "label": "Block them", "text": "Block them", "at": "2026-12-22T20:00:30Z",
                                        "by": "op"}), "delivery": "delivered", "delivered_at": "2026-12-22T20:00:31Z"}
    w.at(w.sjc)
    w.sjc.asks.write("autonomy", KEY, {**row, "state": "answered", "answer": old})
    w.sync()
    assert w.card(w.home)["answer"]["option"] == "coord"
    assert w.at(w.home).answer("autonomy", KEY, "author", "", "op")["status"] == "other"         # already answered, and it says so
    assert w.at(w.sjc).progress("autonomy", KEY, step=1, **WORDS)["status"] == "ok"
    w.at(w.home).dismiss("autonomy", KEY)
    w.settle()
    assert w.card(w.sjc)["dismissed"] and w.card(w.sjc)["state"] == "answered"
    w.at(w.home).revert("autonomy", KEY)
    w.settle()
    assert w.card(w.sjc)["state"] == "shown" and "took back" in w.heard[-1][1]


@pytest.mark.parametrize("home,sjc", SKEWS)
def test_a_message_and_its_reply_never_overwrite_each_other(monkeypatch, home, sjc):
    w = World(monkeypatch, home, sjc)
    w.at(w.home)
    r = w.home.mail.send("autonomy", to="s1@SJC", text="When?", place={"kind": "section", "ref": "a", "about": ""}, by="op",
                         machine_tag="home")
    w.at(w.sjc)
    early = w.sjc.mail.reply("autonomy", r["id"], "s1@SJC", "On Saturday.")
    assert early["status"] == "missing" and "try again in a minute" in early["error"]
    w.sync()
    assert w.sjc.mail.reply("autonomy", r["id"], "s1@SJC", "On Saturday.")["status"] == "ok"
    w.at(w.home)
    w.home.mail._try("autonomy", r["key"], w.home.msgs.get("autonomy", r["key"]))        # a write on the other side meanwhile
    w.settle()
    for m in (w.home, w.sjc):
        assert m.mail.for_page("autonomy", {}, lambda ref: "x")[0]["reply"]["text"] == "On Saturday."
    assert w.one_writer_each()


def took_it_back(w):
    return w.at(w.sjc).withdraw("autonomy", KEY)


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("told", [True, False])
@pytest.mark.parametrize("synced", [True, False])
def test_an_answer_to_a_question_just_taken_back_reaches_the_session_and_stays_on_the_page(monkeypatch, home, sjc, told, synced):
    """2026-12-23: replaced at 00:52:14, answered at 00:52:33. The words were
    stored, the card vanished, and the session was never told."""
    w = World(monkeypatch, home, sjc)
    assert took_it_back(w)["status"] == "withdrawn"
    if synced:                                                       # the withdrawal is on Home already; the open card hides it
        w.sync()
    out = w.at(w.home).answer("autonomy", KEY, "own-words", "Show me a sketch of it first.", "op")
    assert out["status"] == "answered"
    if told:
        w.at(w.sjc).apply("autonomy", KEY, out["op"])
    page = asks.page_ask(w.card(w.home), KEY)
    assert page["answer"]["text"] == "Show me a sketch of it first." and runtime.on_page(w.card(w.home), w.home.now().timestamp())
    w.settle()
    for m in (w.home, w.sjc):
        c = w.card(m)
        page = asks.page_ask(c, KEY)
        assert (page["state"], c["answer"]["late"], c["answer"]["delivery"]) == ("sent", "withdrawn", "delivered")
        assert page["answer"]["work"]["update"]["headline"] == answers.WITHDRAWN and page["answer"]["work"]["steps"] == []
        assert page["answer"]["work"]["title_ours"] is True          # nothing the session said, so no headline of its own
        assert runtime.on_page(c, m.now().timestamp())
    [(ref, text)] = w.heard
    assert "Show me a sketch of it first." in text and GOOD["ask"] in text and "after you took it back" in text
    assert w.at(w.sjc).progress("autonomy", KEY, step=1, title="Sketching it", steps=["a", "b"], **WORDS)["status"] == "ok"
    w.settle()
    work = asks.page_ask(w.card(w.home), KEY)["answer"]["work"]
    assert work["title"] == "Sketching it" and work["title_ours"] is False
    w.at(w.home).dismiss("autonomy", KEY)                            # like any receipt
    assert not runtime.on_page(w.card(w.home), w.home.now().timestamp()) and w.one_writer_each()


@pytest.mark.parametrize("home,sjc", SKEWS)
def test_an_answer_from_before_the_withdrawal_reached_the_other_side_counts_too(monkeypatch, home, sjc):
    w = World(monkeypatch, home, sjc)
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    assert took_it_back(w)["status"] == "withdrawn"                  # it had not heard of the answer
    w.settle()
    assert len(w.heard) == 1 and w.card(w.home)["answer"]["late"] == "withdrawn"
    assert took_it_back(w)["status"] == "answered"
    # The option promised steps; the session had left that plan, so none is promised now.
    assert w.card(w.home)["answer"]["work"]["title"] == "Passing on your answer" and w.one_writer_each()


def test_taking_back_a_late_answer_does_not_bring_the_question_back(monkeypatch):
    w = World(monkeypatch)
    took_it_back(w)
    w.sync()
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    w.settle()
    w.at(w.home).revert("autonomy", KEY)
    assert w.card(w.home)["state"] == "withdrawn"
    w.settle()
    assert w.card(w.home)["state"] == w.card(w.sjc)["state"] == "withdrawn" and "stays withdrawn" in w.heard[-1][1]


NEW = {**GOOD, "ask": "Should overdue tools stop every checkout?", "options": [
    {"id": "all", "label": "Stop them all", "then": {"title": "Stopping all"}}, {"id": "none", "label": "Stop none", "then": {"title": "Going on"}}],
    "default": "all"}


@pytest.mark.parametrize("stage", ["review", "returned", "withdrawn", "shown"])
@pytest.mark.parametrize("synced", [True, False])
def test_an_answer_belongs_to_the_question_as_they_saw_it(monkeypatch, stage, synced):
    w = World(monkeypatch)
    new = {**NEW, "why": ""} if stage == "returned" else NEW
    assert w.at(w.sjc).submit("autonomy", "s1", "s1@SJC", "B", new, subject="s1@sjc")["status"] in ("review", "returned")
    if stage == "shown":
        w.at(w.sjc).tick("autonomy")
    if stage == "withdrawn":
        took_it_back(w)
    assert w.sjc.asks.get("autonomy", KEY)["state"] == stage
    if synced:
        w.sync()
    out = w.at(w.home).answer("autonomy", KEY, "coord", "Block them", "op", asked=GOOD["ask"])
    assert (out["op"]["asked"], out["op"]["label"]) == (GOOD["ask"], "Block them")
    w.settle()
    for m in (w.home, w.sjc):
        c = w.card(m)
        assert (c["state"], c["ask"], c["answer"]["label"]) == ("answered", GOOD["ask"], "Block them"), m.name
        assert c["answer"]["late"] == ("withdrawn" if stage == "withdrawn" else "reworded")
    [(_ref, text)] = w.heard
    assert GOOD["ask"] in text and NEW["ask"] not in text
    assert w.one_writer_each()


def test_an_answer_that_arrives_days_late_says_so_and_does_not_look_new(monkeypatch):
    """Those stored before 2026-12-23 and never heard of."""
    w = World(monkeypatch)
    took_it_back(w)
    w.sync()
    at = w.at(w.home).answer("autonomy", KEY, "coord", "", "op")["op"]["at"]
    w.t += timedelta(days=3)
    w.settle()
    [(_ref, text)] = w.heard
    assert "THIS REACHES YOU LATE" in text and at[:16].replace("T", " ") in text and "3 days ago" in text and "still applies" in text
    assert "A fault on the way" in text
    w.at(w.sjc).progress("autonomy", KEY, done=True, title="It no longer applied", **updates.EXAMPLE["done"])
    w.settle()
    monkeypatch.setattr(runtime, "_ASKS", w.home.svc)
    monkeypatch.setattr(runtime, "MOCK", True)
    runtime._SEEN = None
    monkeypatch.setattr(runtime, "on_page", lambda row, now: True)
    [card] = [a for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"]]
    assert card["state"] == "done" and card["seen_at"] == card["updated_at"]


def test_an_answer_that_waited_for_its_session_says_that(monkeypatch):
    w = World(monkeypatch)
    w.session_runs = False
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    w.settle()
    w.session_runs = True
    w.t += timedelta(hours=3)
    w.settle()
    assert "could not be reached" in w.heard[0][1] and "A fault" not in w.heard[0][1]
    assert not w.card(w.home)["answer"].get("old")                   # it stood on their page all the while: its news is news


def test_an_answer_that_arrives_at_once_says_nothing_of_the_kind(monkeypatch):
    w = World(monkeypatch)
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    w.settle()
    assert "LATE" not in w.heard[0][1]


def test_the_new_wording_is_answered_as_the_new_wording(monkeypatch):
    w = World(monkeypatch)
    w.at(w.sjc).submit("autonomy", "s1", "s1@SJC", "B", NEW, subject="s1@sjc")
    w.at(w.sjc).tick("autonomy")
    w.sync()
    w.at(w.home).answer("autonomy", KEY, "all", "", "op", asked=NEW["ask"])
    w.settle()
    c = w.card(w.sjc)
    assert (c["ask"], c["answer"]["label"], c["answer"].get("late")) == (NEW["ask"], "Stop them all", None)
    assert c["answer"]["work"]["title"] == "Stopping all"


def test_twenty_thousand_random_orders(monkeypatch):
    """Anything either side can do, in any order, syncing whenever: what the
    operator last did is what both machines end with."""
    rnd = random.Random(20261222)
    for _round in range(200):
        w = World(monkeypatch, rnd.choice([-60, 0, 60]), rnd.choice([-60, 0, 60]))
        want, put_away = None, False
        for n in range(100):
            what = rnd.choice(["answer", "back", "resend", "report", "news", "tick", "sync", "sync", "away", "undo", "late"])
            if what == "answer":
                opt, text = rnd.choice([("coord", ""), ("author", ""), ("own-words", f"Say {rnd.random()}")])
                if w.card(w.home)["state"] == "shown":
                    out = w.at(w.home).answer("autonomy", KEY, opt, text, "op")
                    want = out["op"]
                    if rnd.random() < .5:
                        w.at(w.sjc).apply("autonomy", KEY, out["op"])
            elif what == "back" and w.card(w.home)["state"] == "answered":
                want = w.at(w.home).revert("autonomy", KEY)["op"]
            elif what == "resend":
                w.at(w.sjc).submit("autonomy", "s1", "s1@SJC", "B", {**GOOD, "why": f"Reworded {rnd.randrange(999)} times."}, subject="s1@sjc")
            elif what == "report":
                w.at(w.sjc).progress("autonomy", KEY, step=1)
            elif what == "news":                    # something for them: it may end one dismissal, and never a second
                w.at(w.sjc).progress("autonomy", KEY, **rnd.choice([{"yours": True}, {"failed": "It broke."}, {**WORDS, **link(n)}]))
            elif what == "tick":
                w.at(w.sjc).tick("autonomy")
            elif what == "sync":
                w.sync()
            elif what == "away":                    # an open question dismissed is their last word on it; an answered one is only put away
                out = w.at(w.home).dismiss("autonomy", KEY)
                want, put_away = out.get("op", want), True
            elif what == "undo" and w.at(w.home).put_back("autonomy", KEY)["status"] == "put_back":
                put_away = False
            elif what == "late" and want:
                w.at(w.sjc).apply("autonomy", KEY, want)
        w.settle()
        for m in (w.home, w.sjc):
            c = w.card(m)
            if want is None or not answers.stands(want):
                assert c["state"] == "shown", (_round, m.name)
            else:
                assert (c["state"], c["answer"]["at"], c["answer"]["text"], c["answer"]["delivery"]) == (
                    "answered", want["at"], want["text"], "delivered"), (_round, m.name)
                assert bool(c["answer"].get("dismissal")) == bool(want.get("dismissal")), (_round, m.name)
                op, back = m.ops.get("autonomy", KEY), c["answer"].get("back") or {}
                away = (op.get("dismissed_at") or "") > op["at"]
                assert bool(c.get("dismissed")) == (away and op["dismissed_at"] != back.get("of")), (_round, m.name)
                assert not (back and want.get("dismissal")), (_round, m.name)
                assert put_away or not c.get("dismissed"), (_round, m.name)          # what they undid stays undone
        assert w.one_writer_each()


# ---- an answered card, dismissed: back once, and only with something for them (auto-43htf)

def link(n):
    return {"link": {"label": "Read the rule", "href": f"/graph/rule-{n}"}}


def said(n):
    """Words the card doesn't have yet: the same ones twice go back to the session."""
    return {**WORDS, "headline": f"Loan {n} is overdue, and its tool is with a neighbour."}


def here(w, m=None):
    m = m or w.home
    return runtime.on_page(w.card(m), m.now().timestamp())


def put_away(monkeypatch, home=0, sjc=0, **report):
    w = World(monkeypatch, home, sjc)
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    w.settle()
    w.at(w.sjc).progress("autonomy", KEY, step=1, **WORDS, **link(0), **report)
    w.settle()
    w.at(w.home).dismiss("autonomy", KEY)
    w.settle()
    assert not here(w) and not here(w, w.sjc)
    return w


FOR_THEM = {"failed": {"failed": "The scanner is broken."}, "yours": {"step": 1, "yours": True}, "open": {"step": 1, **said(1), **link(1)}}


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("why", FOR_THEM)
def test_it_comes_back_with_something_for_them_each_time(monkeypatch, home, sjc, why):
    w = put_away(monkeypatch, home, sjc)
    out = w.at(w.sjc).progress("autonomy", KEY, **FOR_THEM[why])
    assert ("comes back as soon as" if why == "open" else "on their page again") in out["note"]
    w.settle()
    assert here(w) and here(w, w.sjc) and w.card(w.home)["answer"]["back"]["why"] == why
    ans = w.card(w.home)["answer"]              # what the page sends as seen: never older than the return, or it stays on top
    assert ans["work"]["at"] >= ans["back"]["at"]
    w.at(w.sjc).progress("autonomy", KEY, step=1)                    # it stays, whatever comes next
    w.settle()
    assert here(w)
    for n in range(2):
        w.at(w.home).dismiss("autonomy", KEY)
        w.settle()
        w.at(w.sjc).progress("autonomy", KEY, step=1, **said(n + 5), **link(0))          # nothing for them in it
        w.settle()
        assert not here(w) and not here(w, w.sjc)
        w.at(w.sjc).progress("autonomy", KEY, step=1, **said(n + 7), **link(n + 7))
        w.settle()
        assert here(w) and here(w, w.sjc) and w.card(w.home)["answer"]["back"]["why"] == "open"
    assert w.one_writer_each()


@pytest.mark.parametrize("report", [{"step": 2}, {"steps": ["One", "Two"]}, link(0), {"done": True, "result": "The rule is on"},
                                    {"done": True, "result": "The rule is on", **link(0)}], ids=str)
def test_a_step_a_known_link_or_being_finished_never_brings_it_back(monkeypatch, report):
    w = put_away(monkeypatch)
    for n in (1, 2):
        out = w.at(w.sjc).progress("autonomy", KEY, **said(n), **report)
        assert "nobody sees these words" in out["note"] and out["words"]["status"] == "review"
        w.settle()
        assert w.card(w.home)["answer"]["work"]["update"]["headline"] == said(n)["headline"]        # they are on it, and it stays away
        assert not here(w) and not here(w, w.sjc)


def test_words_that_were_sent_back_bring_it_back_when_they_are_shown(monkeypatch):
    for resend in (True, False):
        w = put_away(monkeypatch)
        out = w.at(w.sjc).progress("autonomy", KEY, step=1, **WORDS, **link(1))         # the last update's words again
        assert out["words"]["status"] == "returned" and "comes back as soon as" in out["note"] and not here(w, w.sjc)
        if resend:
            assert "on their page again" in w.at(w.sjc).progress("autonomy", KEY, **said(1), **link(1))["note"]
        else:
            pass_time(w, updates.RETURN_GRACE_S)
        w.settle()
        assert here(w) and here(w, w.sjc)


def test_what_they_had_seen_when_they_dismissed_it_is_nothing_new(monkeypatch):
    w = put_away(monkeypatch, yours=True)
    w.at(w.sjc).progress("autonomy", KEY, step=1, yours=True)
    w.settle()
    assert not here(w)
    w = put_away(monkeypatch)
    w.at(w.sjc).progress("autonomy", KEY, failed="The scanner is broken.")
    w.settle()
    w.at(w.home).dismiss("autonomy", KEY)
    w.at(w.home).revert("autonomy", KEY)                             # taken back and answered anew: a new round
    w.at(w.home).answer("autonomy", KEY, "author", "", "op")
    w.at(w.home).dismiss("autonomy", KEY)
    w.settle()
    assert not here(w)
    w.at(w.sjc).progress("autonomy", KEY, failed="Again.")
    w.settle()
    assert here(w)


def test_dismissed_before_the_news_had_reached_their_machine(monkeypatch):
    for more, comes in ((None, True), ({"step": 2}, False)):         # what no longer waits on them is no reason
        w = put_away(monkeypatch)
        w.at(w.home).revert("autonomy", KEY)
        w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
        w.settle()
        w.at(w.home).dismiss("autonomy", KEY)
        w.at(w.sjc).progress("autonomy", KEY, step=1, yours=True)    # neither knows of the other
        if more:
            w.at(w.sjc).progress("autonomy", KEY, **more)
        assert here(w, w.sjc) and not here(w)
        w.settle()
        assert (here(w), here(w, w.sjc)) == (comes, comes)


def test_a_link_to_a_design_the_card_shows_is_nothing_new():
    d = "0b9d7c52-1111-4222-8333-123456789abc"
    link_ = {"label": "Open it", "href": f"/design/{d}"}
    assert asks.new_to_open({"answer": {}}, {**WORDS, "link": link_, "preview": {"id": d}}) == [d]
    for row in ({"preview": {"id": d}}, {"link": link_}, {"answer": {"opens": [d]}}, {"answer": {"work": {"updates": [{"link": link_}]}}}):
        assert asks.new_to_open(row, {**WORDS, "link": link_, "preview": {"id": d}}) == []
    assert asks.new_to_open({}, {**WORDS, "link": {"label": "x", "href": "javascript:alert(1)"}}) == []


def test_a_dismissed_open_question_never_comes_back(monkeypatch):
    w = World(monkeypatch)
    w.at(w.sjc).dismiss("autonomy", KEY, GOOD["ask"], "op")
    assert "dismissed this question" in w.at(w.sjc).progress("autonomy", KEY, **FOR_THEM["yours"])["error"]
    w.settle()
    for n, more in enumerate(FOR_THEM.values()):
        assert "dismissed this question" in w.at(w.sjc).progress("autonomy", KEY, **{**more, **link(n)})["note"]
        w.settle()
        assert not here(w) and not here(w, w.sjc)


def test_a_card_older_than_a_week_is_said_to_be_gone(monkeypatch):
    w = World(monkeypatch)
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    w.settle()
    assert "note" not in w.at(w.sjc).progress("autonomy", KEY, step=1, **WORDS)
    pass_time(w, 8 * 86400)
    assert "no longer on their page" in w.at(w.sjc).progress("autonomy", KEY, step=1)["note"] and not here(w, w.sjc)


def test_an_open_question_too(monkeypatch):
    w = World(monkeypatch)
    w.at(w.sjc).submit("autonomy", "s1", "s1@SJC", "B", OPEN, subject="s1@sjc")
    w.at(w.sjc).tick("autonomy")
    w.sync()
    w.at(w.home).answer("autonomy", "s1@sjc:feel", "own-words", "Too many taps.", "op")
    w.settle()
    assert "Too many taps." in w.heard[-1][1] and "your question \u201cHow does the new checkout" in w.heard[-1][1]


# ---- an open question, dismissed (auto-slkwy, part 2)

def told(w):
    return [t for _r, t in w.heard]


def pass_time(w, seconds):
    w.t += timedelta(seconds=seconds)


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("tell", [True, False])
def test_a_dismissed_question_is_gone_at_once_and_told_once_after_the_time_to_undo(monkeypatch, home, sjc, tell):
    w = World(monkeypatch, home, sjc)
    out = w.at(w.home).dismiss("autonomy", KEY, GOOD["ask"], "op")
    assert (out["status"], out["undo_s"]) == ("dismissed", asks.UNDO_S)
    assert not runtime.on_page(w.card(w.home), w.home.now().timestamp())
    if tell:
        w.at(w.sjc).apply("autonomy", KEY, out["op"])
    else:
        w.sync()
    w.at(w.sjc).tick("autonomy")
    pass_time(w, asks.UNDO_S - 3)
    w.at(w.sjc).tick("autonomy")
    assert told(w) == []                                             # it can still be undone, whatever the clocks say
    w.settle()
    [text] = told(w)
    assert GOOD["ask"] in text and "no answer will come" in text and "do NOT go on with your default" in text and "Don't ask it again" in text
    assert "graph ask progress" not in text                          # no card is left to report on
    for m in (w.home, w.sjc):
        assert not runtime.on_page(w.card(m), m.now().timestamp()) and w.card(m)["answer"]["option"] == answers.DISMISSED
    w.settle()
    assert len(told(w)) == 1 and w.one_writer_each()


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("tell", [True, False])
def test_undone_in_time_nobody_ever_hears_of_it(monkeypatch, home, sjc, tell):
    w = World(monkeypatch, home, sjc)
    first = w.at(w.home).dismiss("autonomy", KEY, GOOD["ask"], "op")
    if tell:
        w.at(w.sjc).apply("autonomy", KEY, first["op"])
    back = w.at(w.home).revert("autonomy", KEY)
    assert back["status"] == "reverted" and w.card(w.home)["state"] == "shown" and runtime.on_page(w.card(w.home), w.home.now().timestamp())
    if tell:
        w.at(w.sjc).apply("autonomy", KEY, back["op"])
    w.settle()
    assert told(w) == [] and w.card(w.sjc)["state"] == "shown"
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")           # and it can still be answered
    w.settle()
    assert len(told(w)) == 1 and "Block them" in told(w)[0]


def test_brought_back_later_the_session_is_told_so(monkeypatch):
    w = World(monkeypatch)
    w.at(w.sjc).dismiss("autonomy", KEY, GOOD["ask"], "op")
    w.settle()
    w.at(w.sjc).revert("autonomy", KEY)
    assert len(told(w)) == 2 and "brought back" in told(w)[1] and "open on their page again" in told(w)[1]
    assert w.card(w.sjc)["state"] == "shown" and runtime.on_page(w.card(w.sjc), w.sjc.now().timestamp())


def test_a_dismissed_question_cannot_be_asked_again_under_any_id(monkeypatch):
    w = World(monkeypatch)
    w.at(w.sjc).dismiss("autonomy", KEY, GOOD["ask"], "op")
    again = lambda ref="s1@SJC", **kw: w.at(w.sjc).submit("autonomy", ref.partition("@")[0], ref, "B", {**GOOD, **kw}, subject=ref.lower())  # noqa: E731
    for when in ("in the time to undo", "after it"):
        for kw in ({}, {"id": "other"}, {"id": "third", "ask": GOOD["ask"].upper().replace("?", " ?")}):
            assert "dismissed this question" in again(**kw)["error"], (when, kw)
        w.settle()
    assert again(id="new", ask="Should the desk open at nine?")["status"] == "review"
    assert again(ref="s2@SJC", id="theirs")["status"] == "review"    # another session's question is its own


@pytest.mark.parametrize("stage", ["withdrawn", "review"])
def test_dismissing_what_the_session_was_just_changing(monkeypatch, stage):
    w = World(monkeypatch)
    if stage == "withdrawn":
        took_it_back(w)
    else:
        w.at(w.sjc).submit("autonomy", "s1", "s1@SJC", "B", NEW, subject="s1@sjc")
    out = w.at(w.home).dismiss("autonomy", KEY, GOOD["ask"], "op")
    assert out["status"] == "dismissed"
    w.settle()
    assert len(told(w)) == (0 if stage == "withdrawn" else 1)        # it had taken it back itself: nothing to tell
    assert not runtime.on_page(w.card(w.home), w.home.now().timestamp())
    if stage == "review":
        assert GOOD["ask"] in told(w)[0]


def test_a_session_that_does_not_run_hears_of_it_later(monkeypatch):
    w = World(monkeypatch)
    w.session_runs = False
    w.at(w.sjc).dismiss("autonomy", KEY, GOOD["ask"], "op")
    w.settle()
    assert told(w) == [] and w.card(w.sjc)["answer"]["delivery"] == "waiting"
    w.session_runs = True
    w.settle()
    assert len(told(w)) == 1 and "dismissed your question" in told(w)[0]


def test_an_answered_card_is_only_put_away(monkeypatch):
    w = World(monkeypatch)
    w.at(w.sjc).answer("autonomy", KEY, "coord", "", "op")
    n = len(told(w))
    assert w.at(w.sjc).dismiss("autonomy", KEY, "", "op") == {"status": "dismissed", "undo_s": asks.UNDO_S}
    w.settle()
    assert len(told(w)) == n and w.card(w.sjc)["answer"]["option"] == "coord"


@pytest.mark.parametrize("synced", [False, True])
def test_undone_on_the_other_machine_it_is_back_on_both(monkeypatch, synced):
    w = World(monkeypatch)
    w.at(w.sjc).answer("autonomy", KEY, "coord", "", "op")
    w.settle()
    n = len(told(w))
    for _ in range(2):                          # and again, after the first Undo
        w.at(w.home).dismiss("autonomy", KEY)
        if synced:
            w.settle()
            assert w.card(w.sjc)["dismissed"] is True
        assert w.at(w.sjc if synced else w.home).put_back("autonomy", KEY)["status"] == "put_back"
        w.settle()
        assert [w.card(m).get("dismissed") for m in (w.home, w.sjc)] == [False, False] and w.card(w.home)["answer"]["option"] == "coord"
    assert len(told(w)) == n
