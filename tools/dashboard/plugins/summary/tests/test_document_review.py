"""The review of the documents sessions write (document_review.py)."""
import asyncio
import dataclasses
import json
import threading
import time
from types import SimpleNamespace

import pytest

from tools.dashboard.plugins.summary import document_review as dr, librarian, plan_review, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_authz import OPERATOR, SESSION, client
from tools.dashboard.plugins.summary.tests.test_documents import service
from tools.graph import ops
from tools.graph.db import GraphDB
from tools.graph.tests.test_ops_writes import orgs_root  # noqa: F401 -- the fixture

EMPTY, SLOGAN = "You own the whole of it.", "A help, not a guard."
TEXT = f"# Data retention\n\nBackups are deleted after 30 days. {EMPTY}\n\n{SLOGAN}\n"


def reply(*quotes, instead="delete"):
    return json.dumps({"verdict": "return" if quotes else "clear", "findings": [{"quote": q, "rule": 2, "instead": instead} for q in quotes]})


PACE = dr.PACE
QUICK = dataclasses.replace(PACE, quiet_s=0)            # what a test writes is read at once


class Room:
    """One organization's notes, a reader that names what stands in ``bad``."""

    def __init__(self):
        self.bad, self.told, self.asked, self.now = [EMPTY, SLOGAN], [], [], time.time() + 60
        self.awake = self.on = self.allowed = True
        self.checked, self.wrong, self.instead = [], [], "delete"
        self.looked, self.fine = [], []
        self.svc = dr.DocumentReviews(
            runtime.MemorySetStore("DocumentReviewV1"), read=runtime._document_to_review, ask=self.ask,
            writer=lambda org, d: d["by"] + "@alpha", awake=lambda ref: self.awake, tell=lambda ref, text: self.told.append((ref, text)) or True,
            on=lambda org: self.on, admit=lambda org, note: (self.allowed, "its limit"), clock=lambda: self.now)
        self.note = ops.create_note(TEXT, org="autonomy", session_id="writer")["id"]

    def ask(self, org, primer, texts):
        if primer == dr.SURE:
            if isinstance(self.fine, Exception):
                raise self.fine
            self.looked.append(texts)
            return [json.dumps({"verdicts": [{"n": n, "fine": q in self.fine} for n, q in enumerate(
                line[10:] for line in text.splitlines() if line.startswith("SENTENCE: "))]}) for text in texts]
        if primer == dr.CHECK:
            self.checked.append(texts)
            if isinstance(self.wrong, Exception):
                raise self.wrong
            return [json.dumps({"changed": [{"n": n, "fact": "x"} for n in self.wrong]}) if i == 0 else '{"changed": []}' for i in range(len(texts))]
        assert dr.RULES in primer and dr.REPLY in primer
        self.asked.append(texts)
        if isinstance(self.bad, Exception):
            raise self.bad
        return [reply(*[b for b in self.bad if b in text], instead=self.instead) for text in texts]

    def review(self):
        return self.svc.review("autonomy", self.note)

    def row(self):
        return self.svc.store.get("autonomy", self.note)

    def mark(self):
        return self.svc.mark("autonomy", self.note, ops.note_document(self.note, org="autonomy")["source"])

    def write(self, text, session="writer"):
        ops.update_note(self.note, text, org="autonomy", session_id=session)


@pytest.fixture
def room(orgs_root, monkeypatch):  # noqa: F811
    monkeypatch.setattr(dr, "PACE", QUICK)
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("anchore").close()
    return Room()


def test_the_writer_gets_the_sentences_with_their_rule_and_what_to_do(room):
    assert room.mark() == ""
    assert room.review() == "told"
    ref, text = room.told[0]
    assert ref == "writer@alpha"
    for part in ("Data retention", EMPTY, SLOGAN, "(rule 2)", "Delete it.", f'graph document stays {room.note[:12]} NUMBER "why"'):
        assert part in text
    assert room.mark() == "checking"
    assert room.review() == "nothing new" and len(room.asked) == 1


def test_a_sentence_that_is_certainly_fine_is_taken_out_and_not_named_again(room):
    room.fine = [EMPTY]
    assert room.review() == "told"
    assert SLOGAN in room.told[0][1] and EMPTY not in room.told[0][1]
    assert "Backups are deleted after 30 days." in room.looked[0][0]            # it judges in the passage
    row = room.row()
    assert row["fine"] == [EMPTY] and [f["quote"] for f in row["findings"]] == [SLOGAN]
    room.fine = []
    room.write(TEXT.replace(f"30 days. {EMPTY}", f"31 days. {EMPTY}"))
    room.review()
    assert len(room.told) == 1 and room.row()["fine"] == [EMPTY]


def test_when_all_are_fine_nobody_is_told_and_the_document_counts_as_checked(room):
    room.fine = [EMPTY, SLOGAN]
    assert room.review() == "clear" and not room.told and not room.checked and room.mark() == "checked"


@pytest.mark.parametrize("bad", [RuntimeError("no account"), None])
def test_without_a_second_look_every_sentence_goes_to_the_writer(room, bad, monkeypatch):
    if bad:
        room.fine = bad
    else:
        real = room.svc.ask
        monkeypatch.setattr(room.svc, "ask", lambda org, primer, texts: ["Certainly!"] if primer == dr.SURE else real(org, primer, texts))
    assert room.review() == "told"
    assert EMPTY in room.told[0][1] and SLOGAN in room.told[0][1] and room.row()["fine"] == []


@pytest.mark.parametrize("numbers", [(1, 2), (0, 0), (0,), (0, 1, 2), ("0", "1")])
def test_a_second_look_with_wrong_numbers_takes_nothing_out(room, numbers, monkeypatch):
    real = room.svc.ask
    monkeypatch.setattr(room.svc, "ask", lambda org, primer, texts: [json.dumps(
        {"verdicts": [{"n": n, "fine": True} for n in numbers]})] if primer == dr.SURE else real(org, primer, texts))
    assert room.review() == "told"
    assert EMPTY in room.told[0][1] and SLOGAN in room.told[0][1] and room.row()["fine"] == []


def test_a_mended_document_is_reviewed(room):
    room.review()
    room.write("# Data retention\n\nBackups are deleted after 30 days.\n")
    assert room.mark() == "checked"                     # what is left was read
    assert room.review() == "nothing new" and len(room.asked) == 1
    room.write("# Data retention\n\nBackups are deleted after 30 days, in every region.\n")
    assert room.mark() == ""
    assert room.review() == "clear"
    assert room.mark() == "checked" and len(room.told) == 1


def test_a_sentence_is_named_once_and_may_stay(room):
    room.review()
    assert room.svc.stays("autonomy", room.note, 1, " ", "writer@alpha")["status"] == "rejected"
    assert room.svc.stays("autonomy", room.note, 9, "why", "writer@alpha")["status"] == "missing"
    assert room.svc.stays("autonomy", room.note, 1, "It quotes the contract.", "writer@alpha") == {"status": "ok", "left": 1}
    room.write(TEXT.replace(SLOGAN, "The deletion runs at 02:00 UTC."))
    assert room.review() == "clear"
    assert room.mark() == "checked" and len(room.told) == 1


LONG = [f"Sentence number {n} says when a backup is deleted." for n in range(12)]


def test_after_its_list_a_document_is_read_once_more_and_then_rests(room):
    lines = [*LONG, EMPTY]
    write = lambda: room.write("# Data retention\n\n" + "\n\n".join(lines) + "\n")     # noqa: E731
    write()
    assert room.review() == "told"
    # The writer mends it. Only what is new is read, and what the reader says of the rest is not passed on.
    lines[-1], room.bad = SLOGAN, [SLOGAN, LONG[3]]
    write()
    assert room.review() == "told"
    [text] = room.asked[-1]
    assert SLOGAN in text and "# Data retention" in text and LONG[3] not in text
    # And mends it again: that is not read any more today.
    lines[-1] = "This is what matters."
    write()
    assert room.review() == "rests" and len(room.asked) == len(room.told) == 2
    assert room.mark() == ""
    room.now += dr.PACE.rest_s
    room.bad = ["This is what matters."]
    assert room.review() == "told" and SLOGAN not in room.asked[-1][0]


def test_a_document_that_rests_is_read_when_a_third_of_it_is_new_and_never_more_than_four_times_a_day(room):
    room.bad, lines = [], list(LONG)
    for n in range(8):
        room.write("# Data retention\n\n" + "\n\n".join(lines) + "\n")
        room.review()
        lines = [f"Version {n} changes sentence {k}." for k in range(5)] + lines[5:]
    assert len(room.asked) == dr.PACE.most


def test_a_document_that_is_still_changing_is_not_read(room, monkeypatch):
    monkeypatch.setattr(dr, "PACE", PACE)
    room.now = time.time() + PACE.quiet_s - 90
    assert room.review() == "still changing" and not room.asked
    room.now += 180
    assert room.review() == "told"


def test_what_was_read_before_there_was_a_pace_is_read_whole_once_it_changes(room):
    room.review()
    room.svc.store.write("autonomy", room.note, {k: v for k, v in room.row().items() if k != "pace"})
    assert room.review() == "nothing new" and room.mark() == "checking"
    room.write(TEXT + "\nA new line stands here.\n")
    room.review()
    assert "Backups are deleted" in room.asked[-1][0] and room.row()["pace"]["units"]


def test_the_list_waits_for_a_writer_who_is_not_at_work(room):
    room.awake = False
    assert room.review() == "waits" and not room.told
    assert room.mark() == ""                            # sentences are open, and nobody is mending them
    assert room.svc.waiting("autonomy") == [room.note]
    room.awake = True
    assert room.svc.pass_on("autonomy", room.note) == "told"
    assert room.svc.waiting("autonomy") == [] and room.svc.pass_on("autonomy", room.note) == "nothing new"


def test_what_the_operator_wrote_is_never_named(room):
    room.write(TEXT.replace(SLOGAN, "This is what matters."), session=None)
    room.bad = [EMPTY, "This is what matters."]
    assert room.review() == "told"
    assert EMPTY in room.told[0][1] and "This is what matters." not in room.told[0][1]


def test_a_note_only_the_operator_wrote_is_not_read(room):
    room.note = ops.create_note(TEXT, org="autonomy")["id"]
    assert room.review() == "not theirs to read" and not room.asked


def test_another_organizations_note_and_a_page_are_not_read(room):
    there = ops.create_note(TEXT, org="anchore", session_id="writer")["id"]
    assert room.svc.review("autonomy", there) == "not theirs to read" and not room.asked


@pytest.mark.parametrize("bad", [RuntimeError("no account"), ["unreadable"]])
def test_a_failed_reading_says_nothing_and_is_tried_again(room, bad, monkeypatch):
    room.bad = bad
    if isinstance(bad, list):
        monkeypatch.setattr(room.svc, "ask", lambda org, primer, texts: room.asked.append(texts) or ["Certainly!"])
    for n in range(1, dr.FAILURES_SOON + 1):
        assert room.review() == "failed"
        assert room.review() == "failed" and len(room.asked) == n      # not before a while
        room.now += dr.RETRY_S
    assert room.review() == "failed" and len(room.asked) == dr.FAILURES_SOON
    assert room.mark() == "" and not room.told
    room.now += dr.RETRY_LATE_S                         # never given up: the machine may be mended
    room.bad, room.svc.ask = [EMPTY], room.ask
    assert room.review() == "told"


def test_a_document_that_fails_and_keeps_changing_is_read_four_times_a_day_at_most(room):
    room.bad = RuntimeError("no account")
    for n in range(9):
        room.write(f"# Data retention\n\nVersion {n} says something else in every line.\n")
        room.review()
    assert len(room.asked) == dr.PACE.most and room.review() == "rests"
    room.now += dr.PACE.rest_s
    room.bad = []
    assert room.review() == "clear"


def test_off_or_at_its_limit_nothing_is_asked(room):
    room.on = False
    assert room.review() == "off"
    room.on, room.allowed = True, False
    with pytest.raises(dr.Held, match="its limit"):
        room.review()
    assert not room.asked and room.mark() == ""


def test_one_reading_at_a_time_and_the_view_says_so(room):
    began, go = threading.Event(), threading.Event()
    room.svc.ask = lambda org, primer, texts: (began.set(), go.wait(10), [reply()])[2]
    t = threading.Thread(target=room.review)
    t.start()
    assert began.wait(10)
    assert room.mark() == "checking" and room.review() == "is being read"
    go.set()
    t.join(10)
    assert room.mark() == "checked"


def test_a_proposal_that_could_change_a_fact_is_not_passed_on(room):
    room.instead, room.wrong = "You own the backups.", [1]          # the first of the two readings names the second proposal
    assert room.review() == "told"
    [texts] = room.checked
    assert len(texts) == dr.CHECKS and texts[0] == texts[1] and "Backups are deleted after 30 days." in texts[0] and f"SENTENCE: {SLOGAN}" in texts[0]
    first, second = room.told[0][1].split("\n2. ")
    assert "Instead: You own the backups." in first and SLOGAN in second and "Instead" not in second and "No proposal" in second


def test_proposals_that_could_not_be_checked_are_left_out(room):
    room.instead, room.wrong = "You own the backups.", RuntimeError("no account")
    assert room.review() == "told"                      # the sentences still go to the writer
    assert EMPTY in room.told[0][1] and "Instead" not in room.told[0][1] and room.told[0][1].count("No proposal") == 2


@pytest.mark.parametrize("old,new,held", [
    ("It costs 15 dollars.", "The price is 15 dollars.", True), ("It costs 15 dollars.", "It has a price.", False), ("Two of them wait.", "Some wait.", False),
    ("Then Stripe answers.", "The provider answers.", False), ("Then we answer.", "The seller answers.", True), ("See https://a.example/x now.", "See the page.", False),
    ("Run `graph note` first.", "Write the note first.", False), ("It says \u201cfree of charge\u201d there.", "It names no price.", False), ("It ends on 3 May.", "", False)])
def test_a_proposal_without_the_sentences_number_name_or_quotation_is_left_out(room, old, new, held):
    room.write(f"# Data retention\n\nThe first line. {old}\n")
    room.bad, room.instead = [old], new or "delete"
    room.review()
    assert ("No proposal" not in room.told[0][1]) == held and bool(room.checked) == held


def test_a_long_document_is_read_in_parts_that_name_their_title():
    lines = ["# The title", ""] + [f"Sentence number {n} stands here." for n in range(150)]
    pieces = dr.parts("\n".join(lines))
    assert len(pieces) == 3 and pieces[0].startswith("# The title")
    assert all("# The title" in p for p in pieces)
    for line in lines[2:]:
        assert any(line in p for p in pieces)
    assert dr.parts("# A\n\nShort.") == ["# A\n\nShort."]


def test_only_what_stands_in_the_text_is_a_finding():
    text = "**You own** the whole of it. Then more."
    found = dr.findings(reply("You own the whole of it.", "Never said here.", ""), text)
    assert [(f["quote"], f["instead"]) for f in found] == [("You own the whole of it.", "")]
    assert dr.findings(reply("You own the whole of it.", instead="You own the backups."), text)[0]["instead"] == "You own the backups."
    for broken in ("", "[]", '{"verdict": "maybe"}'):
        with pytest.raises(ValueError):
            dr.findings(broken, text)


def test_the_rules_are_nine_and_the_plan_reads_them(monkeypatch):
    assert [line[0] for line in dr.RULES.splitlines() if line[:1].isdigit()] == list("123456789")
    seen, calls = [], []

    def run(cmd, **kw):
        seen.append(json.loads(kw["input"]))
        out = json.dumps({"result": reply(), "session_id": "c1", "usage": {"input_tokens": 5, "output_tokens": 2}})
        return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps([{"code": 0, "out": out}, last]))
    plan = plan_review.PlanRenderer
    monkeypatch.setattr(plan_review, "PlanRenderer", lambda **kw: plan(sign_in=lambda: ("acct", "tok"), run=run, which=lambda n: n, **kw))
    from tools.dashboard import token_ledger
    monkeypatch.setattr(token_ledger, "record_call", lambda call, **kw: calls.append((call, kw)))
    last = {"code": 0, "out": json.dumps({"result": reply(EMPTY), "session_id": "c2"})}
    assert runtime._ask_document_reader("autonomy", "the primer", ["one", TEXT]) == [reply(), reply(EMPTY)]
    assert len(seen) == 1 and seen[0]["model"] == dr.MODEL and seen[0]["texts"] == ["one", TEXT] and seen[0]["timeout"] == dr.TIMEOUT_S
    assert seen[0]["primer"] == "the primer"
    assert [c["call_id"] for c, _kw in calls] == ["c1", "c2"] and calls[0][0]["paid_by"] == "plan" and calls[0][1] == {"use": dr.USE, "org": "autonomy"}
    last = {"late": True}                               # one part without a reply: the document counts as unread, what was used is recorded
    with pytest.raises(plan_review.PlanUnavailable):
        runtime._ask_document_reader("autonomy", "the primer", ["one", TEXT])
    assert len(calls) == 3


# ---- where it starts

@pytest.fixture
def wired(room, monkeypatch, tmp_path):
    """The service as the dashboard has it: this machine runs "writer"."""
    from agents import use_gate
    from tools.dashboard.dao import dashboard_db
    before = dashboard_db._active_path if dashboard_db._ready else None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    room.lines = []
    monkeypatch.setattr(use_gate, "line", lambda use, n, *, org: room.lines.append(n))
    monkeypatch.setattr(runtime, "_NOT_BEFORE", {})
    monkeypatch.setattr(runtime, "_HELD_UNTIL", {})
    monkeypatch.setattr(runtime, "_DOCUMENT_REVIEWS", room.svc)
    monkeypatch.setattr(runtime, "_REVIEWED_TO", {})
    monkeypatch.setattr(runtime, "_PASSED_ON_FROM", {})
    monkeypatch.setattr(runtime, "_LEFT_FROM", {})
    monkeypatch.setattr(runtime, "_reviews_there", lambda org, ref, ask=True: room.theirs)
    room.theirs = True
    monkeypatch.setattr(runtime, "document_review_on", lambda org: room.on)
    monkeypatch.setattr(dashboard_db, "get_tmux_name", lambda by: "writer" if by == "writer" else "")
    room.cards = []
    monkeypatch.setattr(runtime, "ask_service", lambda: SimpleNamespace(view=lambda org: room.cards))
    monkeypatch.setattr(runtime, "review_soon", lambda org, note: room.review())
    yield room
    dashboard_db.init_db(before)


def test_what_this_machines_sessions_wrote_lately_is_read_once(wired):
    elsewhere = ops.create_note(TEXT, org="autonomy", session_id="far")["id"]
    ops.create_note(TEXT, org="autonomy")               # the operator's
    runtime.review_new_documents("autonomy")
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == len(wired.told) == 1
    wired.write("# Data retention\n\nBackups are deleted after 31 days.\n")
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 2
    # Linked on a card of a session here, it is read here.
    wired.cards = [("k", {"state": "shown", "session_ref": f"writer@{runtime.machine_label()}", "links": [{"href": f"/graph/{elsewhere[:12]}"}]})]
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 3


def test_what_may_not_start_waits_in_line_and_is_read_later_also_after_a_restart(wired, later, monkeypatch):
    more = [ops.create_note(TEXT, org="autonomy", session_id="writer")["id"] for _ in range(2)]
    wired.allowed = False
    runtime.review_new_documents("autonomy")
    assert not wired.asked and wired.lines == [3]
    wired.allowed = True
    runtime.review_new_documents("autonomy")
    assert not wired.asked                              # the limit is asked again after some minutes
    monkeypatch.setattr(runtime, "_REVIEWED_TO", {})
    monkeypatch.setattr(runtime, "_HELD_UNTIL", {})
    later(20 * 3600)                                    # long after what a start looks back
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 3 and wired.lines[-1] == 0
    assert all(wired.svc.store.get("autonomy", n) for n in more)
    monkeypatch.setattr(runtime, "_REVIEWED_TO", {})
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 3


def test_an_old_note_that_waits_on_a_card_brings_up_no_others(wired, later, monkeypatch):
    note = ops.create_note(TEXT, org="autonomy", session_id="far")["id"]
    monkeypatch.setattr(dr, "LATELY_S", 60)
    later(7200)
    monkeypatch.setattr(runtime, "_here", lambda ref: "")
    wired.cards = [("k", {"state": "shown", "session_ref": "far@alpha", "links": [{"href": f"/graph/{note[:12]}"}]})]
    for ahead in (7200, 7300, 7600):
        later(ahead)
        runtime.review_new_documents("autonomy")
    assert [ref for ref, _text in wired.told] == ["far@alpha"]


def test_the_first_time_it_goes_on_from_the_newest_reading(wired, later):
    later(20 * 3600)
    runtime.review_new_documents("autonomy")
    assert not wired.asked                              # nothing was ever read, and this note is old
    from tools.dashboard.dao import dashboard_db
    dashboard_db.get_conn().execute("DELETE FROM librarian_positions")
    wired.svc.store.write("autonomy", "another", {"text": "x", "state": "read", "at": time.time() - 60, "findings": []})
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 1


def test_a_document_that_changes_is_looked_at_again_when_its_time_has_come(wired, later, monkeypatch):
    monkeypatch.setattr(dr, "PACE", PACE)
    reads = []
    real = wired.svc.review
    monkeypatch.setattr(wired.svc, "review", lambda org, note: reads.append(note) or real(org, note))
    runtime.review_new_documents("autonomy")
    runtime.review_new_documents("autonomy")
    assert len(reads) == 1 and not wired.asked          # not on every pass
    later(dr.PACE.quiet_s + 5)
    wired.now += PACE.quiet_s + 5
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 1


@pytest.fixture
def later(monkeypatch):
    """Moves the dashboard's clock."""
    ahead, real = [0], time.time
    monkeypatch.setattr(runtime, "time", SimpleNamespace(time=lambda: real() + ahead[0]))
    return lambda seconds: ahead.__setitem__(0, seconds)


def test_what_another_machine_left_unread_is_read_here_and_told_there(wired, later):
    runtime.review_new_documents("autonomy")
    note = ops.create_note(TEXT, org="autonomy", session_id="far")["id"]
    runtime.review_new_documents("autonomy")
    later(240)
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 1                        # not yet: that machine may be at it
    later(360)
    runtime.review_new_documents("autonomy")
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 2
    assert wired.told[-1][0] == "far@alpha" and note[:12] in wired.told[-1][1]


def test_a_machine_that_does_not_review_is_not_waited_for(wired, monkeypatch):
    monkeypatch.setattr(runtime, "_session_by_uuid", lambda org, by: f"{by}@alpha" if by else "")
    monkeypatch.setattr(runtime, "_here", lambda ref: "")
    wired.theirs = False
    note = ops.create_note(TEXT, org="autonomy", session_id="far")["id"]
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 2 and [n for _r, n in wired.told if note[:12] in n]
    wired.theirs, wired.awake = None, False                     # it can't be told: as if it did
    ops.create_note(TEXT, org="autonomy", session_id="far")
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 2
    wired.theirs = False                                        # and a list that waited goes out as soon as its writer works
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 3 and len(wired.told) == 2
    wired.awake = True
    runtime.review_new_documents("autonomy")
    assert len(wired.told) == 3


def test_a_machine_that_reviews_is_asked_once_a_day_and_another_soon_again(monkeypatch, later):
    from tools.dashboard import remote_api
    from tools.dashboard.plugins.summary import addresses
    asked, answer = [], [None]

    async def call_json(target, method, path, **kw):
        asked.append((target, path))
        if isinstance(answer[0], Exception):
            raise answer[0]
        return answer[0]
    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(runtime, "_run", lambda coro, timeout=0: asyncio.run(coro))
    monkeypatch.setattr(addresses, "at", lambda ref: (remote_api.FLEET, "pub"))
    monkeypatch.setattr(runtime, "_REVIEWS_THERE", {})
    there = lambda **kw: runtime._reviews_there("autonomy", "far@alpha", **kw)     # noqa: E731
    assert there(ask=False) is None and not asked
    day, minutes = runtime._ASKED_AGAIN_S + 1, runtime._SILENT_AGAIN_S + 1
    steps = [((None, None, {"refusal": "unreachable"}), None, minutes), (OSError("gone"), None, minutes), ((500, None, {}), None, minutes),
             ((None, None, {"refusal": remote_api.ROUTE_NOT_REMOTE}), False, minutes), ((404, None, {}), False, minutes),
             ((200, {"reviews": []}, {}), False, minutes), ((200, {"reviews": ["autonomy"]}, {}), True, day)]
    now = 0
    for n, (got, known, again) in enumerate(steps, 1):
        answer[0] = got
        assert there() is known and there() is known and there(ask=False) is known and len(asked) == n
        now += again
        later(now)
    assert asked[0] == ((remote_api.FLEET, "pub"), "/api/summary/documents/local")


@pytest.mark.parametrize("who,status", [(OPERATOR, 200), (SESSION, 403)])
def test_what_a_machine_says_of_its_reviews(monkeypatch, who, status):
    c, _e = client(who, monkeypatch)
    monkeypatch.setattr(runtime, "orgs_now", lambda: SimpleNamespace(unattended=("autonomy", "anchore")))
    monkeypatch.setattr(runtime, "document_review_on", lambda org: org == "autonomy")
    r = c.get("/api/summary/documents/local")
    assert r.status_code == status and (status != 200 or r.json() == {"reviews": ["autonomy"]})


def test_what_the_other_machine_has_read_is_not_read_again(wired, later):
    runtime.review_new_documents("autonomy")
    note = ops.create_note(TEXT, org="autonomy", session_id="far")["id"]
    assert wired.svc.review("autonomy", note) == "told"         # there; its row came with the sync
    later(360)
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == len(wired.told) == 2


def test_a_reading_that_failed_is_tried_again_also_when_the_note_is_older(wired, later, monkeypatch):
    wired.bad = RuntimeError("no claude")
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 1
    monkeypatch.setattr(dr, "LATELY_S", 60)
    monkeypatch.setattr(runtime, "_REVIEWED_TO", {})        # the dashboard was started anew
    wired.bad = [EMPTY]
    later(7200)
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 1
    wired.now += dr.RETRY_S
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 2 and wired.told


def test_an_old_note_linked_on_a_card_of_another_machine_is_read_here(wired, later, monkeypatch):
    note = ops.create_note(TEXT, org="autonomy", session_id="far")["id"]
    monkeypatch.setattr(dr, "LATELY_S", 60)
    later(7200)
    runtime.review_new_documents("autonomy")
    assert not wired.asked
    monkeypatch.setattr(runtime, "_here", lambda ref: "")
    wired.cards = [("k", {"state": "shown", "session_ref": "far@alpha", "links": [{"href": f"/graph/{note[:12]}"}]})]
    runtime.review_new_documents("autonomy")
    assert not wired.asked                              # that machine sees the card in the same second
    later(7200 + 360)
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 1 and wired.told[0][0] == "far@alpha"


def test_a_failed_reading_of_another_machines_note_is_first_its_own_to_repeat(wired, later):
    runtime.review_new_documents("autonomy")
    note = ops.create_note(TEXT, org="autonomy", session_id="far")["id"]
    wired.now, wired.bad = time.time(), RuntimeError("no claude")
    assert wired.svc.review("autonomy", note) == "failed"       # there
    wired.bad = [EMPTY]
    for ahead, read in ((0, 2), (dr.RETRY_S + 60, 2), (dr.RETRY_S + 360, 3)):
        later(ahead)
        wired.now = time.time() + ahead
        runtime.review_new_documents("autonomy")
        assert len(wired.asked) == read


@pytest.mark.parametrize("ended", [False, True])
def test_it_is_noted_once_when_a_card_shows_a_text_nobody_corrects(wired, monkeypatch, ended):
    monkeypatch.setattr(runtime, "_here", lambda ref: "writer")
    monkeypatch.setattr(runtime, "_ended_here", lambda ref: ended)
    wired.awake = False
    runtime.review_new_documents("autonomy")
    row = lambda: wired.svc.store.get("autonomy", wired.note)      # noqa: E731
    assert not row()["on_card"]
    wired.cards = [("k", {"state": "shown", "session_ref": "asker@alpha", "links": [{"href": f"/graph/{wired.note}"}]})]
    runtime.review_new_documents("autonomy")
    runtime.review_new_documents("autonomy")
    assert [c["why"] for c in row()["on_card"]] == ["ended" if ended else "rests"]
    wired.write(TEXT + "\nThis is what matters. The list has two more lines. They are new as well.\n")
    wired.bad = ["This is what matters."]
    runtime.review_new_documents("autonomy")
    assert len(row()["on_card"]) == 2                   # another text, and the first is still counted


@pytest.mark.parametrize("here", [True, False])
def test_a_list_that_waited_goes_out_once_its_writer_is_at_work(wired, later, monkeypatch, here):
    monkeypatch.setattr(runtime, "_here", lambda ref: "writer" if here else "")
    wired.awake = False
    runtime.review_new_documents("autonomy")
    assert len(wired.asked) == 1 and not wired.told
    wired.awake = True
    runtime.review_new_documents("autonomy")
    assert len(wired.told) == here                      # on another machine it is that one's turn first
    later(360)
    runtime.review_new_documents("autonomy")
    runtime.review_new_documents("autonomy")
    assert len(wired.told) == 1


def test_an_old_note_is_left_alone_until_it_is_opened(wired, monkeypatch):
    monkeypatch.setattr(dr, "LATELY_S", -60)
    runtime.review_new_documents("autonomy")
    assert not wired.asked
    docs = service(lambda *a: True)
    docs.reviewed = runtime._reviewed
    assert docs.view("autonomy", wired.note, lambda ref: "")["review"] == "checking"
    assert len(wired.asked) == 1
    wired.now += dr.MENDING_S                           # the writer's hour is over, and sentences are open
    assert docs.view("autonomy", wired.note, lambda ref: "")["review"] == ""
    assert len(wired.asked) == 1


def test_a_text_just_written_elsewhere_is_left_to_that_machine(wired, monkeypatch):
    note = ops.create_note(TEXT, org="autonomy", session_id="far")["id"]
    document = ops.note_document(note, org="autonomy")
    began = []
    monkeypatch.setattr(runtime, "review_soon", lambda org, n: began.append(n))
    assert runtime._reviewed("autonomy", document) == "checking" and not began
    monkeypatch.setattr(runtime, "_LEFT_TO_THEIRS_S", -5)
    assert runtime._reviewed("autonomy", document) == "checking" and began == [note]


def test_switched_off_or_broken_the_document_opens_without_a_mark(wired, monkeypatch):
    document = ops.note_document(wired.note, org="autonomy")
    wired.on = False
    assert runtime._reviewed("autonomy", document) == ""
    monkeypatch.setattr(wired.svc, "mark", lambda *a: 1 / 0)
    assert runtime._reviewed("autonomy", document) == ""


def test_it_runs_where_unattended_work_may_and_unless_switched_off(monkeypatch):
    config = {}
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(librarian, "service", lambda: SimpleNamespace(store=SimpleNamespace(config=lambda: config)))
    monkeypatch.setattr(runtime, "orgs_now", lambda: SimpleNamespace(unattended=("autonomy",)))
    assert runtime.document_review_on("autonomy") and not runtime.document_review_on("anchore")
    config["document_review"] = False
    assert not runtime.document_review_on("autonomy")


@pytest.fixture
def machines(room, tmp_path, monkeypatch):
    """What a real note, a real session row and a real transcript hold: the
    note names its session by a UUID, never by its name."""
    from tools.dashboard.dao import dashboard_db
    before = dashboard_db._active_path if dashboard_db._ready else None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    dashboard_db.insert_session("auto-1-here", "container", "/w", session_uuid=OLD)
    dashboard_db.update_jsonl_link("auto-1-here", NEW, str(tmp_path / f"{NEW}.jsonl"))
    source = ops.insert_eager_session_source(org="autonomy", file_path=f"/x/{FAR}.jsonl", session_uuid=FAR, container_name="auto-2-far")
    room.far = {"graph_source_id": source["id"], "last_activity": time.time() - 60}
    room.rows = {f"auto-1-here@{runtime.machine_label()}": {"last_activity": time.time() - 60}, "auto-2-far@beta": room.far}
    monkeypatch.setattr(runtime, "_sessions_everywhere", lambda: room.rows)
    monkeypatch.setattr(runtime, "_DOCUMENTS", service(lambda *a: True))
    yield room
    dashboard_db.init_db(before)


OLD, NEW, FAR = "0a1b2c3d-0000-4000-8000-000000000001", "0a1b2c3d-0000-4000-8000-000000000002", "0a1b2c3d-0000-4000-8000-000000000003"


@pytest.mark.parametrize("uuid,ref", [(OLD, "auto-1-here@{}"), (NEW, "auto-1-here@{}"), (FAR, "auto-2-far@beta"), ("0a1b2c3d-0000-4000-8000-00000000000f", "")])
def test_the_writer_is_found_by_the_uuid_a_note_holds(machines, uuid, ref):
    note = ops.create_note(TEXT, org="autonomy", session_id=uuid)["id"]
    assert runtime._document_writer("autonomy", runtime._document_to_review("autonomy", note)) == ref.format(runtime.machine_label())


def test_the_writer_on_another_machine_is_found_by_name_when_its_row_has_no_transcript(machines):
    machines.far.pop("graph_source_id")
    assert runtime._session_by_uuid("autonomy", FAR) == "auto-2-far@beta"


@pytest.mark.parametrize("uuid,here", [(NEW, True), (FAR, False)])
def test_from_a_real_note_to_the_list_at_its_writer(machines, monkeypatch, uuid, here):
    """Everything as the dashboard wires it, but the model and the message."""
    told = []
    monkeypatch.setattr(runtime, "_DOCUMENT_REVIEWS", None)
    monkeypatch.setattr(runtime, "MOCK", True)          # the store in memory
    monkeypatch.setattr(runtime, "document_review_on", lambda org: True)
    monkeypatch.setattr(runtime, "_here", lambda ref: ref.partition("@")[0] if ref.endswith(runtime.machine_label()) else "")
    monkeypatch.setattr(runtime, "_ended_here", lambda ref: False)
    monkeypatch.setattr(runtime, "_ask_document_reader", lambda org, primer, texts: [
        '{"changed": []}' if primer == dr.CHECK else '{"verdicts": [{"n": 0, "fine": false}]}' if primer == dr.SURE else reply(EMPTY) for _ in texts])
    monkeypatch.setattr(runtime, "notify", lambda ref, text: told.append((ref, text)) or True)
    from agents import use_gate
    monkeypatch.setattr(use_gate, "admit", lambda *a, **kw: SimpleNamespace(allowed=True, reason=""))
    note = ops.create_note(TEXT, org="autonomy", session_id=uuid)["id"]
    assert runtime.document_reviews().review("autonomy", note) == "told"
    ref, text = told[0]
    assert ref == (f"auto-1-here@{runtime.machine_label()}" if here else "auto-2-far@beta") and EMPTY in text
    assert ("graph document stays" in text) == here and ("Leave a sentence that has to stay." in text) == (not here)


def test_a_session_quiet_for_long_is_not_at_work(monkeypatch):
    rows = {"a@x": {"last_activity": time.time() - 60}, "b@x": {"last_activity": time.time() - 7200}}
    monkeypatch.setattr(runtime, "_sessions_everywhere", lambda: rows)
    monkeypatch.setattr(runtime, "_ended_here", lambda ref: False)
    assert [runtime._session_at_work(r) for r in ("a@x", "b@x", "c@x")] == [True, False, False]


def test_a_session_reads_the_list_and_leaves_a_sentence(room, monkeypatch, capsys):
    from tools.dashboard.plugins.summary.entrypoints import cli
    c, _e = client(SESSION, monkeypatch)
    monkeypatch.setattr(api, "_caller_session", lambda request: ("writer", "autonomy"))
    monkeypatch.setattr(runtime, "_DOCUMENT_REVIEWS", room.svc)
    room.review()

    def call(method, path, body=None):
        r = c.request(method, path, json=body)
        assert r.status_code == 200, r.text
        return r.json()
    monkeypatch.setattr(cli, "_api", lambda: call)
    cli.cmd_document(SimpleNamespace(document_verb="review", note=room.note[:12]))
    assert EMPTY in (out := capsys.readouterr().out) and "open: 2" in out
    cli.cmd_document(SimpleNamespace(document_verb="stays", note=room.note, number=1, why="It is a quotation."))
    assert "still open: 1" in capsys.readouterr().out
    assert c.get("/api/summary/document/nosuchnote/review").status_code == 404
    assert c.post(f"/api/summary/document/{room.note}/stays", json=[]).status_code == 404


@pytest.mark.parametrize("caller,status", [("personal", 200), ("anchore", 404)])
def test_a_note_that_was_moved_is_found_from_the_operators_terminal_and_from_no_other_organization(room, monkeypatch, caller, status):
    """In the store it left stays a row without text: `stays` ended in an error there."""
    c, _e = client(SESSION, monkeypatch)
    monkeypatch.setattr(api, "_caller_session", lambda request: ("host-1", caller))
    monkeypatch.setattr(runtime, "_DOCUMENT_REVIEWS", room.svc)
    monkeypatch.setattr(runtime, "note_orgs", lambda note, named="": ["anchore", "autonomy"])
    real = ops.note_document

    def document(note, org=None):
        if org == "personal":
            raise LookupError(f"note has no text: {note}")
        return real(note, org=org)
    monkeypatch.setattr(ops, "note_document", document)
    room.review()
    assert c.get(f"/api/summary/document/{room.note}/review").status_code == status
    assert c.post(f"/api/summary/document/{room.note}/stays", json={"number": 1, "why": "a title"}).status_code == status


def test_the_operators_cookie_does_not_answer_for_a_session(room, monkeypatch):
    c, _e = client(OPERATOR, monkeypatch)
    assert c.post(f"/api/summary/document/{room.note}/stays", json={"number": 1, "why": "x"}).status_code in (401, 403)
