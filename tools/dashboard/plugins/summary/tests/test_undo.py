"""Undo after Dismiss (auto-cy7da), at the server: what counted before counts
again, on every machine, and nobody hears of a dismissal that was undone."""
import pytest

from tools.dashboard.plugins.summary import asks, runtime, seen, updates
from tools.dashboard.plugins.summary.tests import browser
from tools.dashboard.plugins.summary.tests.test_asked import p, q, repo, sections, with_projects  # noqa: F401  (p, q and repo are fixtures)
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.dashboard.plugins.summary.tests.test_messages import five, m, routes, shown  # noqa: F401  (five, m and routes are fixtures)

KEY, N = "s1@tag:q1", "number-{:06d}".format


@pytest.fixture
def clock(monkeypatch):
    at = {"now": "2026-12-23T10:00:00Z"}
    monkeypatch.setattr(asks, "now_iso", lambda: at["now"])
    return at


@pytest.mark.parametrize("before", ["", "2026-12-20T00:00:00Z", "2026-12-20T00:00:00Z/heard"])
@pytest.mark.parametrize("written", [False, True])
def test_a_mark_taken_back_counts_as_the_one_before_it(clock, before, written):
    store = seen.MemorySeenStore()
    book, other = seen.SeenBook(store), seen.SeenBook(store)
    if before:
        store.write("k", before)
    for _ in range(3):                          # put away and undone again and again within one second, always as it was at one time
        book.put_away({"k": "2026-12-21T00:00:00Z"})
        if written:
            book.flush()
            assert other.all() == {"k": "2026-12-21T00:00:00Z"}
        assert book.all() == {"k": "2026-12-21T00:00:00Z"}
        assert book.take_back(["k"])
        assert book.all().get("k", "") == before
        book.flush()
        assert other.all().get("k", "") == before
    assert not book.take_back(["never"])


def test_the_same_number_again_changes_nothing(clock):
    book = seen.SeenBook(seen.MemorySeenStore())
    book.put_away({"k": "2026-12-21T00:00:00Z"}, N(1))
    book.put_away({"k": "2026-12-22T00:00:00Z"}, N(1))
    assert book.all() == {"k": "2026-12-21T00:00:00Z"} and book.take_back(["k"], N(2)) and book.take_back(["k"], N(2)) and book.all() == {}
    book.put_away({"k": "2026-12-21T00:00:00Z"}, N(1))      # a late copy of the first
    assert book.all() == {}


def test_what_they_asked_for_comes_back_with_the_lines_it_had(q, monkeypatch):  # noqa: F811
    with_projects(monkeypatch, desk=["s1"])
    ids = [q.took(line=x).json()["id"] for x in ("One", "Two")]
    was = sections()["Desk"]["asked"]
    for i in (0, 2):
        assert q.post("dismiss", {"ask": "asked:p-desk", "at": was["at"], "n": N(i)}).json() == {"ok": True, "changed": False, "undo_s": asks.UNDO_S}
        assert sections() == {}
        for _ in range(2):
            assert q.post("putback", {"ask": "asked:p-desk", "with": ids, "n": N(i + 1)}).json() == {"status": "put_back"}
        assert sections()["Desk"]["asked"] == was
    assert q.post("putback", {"ask": "asked:p-desk", "with": ["nothing"]}).status_code == 404 and q.post("putback", {"ask": "asked:p-desk", "with": 7}).status_code == 400


def test_an_answered_card_comes_back_and_its_answer_stands(monkeypatch):
    e = Env()
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {})
    e.submit(GOOD)
    e.svc.tick("autonomy")
    assert e.svc.put_back("autonomy", KEY)["status"] == "changed" and e.svc.put_back("autonomy", "s1@tag:none")["status"] == "missing"
    e.svc.answer("autonomy", KEY, "coord", "", "op", n=N(1))
    e.svc.tick("autonomy")
    told, at = len(e.sent), e.svc.card("autonomy", KEY)["answer"]["at"]
    cards = lambda: [a for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"]]  # noqa: E731
    [was] = cards()
    assert e.svc.dismiss("autonomy", KEY, n=N(2), at=at) == {"status": "dismissed", "undo_s": asks.UNDO_S} and cards() == []
    # its session reports within those seconds: it hears nothing of a dismissal
    since = asks._ts(e.svc.card("autonomy", KEY)["dismissed_at"])
    e.now = since + asks.UNDO_S - 1
    said = e.svc.progress("autonomy", KEY, step=1, **updates.EXAMPLE["working"])
    assert "note" not in said and said["words"]["status"] != "unseen"
    e.now = since + asks.UNDO_S
    assert "dismissed" in e.svc.progress("autonomy", KEY, step=1, **updates.EXAMPLE["working"])["note"]
    assert e.svc.put_back("autonomy", KEY, n=N(3), at="2020-01-01T00:00:00Z")["status"] == "changed" and cards() == []
    for _ in range(2):
        assert e.svc.put_back("autonomy", KEY, n=N(3), at=at)["status"] == "put_back"
        [now] = cards()
        assert now["answer"]["at"] == at and now["answer"]["option"] == "coord" and now["id"] == was["id"]
    e.svc.dismiss("autonomy", KEY, n=N(2), at=at)           # a late copy of the first dismissal
    assert len(cards()) == 1 and len(e.sent) == told
    e.svc.dismiss("autonomy", KEY, n=N(4), at=at)
    assert cards() == []


def test_messages_put_away_with_one_tap_come_back_with_one(five):  # noqa: F811
    have = sorted((x for x in runtime.build_state()["orgs"][0]["messages"] if x["place"]["kind"] == "card"), key=lambda x: x["updated_at"])
    what = {"id": have[-1]["id"], "at": have[-1]["updated_at"], "with": {k: v for x in have for k, v in {x["id"]: x["updated_at"], **x.get("behind", {})}.items()}}
    was = shown()
    for i in (0, 2):
        assert five.post("message/dismiss", {**what, "n": N(i)}).json() == {"ok": True, "undo_s": asks.UNDO_S} and shown() == []
        for _ in range(2):
            assert five.post("message/putback", {**what, "n": N(i + 1)}).json() == {"status": "put_back"} and shown() == was
        runtime.seen_book().flush()                         # as another machine reads it
        runtime.seen_book()._held.clear()
        assert shown() == was
    # what went before stays away: only the last tap is undone
    five.post("message/dismiss", {**what, "n": N(8)})
    five.post(f"message/{five.ids[4]}/reply", {"text": "One more thing."})
    assert shown() == ["n4"]
    [last] = [x for x in runtime.build_state()["orgs"][0]["messages"] if x["place"]["kind"] == "card"]
    again = {"id": last["id"], "at": last["updated_at"], "with": {}}
    five.post("message/dismiss", {**again, "n": N(9)})
    assert shown() == []
    five.post("message/putback", {**again, "n": N(10)})
    assert shown() == ["n4"]


def test_in_chromium():
    assert "PASS" in browser.run("undo")
