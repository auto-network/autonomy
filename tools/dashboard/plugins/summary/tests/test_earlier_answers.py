"""What they answered stays in the card's conversation: words of theirs that were taken back become a message, and every tapped answer a line."""
import pytest

from tools.dashboard.plugins.summary import answers, asks, librarian, runtime
from tools.dashboard.plugins.summary.tests.test_edit_answer import n
from tools.dashboard.plugins.summary.tests.test_two_machines import KEY, SKEWS, WORDS, World

A, OWN = "autonomy", "own-words"
PHOTO = [{"name": "shed.png", "path": "/x/shed.png", "rel_path": "uploads/shed.png", "mime": "image/png", "session": "s1@SJC"}]


def wired(monkeypatch, *skew):
    w = World(monkeypatch, *skew)
    monkeypatch.setattr(runtime, "message_service", lambda: w.on.mail)
    monkeypatch.setattr(librarian, "machine_tag", lambda: w.on.name)
    for m in (w.home, w.sjc):
        m.svc.remark = runtime._remark
    return w


@pytest.fixture
def w(monkeypatch):
    return wired(monkeypatch)


def answer(w, m, option, text="", i=0, **kw):
    return w.at(m).answer(A, KEY, option, text, "op", n=n(i) if i else "", **kw)


def told(w, what="took back"):
    return [t for _r, t in w.heard if what in t]


def shown(w, m):
    return [(x["how"], x["text"]) for x in asks.page_ask(w.card(m), KEY).get("earlier", [])]


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("where", ["home", "sjc"])
def test_words_taken_back_stay_as_one_message_and_the_question_is_open(monkeypatch, home, sjc, where):
    w = wired(monkeypatch, home, sjc)
    m = getattr(w, where)
    first = answer(w, m, OWN, "First of all, the picture is cut off.", i=1)
    w.settle()
    for _ in range(2):                                                          # and sent again
        assert w.at(m).revert(A, KEY, n=n(2), at=first["at"])["status"] == "reverted"
    w.settle()
    w.settle()
    [said] = told(w)
    assert "question is open again" in said and "First of all, the picture is cut off." in said and "graph ask reply" in said and "what state it is in" in said and "Stop, and undo" not in said
    for x in (w.home, w.sjc):
        [(key, r)] = x.mail.view(A)
        assert w.card(x)["state"] == "shown" and r["text"] == "First of all, the picture is cut off." and r["place"]["taken_back"] == first["at"] and r["place"]["ref"] == KEY
        assert shown(w, x) == [] and runtime._said(key, r)[0]["back"] is True   # it stands there once
    mid = said.partition("graph ask reply ")[2].split()[0]
    w.at(w.sjc)
    assert w.sjc.mail.reply(A, mid, "s1@SJC", "That is a fault, and it is being repaired.")["status"] == "ok"
    w.settle()
    assert [x["text"] for x in w.home.mail.view(A)[0][1]["replies"]] == ["That is a fault, and it is being repaired."] and w.one_writer_each()


def test_a_photo_stays_too_also_without_words(w):
    first = answer(w, w.home, OWN, "", i=1, files=PHOTO)
    w.settle()
    w.at(w.home).revert(A, KEY, at=first["at"])
    w.settle()
    [(_k, r)] = w.home.mail.view(A)
    assert (r["text"], r["files"]) == ("", PHOTO) and "/x/shed.png" in told(w)[0]


def test_the_session_hears_it_once_also_when_they_answer_again_at_once(w):
    first = answer(w, w.home, OWN, "It depends.", i=1)
    w.settle()
    w.at(w.home).revert(A, KEY, n=n(2), at=first["at"])
    answer(w, w.home, "author", i=3)
    w.settle()
    w.settle()
    assert len(told(w)) == 1 and "remark" in told(w)[0] and len(told(w, "Answer from the operator")) == 2 and w.card(w.sjc)["answer"]["option"] == "author"


def test_when_the_page_heard_nothing_the_second_try_brings_the_message(w):
    first = answer(w, w.home, OWN, "It depends.", i=1)
    keep, w.home.svc.remark = w.home.svc.remark, lambda *a: 1 / 0
    with pytest.raises(ZeroDivisionError):
        w.at(w.home).revert(A, KEY, n=n(2), at=first["at"])
    assert w.home.mail.view(A) == []
    w.home.svc.remark = keep
    assert w.at(w.home).revert(A, KEY, n=n(2), at=first["at"])["status"] == "reverted" and len(w.home.mail.view(A)) == 1


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("where", ["home", "sjc"])
def test_a_dashboard_that_ended_in_between_writes_the_message_on_its_next_look(monkeypatch, home, sjc, where):
    w = wired(monkeypatch, home, sjc)
    m, other = (w.home, w.sjc) if where == "home" else (w.sjc, w.home)
    first = answer(w, m, OWN, "It depends.", i=1)
    w.settle()
    keep, m.svc.remark = m.svc.remark, lambda *a: 1 / 0
    with pytest.raises(ZeroDivisionError):
        w.at(m).revert(A, KEY, n=n(2), at=first["at"])
    w.settle()                                                                  # it is tried and fails; the other one leaves it alone
    assert w.card(other)["state"] == "shown" and other.mail.view(A) == [] and told(w) == []
    m.svc.remark = keep
    w.settle()
    w.settle()
    assert len(told(w)) == len(m.mail.view(A)) == len(other.mail.view(A)) == 1 and w.one_writer_each()
    m.svc._kept.clear()                                                         # started again
    w.settle()
    assert len(told(w)) == len(m.mail.view(A)) == 1


def test_an_answer_given_before_that_look_leaves_the_words_there(w):
    first = answer(w, w.home, OWN, "It depends.", i=1)
    w.settle()
    keep, w.home.svc.remark = w.home.svc.remark, lambda *a: 1 / 0
    with pytest.raises(ZeroDivisionError):
        w.at(w.home).revert(A, KEY, n=n(2), at=first["at"])
    w.home.svc.remark = keep
    answer(w, w.home, "author", i=3)
    w.settle()
    assert [r["text"] for _k, r in w.home.mail.view(A)] == ["It depends."] and len(told(w)) == 1 and w.card(w.sjc)["answer"]["option"] == "author"


def test_words_that_never_reached_the_session_reach_it_as_a_remark(w):
    w.session_runs = False
    first = answer(w, w.home, OWN, "It depends.", i=1)
    w.at(w.home).revert(A, KEY, at=first["at"])
    w.session_runs = True
    w.settle()
    w.settle()
    assert len(w.heard) == 1 and "remark" in w.heard[0][1]


@pytest.mark.parametrize("home,sjc", SKEWS)
def test_a_tapped_answer_is_a_line_and_nothing_more(monkeypatch, home, sjc):
    w = wired(monkeypatch, home, sjc)
    first = answer(w, w.home, "coord", i=1)
    w.settle()
    assert shown(w, w.home) == [] and w.home.mail.view(A) == []                 # the one that stands is the card's own answer
    w.at(w.home).revert(A, KEY, at=first["at"])
    w.settle()
    assert len(told(w)) == 1 and "Stop, and undo" in told(w)[0]                 # as before
    second = answer(w, w.home, "author", i=2)
    w.settle()
    answer(w, w.home, "coord", i=3, instead={"at": second["at"]})
    w.settle()
    for m in (w.home, w.sjc):
        assert shown(w, m) == [("back", "Block them"), ("changed", "Allow them")] and w.card(m)["answer"]["label"] == "Block them"
    assert w.home.mail.view(A) == [] and w.one_writer_each()


def test_the_exact_words_of_the_button_stay_when_the_choices_change(w):
    first = answer(w, w.home, "coord", i=1)
    w.settle()
    w.at(w.home).revert(A, KEY, at=first["at"])
    w.settle()
    from tools.dashboard.plugins.summary.tests.test_asks import GOOD
    w.at(w.sjc).submit(A, "s1", "s1@SJC", "B", {**GOOD, "options": [{**o, "label": x} for o, x in zip(GOOD["options"], ("After three days", "After a fortnight"))]}, subject="s1@sjc")
    w.at(w.sjc).tick(A)
    w.settle()
    assert w.card(w.home)["options"][0]["label"] == "After three days" and shown(w, w.home) == [("back", "Block them")]


def test_their_own_words_stay_when_they_change_them_and_are_no_message(w):
    first = answer(w, w.home, OWN, "Only the drill.", i=1)
    w.settle()
    answer(w, w.home, OWN, "The drill and the saw.", i=2, instead={"at": first["at"]})
    w.settle()
    assert shown(w, w.home) == [("changed", "Only the drill.")] and w.home.mail.view(A) == [] and told(w) == []


def test_a_dismissal_is_no_answer_that_stays(w):
    out = w.at(w.home).dismiss(A, KEY, n=n(1))
    w.settle()
    w.at(w.home).revert(A, KEY, at=out["at"])
    answer(w, w.home, "coord", i=2)
    w.settle()
    assert shown(w, w.home) == [] and w.home.mail.view(A) == []


def test_a_question_withdrawn_meanwhile_says_so(w):
    first = answer(w, w.home, OWN, "It depends.", i=1)
    w.at(w.sjc).withdraw(A, KEY)
    w.settle()
    w.at(w.home).revert(A, KEY, at=first["at"])
    w.settle()
    assert "stays withdrawn" in told(w)[-1]


def test_only_the_last_dozen_stays():
    op = {}
    for i in range(20):
        op = {"option": "y", "label": str(i), "at": f"2026-01-01T00:00:{i:02d}Z", **answers.past(op, True)}
    assert [x["label"] for x in op["past"]] == [str(i) for i in range(7, 19)] and WORDS
