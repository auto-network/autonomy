"""They edit an answer they have given (OD-163). In one step the new one stands
for the old: what they sent holds until then, the session never hears "stop"
in between, and once it is at work, what they write is a message."""
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard.plugins.summary import answers, asks, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_two_machines import KEY, SKEWS, WORDS, World, pass_time, told


def n(i):
    return f"1766500000000.{i}.a7c3e1"


@pytest.fixture
def w(monkeypatch):
    return World(monkeypatch)


def answer(w, m, option, text="", i=0, **kw):
    return w.at(m).answer("autonomy", KEY, option, text, "op", n=n(i) if i else "", **kw)


def begins(w):
    return w.at(w.sjc).progress("autonomy", KEY, step=1, **WORDS)


@pytest.mark.parametrize("where", ["home", "sjc"])
def test_before_it_arrived_the_session_hears_only_the_new_one(w, where):
    m, w.session_runs = getattr(w, where), False
    first = answer(w, m, "coord", i=1)
    w.settle()
    out = answer(w, m, "author", i=2, instead={"at": first["at"]})
    assert out["status"] == "answered" and w.card(m)["answer"]["option"] == "author"
    w.session_runs = True
    w.settle()
    w.settle()
    assert len(told(w)) == 1 and "Allow them" in told(w)[0] and "CHANGED" not in told(w)[0] and "Block them" not in told(w)[0].partition("(ask ")[0]
    assert w.one_writer_each() and w.card(w.sjc)["answer"]["option"] == w.card(w.home)["answer"]["option"] == "author"


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("where", ["home", "sjc"])
def test_once_it_arrived_one_message_says_that_it_changed(monkeypatch, home, sjc, where):
    w = World(monkeypatch, home, sjc)
    m = getattr(w, where)
    answer(w, m, "coord", i=1)
    w.settle()
    assert len(told(w)) == 1
    answer(w, m, "author", i=2, instead={"only": n(1)})
    w.settle()
    w.settle()
    assert len(told(w)) == 2, told(w)
    assert "CHANGED their answer" in told(w)[1] and "from \u201cBlock them\u201d to \u201cAllow them\u201d" in told(w)[1] and "took back" not in told(w)[1]
    assert w.card(w.sjc)["answer"]["option"] == w.card(w.home)["answer"]["option"] == "author" and w.card(w.sjc)["answer"]["delivery"] == "delivered"
    assert w.one_writer_each()


def test_in_their_own_words_it_gets_all_of_the_new_ones(w):
    answer(w, w.sjc, answers.OWN_WORDS, "Only the tools with a drill.", i=1)
    new = "Only the tools with a drill, and from January on. " + "Tell the volunteers first. " * 20
    answer(w, w.sjc, answers.OWN_WORDS, new, i=2, instead={"only": n(1)})
    assert new.strip() in told(w)[-1] and "instead of the earlier one" in told(w)[-1] and " from \u201c" not in told(w)[-1]


def test_a_session_at_work_keeps_its_answer(w):
    answer(w, w.sjc, "coord", i=1)
    begins(w)
    before = w.sjc.ops.get("autonomy", KEY)
    out = answer(w, w.sjc, "author", i=2, instead={"only": n(1)})
    assert out["status"] == "working" and out["to"] == "s1@SJC" and out["answer"]["option"] == "coord" and "op" not in out
    assert w.sjc.ops.get("autonomy", KEY) == before and w.card(w.sjc)["answer"]["option"] == "coord" and len(told(w)) == 1


def test_its_first_report_and_the_edit_cross_between_two_machines(w):
    """Home hasn't heard yet that the session began: what it did isn't lost, and
    it hears once what is new."""
    answer(w, w.home, "coord", i=1)
    w.settle()
    begins(w)
    out = answer(w, w.home, "author", i=2, instead={"only": n(1)})
    assert out["status"] == "answered"
    w.settle()
    w.settle()
    assert len(told(w)) == 2 and "already begun" in told(w)[1]
    for m in (w.home, w.sjc):
        a = w.card(m)["answer"]
        assert a["option"] == "author" and a["work"]["state"] == "working"
    assert w.one_writer_each()


def test_the_other_device_was_quicker(w):
    first = answer(w, w.sjc, "coord", i=1)
    answer(w, w.sjc, "author", i=2, instead={"only": n(1)})
    for name in ({"only": n(1)}, {"at": first["at"]}):
        out = answer(w, w.sjc, answers.OWN_WORDS, "Neither.", i=3, instead=name)
        assert out["status"] == "other" and out["answer"]["option"] == "author"
    assert w.card(w.sjc)["answer"]["option"] == "author" and len(told(w)) == 2


def test_sent_again_it_is_one_edit(w):
    answer(w, w.sjc, "coord", i=1)
    a, b = (answer(w, w.sjc, "author", i=2, instead={"only": n(1)}) for _ in range(2))
    assert a["at"] == b["at"] and b["repeat"] is True and len(told(w)) == 2


def test_edited_twice_it_names_what_the_session_really_had(w):
    answer(w, w.sjc, "coord", i=1)
    w.session_runs = False
    answer(w, w.sjc, answers.OWN_WORDS, "Neither.", i=2, instead={"only": n(1)})
    answer(w, w.sjc, "author", i=3, instead={"only": n(2)})
    w.session_runs = True
    w.settle()
    assert len(told(w)) == 2 and "from \u201cBlock them\u201d to \u201cAllow them\u201d" in told(w)[1] and "Neither" not in told(w)[1]


def test_an_edited_answer_can_still_be_taken_back(w):
    answer(w, w.sjc, "coord", i=1)
    answer(w, w.sjc, "author", i=2, instead={"only": n(1)})
    assert w.at(w.sjc).revert("autonomy", KEY, n=n(3), only=n(2))["status"] == "reverted" and w.card(w.sjc)["state"] == "shown"
    pass_time(w, 5)
    answer(w, w.sjc, "coord", i=4)
    w.settle()
    assert "CHANGED" not in told(w)[-1] and w.card(w.sjc)["answer"]["option"] == "coord"


def test_one_that_can_t_be_undone_is_edited_only_before_it_arrived(w, monkeypatch):
    monkeypatch.setattr(asks, "high_stakes", lambda row: True)
    w.session_runs = False
    answer(w, w.sjc, "coord", i=1)
    assert answer(w, w.sjc, "author", i=2, instead={"only": n(1)})["status"] == "answered"
    w.session_runs = True
    w.settle()
    assert answer(w, w.sjc, "coord", i=3, instead={"only": n(2)})["status"] == "working" and w.card(w.sjc)["answer"]["option"] == "author"


@pytest.mark.parametrize("grave", [True, False])
def test_the_page_is_told_when_another_answer_would_not_count(w, monkeypatch, grave):
    """What it says is exactly what _answer does with an edit."""
    monkeypatch.setattr(asks, "high_stakes", lambda row: grave)
    stays = lambda: asks.page_ask(w.card(w.sjc), KEY)["answer"].get("stays", False)  # noqa: E731
    w.session_runs = False
    answer(w, w.sjc, "coord", i=1)
    assert stays() is False
    w.session_runs = True
    w.settle()
    assert stays() is grave
    assert (answer(w, w.sjc, "author", i=2, instead={"only": n(1)})["status"] == "working") is grave


def test_an_edit_that_waited_for_the_connection_counts_as_ever(w):
    answer(w, w.sjc, "coord", i=1)
    assert answer(w, w.sjc, "author", i=2, instead={"only": n(1)}, waited=True, asked=w.card(w.sjc)["ask"])["status"] in ("answered", "ask")
    w.at(w.sjc).revert("autonomy", KEY)
    out = answer(w, w.sjc, "author", i=3, instead={"only": n(1)}, waited=True, asked="Another question?")
    assert out["status"] == "changed"


@pytest.mark.parametrize("carried_out", [True, False])
def test_a_card_the_dashboard_acts_on_hears_of_the_edit_too(w, monkeypatch, carried_out):
    acts, svc = [], w.sjc.svc

    def act(action, option):
        acts.append(option)
        if not carried_out and len(acts) == 1:
            raise RuntimeError("not now")
    svc.act = act
    row = w.sjc.asks.get("autonomy", KEY)
    w.sjc.asks.write("autonomy", KEY, {**row, "session": asks.DASHBOARD, "session_ref": asks.DASHBOARD})
    answer(w, w.sjc, "coord", i=1)
    answer(w, w.sjc, "author", i=2, instead={"only": n(1)})
    assert acts == ["coord", None, "author"] and w.card(w.sjc)["answer"]["option"] == "author" and told(w) == []
    assert "instead_of" not in w.card(w.sjc)["answer"]
    monkeypatch.setattr(asks, "high_stakes", lambda row: True)
    assert answer(w, w.sjc, "coord", i=3, instead={"only": n(2)})["status"] == "other"
    assert acts == ["coord", None, "author"] and w.card(w.sjc)["answer"]["option"] == "author"


def test_through_the_route(w, monkeypatch):
    monkeypatch.setattr(api, "MOCK", True)
    monkeypatch.setattr(runtime, "_ASKS", w.at(w.sjc))
    monkeypatch.setattr(runtime, "_MESSAGES", w.sjc.mail)
    c = TestClient(Starlette(routes=api.routes))

    def send(i, option, text="", **kw):
        r = c.post("/api/summary/answer", json={"ask": KEY, "option": option, "text": text, "n": n(i), **kw})
        return r.status_code, r.json()
    send(1, "coord")
    for bad in ({}, "x", {"only": ""}):
        assert send(2, "author", instead=bad)[0] == 400
    assert send(2, "author", instead={"only": n(1)})[1]["status"] == "answered" and w.card(w.sjc)["answer"]["option"] == "author"
    begins(w)                                       # quiet: nothing follows from "author", so it is not at work on it
    send(3, "coord", instead={"only": n(2)})
    begins(w)
    before = len(told(w))
    code, first = send(4, answers.OWN_WORDS, "And tell the volunteers.", instead={"only": n(3)})
    assert code == 200 and first["status"] == "message" and first["answer"]["option"] == "coord"
    assert send(4, answers.OWN_WORDS, "And tell the volunteers.", instead={"only": n(3)})[1]["repeat"] is True       # once, whatever is sent again
    assert len(told(w)) == before + 1 and "And tell the volunteers." in told(w)[-1]
    [m] = [r for _k, r in w.sjc.mail.view("autonomy")]
    assert m["place"]["kind"] == "card" and m["place"]["ref"] == KEY
    assert "My answer is now: Allow them" in (send(5, "author", "Allow them", instead={"only": n(3)}), told(w)[-1])[1]


def photo(name):
    return {"name": name, "path": f"/tmp/{name}", "rel_path": f".uploads/{name}", "mime": "image/png", "session": "s1@alpha"}


def test_the_page_can_send_their_photo_once_more(w):
    first = answer(w, w.sjc, answers.OWN_WORDS, "Like this one.", i=1, files=[photo("shed.png")])
    [f] = asks.page_ask(w.card(w.sjc), KEY)["answer"]["files"]
    assert {"name": f["name"], **f["up"]} == photo("shed.png")
    w.settle()
    before = len(told(w))
    answer(w, w.sjc, answers.OWN_WORDS, "But green.", i=2, instead={"at": first["at"]}, files=[{"name": f["name"], **f["up"]}])
    w.settle()
    assert len(told(w)) == before + 1 and "But green." in told(w)[-1] and "/tmp/shed.png" in told(w)[-1]


@pytest.mark.parametrize("was,now", [(["a.png"], []), ([], ["a.png"]), (["a.png"], ["b.png"])])
def test_the_same_words_with_another_photo_are_another_answer(w, was, now):
    first = answer(w, w.sjc, answers.OWN_WORDS, "Like this one.", i=1, files=[photo(x) for x in was])
    out = answer(w, w.sjc, answers.OWN_WORDS, "Like this one.", i=2, instead={"at": first["at"]}, files=[photo(x) for x in now])
    assert out["at"] != first["at"] and [f["name"] for f in w.card(w.sjc)["answer"].get("files") or []] == now


@pytest.mark.parametrize("words", ["Like this one.", ""])
def test_the_same_words_and_photo_change_nothing(w, words):
    first = answer(w, w.sjc, answers.OWN_WORDS, words, i=1, files=[photo("a.png")])
    assert answer(w, w.sjc, answers.OWN_WORDS, words, i=2, instead={"at": first["at"]}, files=[photo("a.png")])["at"] == first["at"]


def test_a_session_at_work_gets_only_the_photo_it_hasn_t(w, monkeypatch):
    monkeypatch.setattr(api, "MOCK", True)
    monkeypatch.setattr(runtime, "_ASKS", w.at(w.sjc))
    monkeypatch.setattr(runtime, "_MESSAGES", w.sjc.mail)
    c = TestClient(Starlette(routes=api.routes))
    answer(w, w.sjc, answers.OWN_WORDS, "Like this one.", i=1, files=[photo("a.png")])
    w.settle()
    begins(w)
    r = c.post("/api/summary/answer", json={"ask": KEY, "option": answers.OWN_WORDS, "text": "And this.", "n": n(2), "instead": {"only": n(1)},
                                            "files": [photo("a.png"), photo("b.png")]})
    assert r.json()["status"] == "message" and "/tmp/b.png" in told(w)[-1] and "/tmp/a.png" not in told(w)[-1]
    assert [f["name"] for f in w.card(w.sjc)["answer"]["files"]] == ["a.png"]
