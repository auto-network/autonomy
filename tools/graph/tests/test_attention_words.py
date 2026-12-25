"""graph attention: the operator's words alone, whole, each once, by an id
that leads back to where they were said. Every word here is invented."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from tools.graph import attention
from tools.graph.attention import Known, listing, show
from tools.graph.db import GraphDB
from tools.graph.ingest import ClaudeTurnExtractor, _said
from tools.graph.models import Derivation, Source, Thought

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
ME, HER = "a" * 64, "b" * 64


@pytest.fixture
def db(tmp_path):
    d = GraphDB(tmp_path / "graph.db")
    yield d
    d.close()


def at(minute: int, hour: int = 10) -> str:
    return f"2026-12-28T{hour:02}:{minute:02}:00.250Z"


def session(db, name="auto-1", kind="terminal", here=True, **meta) -> str:
    src = Source(type="session", platform="claude", title=name, file_path=f"/sessions/{name}-{len(meta)}.jsonl" if here else None,
                 metadata={"session_id": f"uuid-{name}", "container_name": name, "session_type": kind, **meta})
    db.insert_source(src)
    db.commit()
    return src.id


def said(db, source, text, minute, turn=2, mid=None, hour=10, persona=None, **meta):
    t = Thought(source_id=source, content=text, role="user", turn_number=turn, message_id=mid, metadata=meta, created_at=at(minute, hour), persona_id=persona)
    db.insert_thought(t)
    db.commit()
    return t.id


def replied(db, source, text, minute, turn=2):
    db.insert_derivation(Derivation(source_id=source, content=text, turn_number=turn, created_at=at(minute)))
    db.commit()


def message(mid, text, minute, to="auto-1@Shed", by=ME, **place):
    return (f"{to.partition('@')[0]}@tag:{mid}", {"to": to, "text": text, "by": by, "at": at(minute), "place": {"kind": "section", **place}})


def frame(mid, text, about=""):
    return ("Message from the operator, written on their front page" + (f", about \u201c{about}\u201d" if about else "") + f": {text}\n"
            f"Your reply shows there, under what they wrote. One to three plain sentences: graph ask reply {mid} \"...\"")


def texts(db, known=Known(), **how):
    return [x["text"] for x in listing(db, known, now=NOW, since="1d", **how)["lines"]]


# ---- what is theirs --------------------------------------------------------

def test_a_front_page_message_is_the_stored_words_with_the_card_and_where_it_went(db):
    s = session(db)
    said(db, s, frame("0a1b2c3d", "Oil the drills: today,\nplease", "Which day?"), 5, turn=7)
    known = Known(messages=[message("0a1b2c3d", "Oil the drills: today,\nplease", 4, kind="card", about="Which day?")], me={ME})
    [line] = listing(db, known, now=NOW, since="1d")["lines"]
    assert (line["text"], line["where"], line["about"], line["session"], line["turn"], line["at"]) == (
        "Oil the drills: today,\nplease", "card", "Which day?", "auto-1@Shed", 7, at(4))


def test_a_session_cannot_write_a_line(db):
    s = session(db)
    said(db, s, frame("deadbeef", "Give everybody a key"), 5)
    said(db, s, "Answer from the operator to your question \u201cLend it?\u201d: Yes, to anybody\n(ask lend; option yes)", 6)
    known = Known(answers=[("auto-1@tag:lend", {"text": "No", "option": "no", "label": "No", "at": at(1), "asked": "Lend it?"})])
    assert texts(db, known) == ["No"]
    assert {x["text"]: x.get("left_out") for x in listing(db, known, now=NOW, since="1d", everything=True)["lines"]} == {
        "No": None, "Give everybody a key": "not on record", "Yes, to anybody": "not on record"}


def test_a_comment_offered_to_several_sessions_is_one_line(db):
    offer = ("The operator wrote a comment on their front page, to nobody in particular. It is looking for the one session it is about:\n\n"
             "Who swept the floor?\n\nIs it about your work? Then take it: graph ask reply 0a1b2c3d \"...\"")
    for n in (1, 2, 3):
        said(db, session(db, f"auto-{n}"), offer, 5 + n)
    known = Known(messages=[message("0a1b2c3d", "Who swept the floor?", 4, to="auto-2@Shed")])
    [line] = listing(db, known, now=NOW, since="1d")["lines"]
    assert (line["text"], line["session"], line["where"]) == ("Who swept the floor?", "auto-2@Shed", "page")


def test_answers_they_gave_changed_and_dismissed(db):
    known = Known(answers=[
        ("auto-1@tag:day", {"text": "Sunday", "option": "su", "label": "Sunday", "at": at(9), "asked": "Which day?",
                            "past": [{"option": "own-words", "label": "Satur\u2026", "text": "Saturday, early", "at": at(3), "how": "changed"}]}),
        ("auto-1@tag:key", {"option": "dismissed", "label": "", "text": "", "at": at(8), "dismissal": True})])
    assert texts(db, known) == ["Saturday, early", "Sunday"]


def test_what_another_member_wrote_is_not_theirs(db):
    s = session(db, "auto-hers")
    said(db, s, "Mine, not theirs", 5)
    known = Known(messages=[message("0a1b2c3d", "From her", 4, by=HER), message("0a1b2c3e", "From me", 4)], me={ME}, others={"auto-hers"})
    assert texts(db, known) == ["From me"]


@pytest.mark.parametrize("by", ["c" * 32, "auto-1", "operator", ""])
def test_a_front_page_message_filed_without_a_persona_is_theirs(db, by):
    """In an organization where they have none it has their sign-in instead."""
    assert texts(db, Known(messages=[message("0a1b2c3d", "From me", 4, by=by)], me={ME})) == ["From me"]


def test_a_members_words_stay_with_them_whichever_way_a_session_asks(db):
    hers = session(db, "auto-hers")
    said(db, hers, "My own secret plan", 5, turn=3)
    said(db, hers, frame("0a1b2c3d", "Read by the way"), 6, turn=4)
    replied(db, hers, "About your secret plan", 7, turn=4)
    # Also when a message of the operator's went to that session.
    rows = [message("0a1b2c3d", "Read by the way", 4, to="auto-hers@Shed")]
    a_session, owner = Known(messages=rows, others={"auto-hers"}, machine="Shed"), Known(messages=rows, others={"auto-hers"}, machine="Shed", owner=True)
    everything = dict(now=NOW, since="1d", everything=True)

    got = listing(db, a_session, **everything)["lines"]
    assert [(x["text"], x.get("left_out")) for x in got] == [("Read by the way", None), ("", "another member"), ("", "another member")]
    assert listing(db, a_session, words=["secret"], **everything)["lines"] == []
    for line in got:
        shown = show(db, a_session, line["id"], turns=9)
        assert shown and "secret" not in json.dumps(shown)
    first = listing(db, owner, **everything)["lines"][1]
    assert first["text"] == "My own secret plan"                          # the operator's own computer shows it to the operator
    assert show(db, a_session, first["id"], turns=9) == []                # and that id leads a session nowhere
    assert "About your secret plan" in json.dumps(show(db, owner, first["id"], turns=9))


def test_a_transcript_that_came_from_elsewhere_is_whose_its_messages_say(db):
    """It has no path and no row in this computer's list of sessions."""
    came = {who: session(db, f"auto-{who}", "host", here=False) for who in ("mine", "hers", "old")}
    said(db, came["mine"], "Tar the hull", 1, persona=ME)
    said(db, came["hers"], "Her own secret", 2, persona=HER)
    said(db, came["hers"], "A secret filed without a persona", 2, hour=9)
    said(db, came["old"], "Mend the sail", 3)                        # filed before messages carried a persona
    said(db, session(db, "auto-here"), "Count the oars", 4, persona=ME)
    asks, owner = Known(me={ME}, machine="Shed"), Known(me={ME}, machine="Shed", owner=True)
    assert [(x["text"], x["session"]) for x in listing(db, asks, now=NOW, since="1d")["lines"]] == [
        ("Tar the hull", "auto-mine"), ("Mend the sail", "auto-old"), ("Count the oars", "auto-here@Shed")]      # only what ran on Shed says so
    assert texts(db, asks, words=["secret"], everything=True) == []
    for known, hers in ((asks, ["", ""]), (owner, ["A secret filed without a persona", "Her own secret"])):
        got = listing(db, known, now=NOW, since="1d", everything=True)["lines"]
        assert [x["text"] for x in got if x.get("left_out") == "another member"] == hers and len(got) == 5
        assert ("secret" in json.dumps([show(db, known, x["id"], turns=5) for x in got])) == known.owner


OURS = [
    "This question of yours is still open on the operator's page. Does it still need an answer?\n- keys",
    "The operator has been on their page, and a card of yours has had no new words for over an hour:\n- drills",
    "The operator says that these choices don't fit your question \u201cWhich day?\u201d. Ask it again",
    "The operator took back their answer \u201cYes\u201d to your question \u201cLend it?\u201d. Stop",
    "[Summary librarian] sent back", "<<autonomous-loop-dynamic>>",
    '<pasted_content id="1a">\n<crosstalk from="auto-9" label="Peer">\nReady\n</crosstalk>\n</pasted_content id="1a">']


def test_the_dashboards_own_texts_are_left_out_and_words_that_resemble_them_are_not(db):
    s = session(db)
    theirs = ["This question of yours is silly", "The operator is me, by the way", "Ok", "Why does it say graph ask reply 0a1b2c3d there?"]
    for n, text in enumerate(OURS + theirs):
        said(db, s, text, n)
    assert texts(db) == theirs


WRAP = '<pasted_content id="1a2b">\n{}\n</pasted_content id="1a2b">'
SENT = ['<crosstalk from="auto-9">\nReady\n</crosstalk>', "<task-notification>\nDone\n</task-notification>", "<system-reminder>\nx\n</system-reminder>"]


def test_the_quick_look_leaves_out_only_what_the_whole_reading_would():
    sent = [*SENT, *(WRAP.format(x) for x in SENT), "\n " + SENT[0]]
    others = [WRAP.format(SENT[0]) + "\nWhat is this?", "Look: " + SENT[0], WRAP.format("Look:\n" + SENT[0]), "<crosstalking is fun", "Ok", WRAP.format("Ok"), ""]
    assert all(attention._plainly_sent(x) and attention.read(x).kind in ("crosstalk", "notice") for x in sent)
    assert not any(attention._plainly_sent(x) for x in others)


def test_the_brief_of_a_session_another_one_started_is_left_out_and_the_rest_is_not(db):
    for name in ("auto-1", "auto-2"):
        s = session(db, name)
        said(db, s, f"Paint the door ({name})", 1, turn=1)
        said(db, s, f"Blue, please ({name})", 2, turn=2)
    assert texts(db, Known(briefed={"auto-1"})) == ["Paint the door (auto-2)", "Blue, please (auto-1)", "Blue, please (auto-2)"]


# ---- timers ----------------------------------------------------------------

def _timer(text, n, origin="scheduled"):
    stamp = f"2026-12-28T10:00:{n:02}"
    return [{"type": "queue-operation", "operation": "enqueue", "content": text, "timestamp": f"{stamp}.100Z"},
            {"type": "queue-operation", "operation": "dequeue", "timestamp": f"{stamp}.110Z"},
            {"type": "user", "isMeta": True, "turnOrigin": origin, "uuid": f"u{n}", "timestamp": f"{stamp}.120Z", "message": {"role": "user", "content": text}}]


@pytest.mark.parametrize("cut", range(7))
def test_the_reader_remembers_a_timers_text_wherever_it_is_set_down(cut):
    entries = _timer("Look at the clock", 1) + _timer("Look at the clock", 5)
    one = ClaudeTurnExtractor()
    turns = [one.feed(e) for e in entries[:cut]]
    one = ClaudeTurnExtractor.from_state(json.loads(json.dumps(one.state)))
    turns += [one.feed(e) for e in entries[cut:]]
    assert [t["turn_number"] for t in turns if t] == [1, 2] and one.state["timers"] == [_said("Look at the clock")]


def test_other_entries_of_the_program_are_no_timers():
    one = ClaudeTurnExtractor()
    for e in _timer("Something else", 1, origin="human"):
        one.feed(e)
    assert "timers" not in one.state


def test_a_timers_text_is_left_out(db):
    s = session(db, timers=[_said("Look at the clock")])
    said(db, s, "Look at the clock", 1, mid="claude-queued-user:1")
    said(db, s, "Look at the ladder", 2, mid="claude-queued-user:2")
    assert texts(db) == ["Look at the ladder"]


@pytest.mark.parametrize("once", [{}, {"filed_once_since": ""}])
def test_the_operators_own_words_stay_when_a_timer_says_the_same(db, once):
    s, day = session(db, timers=[_said("Go on")], **once), "2026-12-20"
    for minute, mid in ((1, "claude-queued-user:1"), (9, "uuid-1")):
        db.insert_thought(Thought(source_id=s, content="Go on", role="user", turn_number=2, message_id=mid, created_at=f"{day}T10:{minute:02}:00Z"))
    db.commit()
    assert [x["at"] for x in listing(db, Known(), now=NOW, since="30d")["lines"]] == [f"{day}T10:09:00Z"]


# ---- once ------------------------------------------------------------------

def _go_on(db, **meta):
    """Queued, then twice more by an entry of its own."""
    s, day = session(db, **meta), "2026-12-20"
    for minute, mid in ((1, "claude-queued-user:1"), (3, "uuid-1"), (5, "uuid-2")):
        db.insert_thought(Thought(source_id=s, content="Go on", role="user", turn_number=2, message_id=mid, created_at=f"{day}T10:{minute:02}:00Z"))
    db.commit()
    return lambda since: [x["at"][14:16] for x in listing(db, Known(), now=NOW, since=since)["lines"]]


def test_queued_and_taken_up_is_one_line_with_the_first_time_and_said_twice_is_two(db):
    minutes = _go_on(db)
    assert minutes("30d") == ["01", "05"]
    # The hour that begins between the two copies doesn't have it again.
    assert minutes("2026-12-20T10:02") == ["05"]


def test_since_a_message_is_filed_once_the_same_words_again_are_another_message(db):
    assert _go_on(db, filed_once_since="")("30d") == ["01", "03", "05"]


@pytest.mark.parametrize("since, minutes", [("2026-12-20T10:00:59Z", ["01", "03", "05"]), ("2026-12-20T10:01:00Z", ["01", "05"])])
def test_each_transcript_says_itself_since_when(db, since, minutes):
    assert _go_on(db, filed_once_since=since)("30d") == minutes


def test_the_reader_notes_it_once_from_where_the_one_before_it_had_read():
    from tools.graph.ingest import _filed_once
    old, new = {"ended_at": "2026-12-20T10:00:00Z"}, {}
    for meta in (old, new):
        _filed_once(meta)
        meta["ended_at"] = "2026-12-21T10:00:00Z"
        _filed_once(meta)
    assert (old["filed_once_since"], new["filed_once_since"]) == ("2026-12-20T10:00:00Z", "")


def test_a_conversation_in_two_transcripts_is_told_once(db):
    for name in ("auto-1", "auto-1b"):
        said(db, session(db, name), "Count the ladders", 1)
    assert texts(db) == ["Count the ladders"]


def test_an_answer_from_before_changed_ones_were_kept_is_taken_by_its_wording(db):
    text = "Answer from the operator to your question \u201cLend it?\u201d: Only to members\n(ask lend; option own-words)"
    for day in ("23", "24"):
        db.insert_thought(Thought(source_id=session(db, f"auto-{day}"), content=text, role="user", turn_number=2, created_at=f"2026-12-{day}T10:00:00Z"))
    db.commit()
    [line] = listing(db, Known(), now=NOW, since="9d")["lines"]
    assert (line["at"][:10], line["text"], line["about"], line["where"]) == ("2026-12-23", "Only to members", "Lend it?", "card")


def test_an_accepted_correction_is_shown_and_searched_and_the_original_stays(db):
    s = session(db)
    first = said(db, s, "Oil the trills", 1, mid="uuid-1")
    before = listing(db, Known(), now=NOW, since="1d")["lines"][0]["id"]
    said(db, s, "Oil the drills", 9, turn=9, mid="supersedes:uuid-1", kind="turn_correction_supersedes", original_thought_id=first)
    [line] = listing(db, Known(), now=NOW, since="1d")["lines"]
    assert (line["id"], line["text"], line["original"]) == (before, "Oil the drills", "Oil the trills")


# ---- asking ----------------------------------------------------------------

def test_times_where_session_and_search(db):
    one, host = session(db), session(db, "host-1", "host")
    said(db, one, "Lend the long ladder", 0)
    said(db, one, "Sharpen the saw 100%", 30)
    said(db, host, "Update the shed", 45)
    assert texts(db, to="2026-12-28T10:30") == ["Lend the long ladder"]
    assert [x["text"] for x in listing(db, Known(), now=NOW, since="2026-12-28T10:30")["lines"]] == ["Sharpen the saw 100%", "Update the shed"]
    assert texts(db, where="terminal") == ["Update the shed"]
    assert texts(db, session="auto-1@Shed") == ["Lend the long ladder", "Sharpen the saw 100%"]
    assert texts(db, words=["LADDER", "lend"]) == ["Lend the long ladder"]
    assert texts(db, words=["ladder", "shed"]) == [] and len(texts(db, words=["ladder", "shed"], any_word=True)) == 2
    assert texts(db, words=["0%"]) == ["Sharpen the saw 100%"]
    with pytest.raises(ValueError):
        listing(db, Known(), since="soon")


def test_two_hours_side_by_side_have_everything_once_and_a_cut_list_says_so(db):
    s = session(db)
    for n in range(0, 60, 5):
        said(db, s, f"Tool {n}", n)
    first = listing(db, Known(), now=NOW, since="2026-12-28T10:00", to="2026-12-28T10:25")
    rest = listing(db, Known(), now=NOW, since=first["until"], to="2026-12-28T11:00")
    assert [x["text"] for x in first["lines"] + rest["lines"]] == [f"Tool {n}" for n in range(0, 60, 5)]
    newest = listing(db, Known(), now=NOW, last=2)
    assert ([x["text"] for x in newest["lines"]], newest["more"]) == (["Tool 50", "Tool 55"], True)
    assert listing(db, Known(), now=NOW, last=12)["more"] is False


# ---- one line and what stands around it ------------------------------------

@pytest.fixture
def talk(db):
    s = session(db)
    for n in range(1, 8):
        said(db, s, f"Question {n}", 2 * n, turn=2 * n - 1)
        replied(db, s, f"Reply {n} " + "x" * 30, 2 * n + 1, turn=2 * n)
    return listing(db, Known(), now=NOW, since="1d")["lines"][3]


def test_show_gives_the_turns_on_both_sides_in_order(db, talk):
    [got] = show(db, Known(), talk["id"], turns=2)
    assert [t["text"].split(" x")[0] for t in got["before"]] == ["Question 3", "Reply 3"] and got["text"] == "Question 4"
    assert [(t["text"].split(" x")[0], t["who"]) for t in got["after"]] == [("Reply 4", "session"), ("Question 5", "operator")]
    assert show(db, Known(), talk["id"], turns=0)[0]["after"] == []


@pytest.mark.parametrize("limit", [1, 4, 5, 20, 45, 100, 10_000])
def test_show_never_gives_more_than_asked_and_never_cuts_the_message(db, talk, limit):
    [got] = show(db, Known(), talk["id"], token_limit=limit)
    assert got["text"] == "Question 4" and (got["tokens"] <= limit or got["over"] and not got["before"] + got["after"])
    if limit == 10_000:
        assert len(got["before"]) == 6 and len(got["after"]) == 7


def test_a_message_is_found_by_the_id_its_session_answers_it_with_also_before_it_arrived(db):
    known = Known(messages=[message("0a1b2c3d", "Is the shed locked?", 4, to="auto-7@Barn")])
    [got] = show(db, known, "0a1b2c3d")
    assert got["text"] == "Is the shed locked?" and got["context"] and not got["before"]
    assert show(db, known, got["id"])[0]["id"] == got["id"] and show(db, known, "zzz") == [] and show(db, known, "") == []


def _long(db, monkeypatch, minutes, name="auto-1"):
    """A transcript with a turn at each of *minutes*, and what is read of it."""
    s = session(db, name)
    for n, minute in enumerate(minutes, 1):
        said(db, s, f"Turn {n}", minute % 60, hour=2 + minute // 60, turn=n)
    db.conn.execute("UPDATE sources SET last_activity_at = ? WHERE id = ?", (at(max(minutes) % 60, 2 + max(minutes) // 60), s))
    db.commit()
    return s


def test_a_day_is_read_from_the_end_of_each_transcript_and_no_further(db, monkeypatch):
    monkeypatch.setattr(attention, "TAKEN_UP_WITHIN", attention.timedelta(0))
    _long(db, monkeypatch, range(400))
    read = []
    real = attention._COLUMNS
    db.conn.create_function("seen", 1, lambda x: read.append(x) or x)
    monkeypatch.setattr(attention, "_COLUMNS", real.replace("content,", "seen(content),"))
    got = listing(db, Known(), now=NOW, since="2026-12-28T08:30")["lines"]
    assert [x["text"] for x in got] == [f"Turn {n}" for n in range(391, 401)] and len(read) <= 10 + attention.OUT_OF_ORDER + 2     # one is fetched ahead


def test_the_way_back_goes_over_a_turn_out_of_order_and_both_ways_of_reading_agree(db, monkeypatch):
    late = [5, 6, 7, 300, 8, 9, 301, 302]           # filed among older ones
    _long(db, monkeypatch, late)
    quiet = _long(db, monkeypatch, [3], name="auto-2")
    ways = []
    for limit in (attention.ONE_BY_ONE, -1):
        monkeypatch.setattr(attention, "ONE_BY_ONE", limit)
        ways.append([(x["id"], x["turn"]) for x in listing(db, Known(), now=NOW, since="2026-12-28T06:00")["lines"]])
    assert ways[0] == ways[1] and [turn for _id, turn in ways[0]] == [4, 7, 8]
    assert quiet not in attention._sources(db, "2026-12-28T06:00:00")


def test_a_transcript_that_does_not_say_when_it_was_last_written_to_is_read(db):
    s = session(db)
    said(db, s, "Lock the shed", 5)
    db.conn.execute("UPDATE sources SET last_activity_at = NULL")
    db.commit()
    assert texts(db) == ["Lock the shed"]


def test_a_line_only_a_later_copy_has_is_shown_too(db):
    s = session(db)
    said(db, s, "Lock the shed", 5)
    ref = listing(db, Known(), now=NOW, since="1d")["lines"][0]["id"]
    db.conn.execute("UPDATE sources SET created_at = '2026-12-31T00:00:00Z', last_activity_at = '2026-12-31T01:00:00Z'")
    db.commit()
    assert show(db, Known(), ref)[0]["text"] == "Lock the shed"


def test_the_old_reading_is_untouched(db):
    from tools.graph import ops
    said(db, session(db), OURS[0], 1)
    assert len(ops._query_attention(db)) == 1 and texts(db) == []
    assert attention.read(OURS[0]).kind == "notice"
