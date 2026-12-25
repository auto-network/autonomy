"""Unread: one state per card, and new only when it changed since the operator
last saw it."""
import pytest

from tools.dashboard.plugins.summary import asks, runtime, seen, updates
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.dashboard.tests.test_jobs import org  # noqa: F401  (the signed-organization fixture)

KEY = "s1@tag:q1"
WORDS = updates.EXAMPLE["working"]


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setattr(runtime, "_FACES", {})                          # how an organization looked to a test before this one
    e = Env()
    e.book = seen.SeenBook(seen.MemorySeenStore())
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_SEEN", e.book)
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {})
    clock = {"t": 0}

    def tick():                                 # every change gets its own second
        clock["t"] += 1
        return f"2026-12-22T21:{clock['t'] // 60:02d}:{clock['t'] % 60:02d}Z"
    monkeypatch.setattr(asks, "now_iso", tick)
    monkeypatch.setattr(runtime, "RECEIPT_DAYS", 10_000)
    e.submit(GOOD)
    e.svc.tick("autonomy")
    e.card = lambda: runtime.build_state()["orgs"][0]["topics"][0]["asks"][0]
    e.new = lambda: (lambda c: not c["seen_at"] or c["updated_at"] > c["seen_at"])(e.card())
    e.see = lambda: runtime.mark_seen(KEY, e.card()["updated_at"])
    return e


def test_one_state_per_card_through_its_life(page):
    svc = page.svc

    def state():
        return page.card()["state"]
    assert state() == "ask"
    page.live = False
    svc.answer("autonomy", KEY, "coord", "", "op")
    assert state() == "undelivered" and page.card()["answer"]["undelivered"] is True
    page.live = True
    page.now += 10_000
    svc.tick("autonomy")
    assert state() == "sent"
    svc.progress("autonomy", KEY, step=1, **WORDS)
    assert state() == "working"
    svc.progress("autonomy", KEY, step=2, yours=True, **WORDS)
    assert state() == "yours"
    svc.progress("autonomy", KEY, failed="no", **WORDS)
    assert state() == "failed"
    svc.progress("autonomy", KEY, done=True, **WORDS)
    assert state() == "done"
    svc.revert("autonomy", KEY)
    assert state() == "ask"
    svc.answer("autonomy", KEY, "author", "", "op")
    assert state() == "decided"


def test_a_card_is_new_until_seen_and_again_when_it_changes(page):
    assert page.card()["seen_at"] is None and page.new()
    page.see()
    assert not page.new()
    page.svc.answer("autonomy", KEY, "coord", "", "op")
    page.svc.progress("autonomy", KEY, step=1, **WORDS)
    assert page.new()
    page.see()
    page.svc.tick("autonomy")                   # the librarian lets the words through: that is news
    assert page.new()
    page.see()
    page.now += 86_400                          # silence, retries and more passes are not
    page.svc.tick("autonomy")
    assert not page.new()


def test_the_page_and_the_server_agree_on_when_a_card_changed(page):
    """The page derives it from the fields; it must equal updated_at."""
    def as_page(c):
        a = c.get("answer")
        return (a["work"].get("at") or a["at"]) if a else c["asked_at"]
    assert as_page(page.card()) == page.card()["updated_at"]
    page.svc.answer("autonomy", KEY, "coord", "", "op")
    assert as_page(page.card()) == page.card()["updated_at"]
    page.svc.progress("autonomy", KEY, step=1, **WORDS)
    assert as_page(page.card()) == page.card()["updated_at"]


def test_seen_never_moves_back_or_past_the_newest_change(page):
    page.see()
    at = page.card()["seen_at"]
    runtime.mark_seen(KEY, "2020-01-01T00:00:00Z")
    assert page.card()["seen_at"] == at
    runtime.mark_seen(KEY, "2999-01-01T00:00:00Z")          # would hide everything to come
    assert page.card()["seen_at"] == at
    runtime.mark_seen(KEY, "zzzz")
    assert page.card()["seen_at"] == at
    assert runtime.mark_seen("s1@tag:other", at) is False


def test_marks_are_written_together_and_only_when_they_move(page):
    for _ in range(5):
        page.see()
    assert page.book.store.writes == 0 and not page.new()   # visible before it is stored
    assert runtime.flush_seen() == 1 and page.book.store.writes == 1
    page.see()
    assert runtime.flush_seen() == 0 and page.book.store.writes == 1


def test_a_failed_write_keeps_the_mark_for_the_next_pass(page):
    page.see()
    real, page.book.store.write = page.book.store.write, lambda k, a: 1 / 0
    with pytest.raises(ZeroDivisionError):
        runtime.flush_seen()
    page.book.store.write = real
    assert not page.new() and runtime.flush_seen() == 1


def test_rows_of_cards_that_left_the_page_are_removed(page):
    page.see()
    runtime.flush_seen()
    page.submit(dict(GOOD, id="q2"))
    page.svc.tick("autonomy")
    page.svc.dismiss("autonomy", KEY)
    assert runtime.mark_seen("s1@tag:q2", "2026-12-22T22:00:00Z")
    runtime.flush_seen()
    assert set(page.book.store.rows) == {"s1@tag:q2"}


def test_unreadable_marks_make_nothing_glow(page, monkeypatch):
    monkeypatch.setattr(page.book.store, "all", lambda: 1 / 0)
    assert "seen_at" not in page.card()


def test_nothing_is_said_under_a_pile_whose_cards_have_updates(page):
    def now():
        return runtime.build_state()["orgs"][0]["topics"][0]["now"]
    assert now() == ""                                            # the marks say how many there are
    page.svc.answer("autonomy", KEY, "coord", "", "op")
    assert now() == "Working on your answers."
    page.svc.progress("autonomy", KEY, step=1, **WORDS)
    page.svc.tick("autonomy")
    assert now() == ""


def test_marks_live_in_the_operators_own_settings(org):  # noqa: F811
    """The real store: personal, one row per card, updated in place, removable."""
    from tools.dashboard.plugins.summary.entrypoints.schemas import SEEN_SET_ID
    from tools.graph.schemas.registry import declared_home
    assert declared_home(SEEN_SET_ID) == "personal"
    s = seen.SettingsSeenStore()
    s.write(KEY, "2026-12-22T21:00:00Z")
    s.write(KEY, "2026-12-22T21:05:00Z")
    s.write("s1@tag:q2", "2026-12-22T21:01:00Z")
    assert s.all() == {KEY: "2026-12-22T21:05:00Z", "s1@tag:q2": "2026-12-22T21:01:00Z"}
    s.remove([KEY])
    assert set(s.all()) == {"s1@tag:q2"}


def test_the_organization_brings_its_own_color_and_icon(page, monkeypatch):
    from tools.dashboard import org_identity
    ident = {"name": "autonomy", "color": "#123456", "favicon": None}
    monkeypatch.setattr(org_identity, "resolve_org_identity", lambda slug: ident)
    o = runtime.build_state()["orgs"][0]
    assert (o["name"], o["color"]) == ("Autonomy", "#123456") and "icon" not in o
    ident.update(name="The Library", favicon="data:image/png;base64,AA")
    o = runtime.build_state()["orgs"][0]
    assert (o["name"], o["icon"]) == ("The Library", "data:image/png;base64,AA")


@pytest.mark.parametrize("why", [{"yours": True}, {"failed": "It broke."},
                                 {**WORDS, "headline": "The rule is written down.", "link": {"label": "Read it", "href": "/graph/rule"}}], ids=["yours", "failed", "open"])
def test_a_returned_card_is_on_top_only_until_they_have_seen_it(page, why):
    """The page says it saw the card as the card says it changed."""
    page.svc.answer("autonomy", KEY, "coord", "", "op")
    page.svc.progress("autonomy", KEY, step=1, **WORDS)
    page.see()
    page.svc.dismiss("autonomy", KEY)
    page.submit(dict(GOOD, id="plain", ask="Should the lamp go to the yard?"))
    page.submit(dict(GOOD, id="held", ask="Can the workshop be announced?", holds_up="The invitations can't be printed"))
    page.svc.tick("autonomy")
    ids = lambda: [a["id"].partition(":")[2] for a in runtime.build_state()["orgs"][0]["topics"][0]["asks"]]  # noqa: E731
    assert ids() == ["held", "plain"]
    page.svc.progress("autonomy", KEY, **why)
    page.svc.tick("autonomy")                   # the librarian lets the words through
    assert ids() == ["held", "q1", "plain"]
    card = next(a for a in runtime.build_state()["orgs"][0]["topics"][0]["asks"] if a["id"] == KEY)
    assert card["updated_at"] == card["answer"]["work"]["at"] >= card["answer"]["back"] > card["seen_at"]
    assert runtime.mark_seen(KEY, card["answer"]["work"]["at"])
    assert ids() == ["held", "plain", "q1"]


def test_the_seven_days_are_the_pages_own(page):
    page.svc.answer("autonomy", KEY, "coord", "", "op")
    late = asks._ts(page.svc.card("autonomy", KEY)["answer"]["at"]) + 9_000 * 86_400
    assert runtime.on_page(page.svc.card("autonomy", KEY), late)            # the fixture's limit, not today's date


def test_a_question_that_may_not_wait_for_them_any_more_stands_behind_those_that_do(page):
    for q in ("second", "third"):
        page.submit(dict(GOOD, id=q, ask=f"Should the {q} lamp go to the yard?"))
    page.svc.tick("autonomy")
    asks_ = lambda: runtime.build_state()["orgs"][0]["topics"][0]["asks"]  # noqa: E731
    first = asks_()[0]["id"]
    row = page.store.get("autonomy", first)
    page.store.write("autonomy", first, {**row, "recheck": {**(row.get("recheck") or {}), "state": "silent"}})
    got = asks_()
    assert [a["id"] for a in got].index(first) == 2 and got[2]["recheck"]["counts"] is False


def test_what_lay_on_top_is_marked_apart_from_what_is_new(page):
    """The order of the cards goes by it; whether a card glows doesn't."""
    assert page.card()["looked_at"] is None
    assert runtime.mark_looked(KEY)
    first = page.card()["looked_at"]
    assert first and page.card()["seen_at"] is None and page.new()
    assert runtime.mark_looked(KEY) and page.card()["looked_at"] > first
    assert not runtime.mark_looked("s1@tag:nothing") and not runtime.mark_looked("msg:s1:1")
    runtime.flush_seen()
    assert page.book.store.rows[runtime.LOOKED + KEY] == page.card()["looked_at"]


def test_the_look_goes_with_its_card(page):
    runtime.mark_looked(KEY)
    page.book.store.rows.update({runtime.LOOKED + "s9@tag:old": "2020-01-01T00:00:00Z", runtime.LOOKED + KEY: "2020-01-01T00:00:00Z"})
    runtime.flush_seen()
    assert set(page.book.store.rows) == {runtime.LOOKED + KEY}          # the card is still there, however old the look


def test_a_list_of_what_was_asked_for_is_looked_at_too(page):
    from tools.dashboard.plugins.summary.runtime import orgs_now
    org = next(iter(orgs_now().members))
    assert runtime.mark_looked("asked:s1", org) and runtime.LOOKED + "asked:s1@" + org in page.book.all()
    assert not runtime.mark_looked("asked:s1", "nowhere") and not runtime.mark_looked("asked:s1")
