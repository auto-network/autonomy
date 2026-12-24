"""Finished cards pile up for ever; the page and the loop must not read them
all (measured 2026-12-22: 0.9 ms each, 920 ms for a page load with 1,000).
Real signed Settings, with rows as old as they say."""
import time
from datetime import datetime, timedelta, timezone

import pytest

from tools.dashboard import server  # noqa: F401  (first: its import resets the process's signer)
from tools.dashboard.plugins.summary import asks, librarian, messages, runtime, seen
from tools.dashboard.plugins.summary.entrypoints.schemas import ANSWER_SET_ID, ASK_SET_ID, MESSAGE_REPLY_SET_ID, MESSAGE_SET_ID
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401  (the signed-organization fixture)
from tools.graph import settings_ops
from tools.network.settingskit import envelope


def iso(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def page(org, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "orgs_now", lambda: runtime.page_orgs.Orgs(shown=(ORG,), members=(ORG,), unattended=(ORG,)))
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "status_mode", lambda: "off")
    monkeypatch.setattr(runtime, "live_session_rows", lambda o: [])
    monkeypatch.setattr(runtime, "_overview_topic", lambda o, s: {})
    monkeypatch.setattr(librarian, "machine_tag", lambda: "tag")
    sent = []
    svc = asks.AskService(runtime.SettingsAskStore(), notify=lambda *a: True, deliver=lambda ref, t, c: sent.append(t) or True,
                          answers=runtime.SettingsAnswers(), tag=lambda: "tag")
    for name in ("_SUCCESSION", "_MESSAGES"):
        monkeypatch.setattr(runtime, name, None)
    monkeypatch.setattr(runtime, "_ASKS", svc)
    svc.sent = sent
    return svc


def aged(set_id, key, days):
    """The row's own time, as a write that long ago would have left it. Not a
    signed field, so the row still verifies."""
    db = settings_ops._open(ORG, set_id)
    try:
        db.conn.execute("UPDATE settings SET updated_at=?, created_at=? WHERE set_id=? AND key=?", (iso(days), iso(days), set_id, key))
        db.conn.commit()
    finally:
        db.close()


def card(svc, q, state, days, *, op_days=None, **answer):
    key, t = f"s1@tag:{q}", iso(days)
    row = {"session": "s1", "session_ref": "s1@alpha", "ask_id": q, "state": state, "ask": f"Ship {q}?", "options": [
        {"id": "a", "label": "Yes", "then": {"title": "Shipping", "steps": ["x"]}}], "created_at": t, "updated_at": t, "answer": {}, "review": {}}
    if state == "answered":
        row["answer"] = {"option": "a", "label": "Yes", "text": "Yes", "at": t, "delivery": "delivered",
                         "work": {"state": "done", "title": "x", "steps": []}, **answer}
    svc.store.write(ORG, key, row)
    aged(ASK_SET_ID, key, days)
    if state == "answered" or op_days is not None:
        d = days if op_days is None else op_days
        at = t if op_days is None else iso(d)               # one time: a second later would be a newer answer
        svc.answers.write(ORG, key, {"option": "a", "label": "Yes", "text": "Yes", "at": at, "by": "op"})
        aged(ANSWER_SET_ID, key, d)
    return key


def on_the_page():
    return {a["id"].split(":")[1] for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"]}


def test_a_load_and_a_pass_check_no_more_rows_when_old_ones_pile_up(page, monkeypatch):
    checked = []
    verify = envelope.verify_record
    monkeypatch.setattr(envelope, "verify_record", lambda *a: checked.append(1) or verify(*a))
    card(page, "open", "shown", 0)
    card(page, "new", "answered", 1)

    def cost():
        checked.clear()
        shown = on_the_page()
        page.tick(ORG, owner="@tag:")
        runtime.succession().tick(ORG)
        runtime.message_service().tick(ORG, "@tag:")
        return shown, len(checked)
    before = cost()
    for i in range(25):
        card(page, f"old{i}", "answered", 30)
        runtime.message_service().store.write(ORG, f"s1@tag:m{i}", {"to": "s1@alpha", "text": "x", "at": iso(30), "delivery": "delivered"})
        aged(MESSAGE_SET_ID, f"s1@tag:m{i}", 30)
    assert cost() == before == ({"open", "new"}, before[1])
    # the jobs that look further back still have them all
    assert len(page.view(ORG)) == 27 and len(runtime.message_service().view(ORG)) == 25


def test_what_is_old_and_not_finished_is_still_read(page):
    card(page, "open", "shown", 40)                                                     # nobody answered for weeks
    card(page, "answered-now", "shown", 40, op_days=0)                                  # the owner hasn't taken it up yet
    card(page, "answered-then", "shown", 40, op_days=30)                                # nor this one: it must not look open
    card(page, "in-review", "review", 40)
    card(page, "waiting", "answered", 40, delivery="waiting")
    card(page, "words", "answered", 40, work={"state": "working", "title": "x", "steps": [], "pending": {"id": "1"}})
    key = card(page, "taken-back", "answered", 40)                                      # today, after a month
    page.answers.write(ORG, key, {**page.answers.get(ORG, key), "taken_back_at": iso(0)})
    card(page, "finished", "answered", 40)
    got = {k.split(":")[1]: r["state"] for k, r in page.current(ORG)}
    assert got == {"open": "shown", "answered-now": "answered", "answered-then": "answered", "in-review": "review",
                   "waiting": "answered", "words": "answered", "taken-back": "shown"}
    assert on_the_page() == {"open", "answered-now", "taken-back"}


def test_an_old_message_answered_today_shows_and_old_marks_go(page, monkeypatch):
    mail = runtime.message_service()
    for mid in ("then", "now"):
        mail.store.write(ORG, f"s1@tag:{mid}", {"to": "s1@alpha", "text": "When?", "at": iso(30), "delivery": "delivered"})
        aged(MESSAGE_SET_ID, f"s1@tag:{mid}", 30)
    mail.answers.write(ORG, "s1@tag:now", {"replies": [{"text": "Today.", "at": iso(0)}]})
    assert [m["reply"]["text"] for m in mail.for_page(ORG, {}, lambda r: r)] == ["Today."]
    assert MESSAGE_REPLY_SET_ID == mail.answers.set_id

    book = seen.SeenBook(seen.MemorySeenStore())
    monkeypatch.setattr(runtime, "_SEEN", book)
    open_, gone = card(page, "open", "shown", 40), card(page, "gone", "withdrawn", 0)
    keep = {open_: iso(40), "s1@tag:not-here-yet": iso(1), runtime.AWAY + "s1@tag:b": iso(2), runtime.STATUS_SEEN + "p": iso(60)}
    book.store.rows.update({**keep, gone: iso(0), "s1@tag:finished": iso(30), runtime.AWAY + "s1@tag:a": iso(30)})
    book.mark(open_, iso(0))
    runtime.flush_seen()
    assert set(book.store.rows) == set(keep)


def test_the_page_never_waits_for_a_new_fingerprint(monkeypatch):
    calls = []

    class Svc:
        def inputs(self, org, key, rec):
            calls.append(1)
            if len(calls) == 2:
                raise OSError("unreadable for a moment")
            if len(calls) > 2:
                time.sleep(0.2)
            return {}, f"f{len(calls)}"
    monkeypatch.setattr(runtime, "_FINGERPRINTS", {})
    monkeypatch.setattr(runtime, "FINGERPRINT_S", 0)
    ask = lambda: runtime._recent_fingerprint(ORG, "p", {}, Svc())  # noqa: E731

    def renewed(n):
        until = time.monotonic() + 5
        while (len(calls) < n or runtime._RENEWING) and time.monotonic() < until:
            time.sleep(0.01)
        return len(calls) == n
    assert ask() == "f1" and ask() == "f1" and renewed(2)                               # the renewal failed
    t = time.monotonic()
    assert ask() == ask() == "f1" and time.monotonic() - t < 0.15 and renewed(3)        # one at a time, beside the page
    monkeypatch.setattr(runtime, "FINGERPRINT_S", 60)
    assert ask() == "f3" and len(calls) == 3
