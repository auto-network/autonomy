"""Suggested wording on a note: keep, put back, undo, and what can go wrong."""
import json
import sqlite3
import threading

import pytest

from tools.graph import note_suggestions as ns
from tools.graph import ops
from tools.graph.db import GraphDB
from tools.graph.tests.test_ops_writes import orgs_root  # noqa: F401 — the fixture

BODY = ("# Closing the workshop\n\nCheck the **kiln** before you leave. Lock both doors.\n\n"
        "Sweep the floor. Lock both doors.\n\nWrite 🔥 down what broke.\n")


@pytest.fixture
def note(orgs_root):  # noqa: F811
    GraphDB.create_org_db("personal", type_="personal").close()
    return ops.create_note(BODY)["id"]


def _raw(note):
    db = ops._open(None)
    try:
        return ops._note_body(db, note)
    finally:
        db.close()


def suggest(note, before, after, **kw):
    kw.setdefault("base_version", _raw(note)[1])
    return ops.suggest_wording(note, before, after, **kw)["id"]


def state(cid):
    return ops.get_comment(cid)["suggestion"]["state"]


def test_keep_writes_one_version_and_closes_the_discussion(note):
    said = ops.add_comment(note, "Make it warmer")["id"]
    cid = suggest(note, "Check the **kiln** before you leave.", "Is the **kiln** off?", content="Warmer")
    assert _raw(note) == (BODY, 1) and state(cid) == "waiting"
    r = ops.keep_suggestion(cid, integrate=[said])
    assert (r["changed"], r["new_version"]) == (True, 2)
    assert _raw(note) == (BODY.replace("Check the **kiln** before you leave.", "Is the **kiln** off?"), 2)
    assert r["comment"]["suggestion"]["kept_version"] == 2
    assert ops.get_comment(said)["integrated"] == 1 and ops.get_comment(cid)["integrated"] == 1


def test_keeping_twice_changes_nothing(note):
    cid = suggest(note, "Sweep the floor.", "Sweep up.")
    ops.keep_suggestion(cid)
    again = ops.keep_suggestion(cid)
    assert (again["changed"], again["new_version"], _raw(note)[1]) == (False, None, 2)


def test_put_back_leaves_the_note_alone_and_cannot_be_kept(note):
    cid = suggest(note, "Sweep the floor.", "Sweep up.")
    assert ops.put_back_suggestion(cid)["changed"] and not ops.put_back_suggestion(cid)["changed"]
    assert _raw(note) == (BODY, 1)
    with pytest.raises(ns.NoteConflict) as e:
        ops.keep_suggestion(cid)
    assert e.value.reason == "suggestion_state"


def test_undoing_the_first_of_three_keeps_the_other_two(note):
    ids = [suggest(note, a, b) for a, b in [
        ("Check the **kiln** before you leave.", "Is the kiln off?"), ("Sweep the floor.", "Sweep up."),
        ("Write 🔥 down what broke.", "Note what broke.")]]
    for cid in ids:
        ops.keep_suggestion(cid)
    r = ops.undo_suggestion(ids[0])
    assert r["new_version"] == 5 and state(ids[0]) == "put_back"
    assert _raw(note)[0] == BODY.replace("Sweep the floor.", "Sweep up.").replace(
        "Write 🔥 down what broke.", "Note what broke.")


def test_a_repeated_sentence_needs_a_place_and_keeps_it(note):
    with pytest.raises(ValueError, match="more than once"):
        suggest(note, "Lock both doors.", "Lock up.")
    second = BODY.rindex("Lock both doors.")
    cid = suggest(note, "Lock both doors.", "Lock up.", start=second)
    ops.keep_suggestion(suggest(note, "Check the **kiln**", "Look at the big old **kiln** in the corner"))
    ops.keep_suggestion(cid)
    text = _raw(note)[0]
    assert text.index("Lock both doors.") < text.index("Sweep the floor. Lock up.")
    ops.undo_suggestion(cid)
    assert _raw(note)[0].count("Lock both doors.") == 2


def test_positions_count_like_a_browser(note):
    at = ns.units(BODY[:BODY.index("down what")])
    assert at == BODY.index("down what") + 1                # 🔥 is two units
    ops.keep_suggestion(suggest(note, "down what", "up what", start=at))
    assert "Write 🔥 up what broke." in _raw(note)[0]


def test_a_kept_deletion_can_be_undone(note):
    cid = suggest(note, "Sweep the floor. ", "")
    ops.keep_suggestion(cid)
    assert "Sweep" not in _raw(note)[0]
    ops.undo_suggestion(cid)
    assert _raw(note)[0] == BODY


def test_a_changed_passage_is_reported_and_not_overwritten(note):
    cid = suggest(note, "Sweep the floor.", "Sweep up.")
    theirs = BODY.replace("Sweep the floor.", "Mop the floor.")
    ops.update_note(note, theirs)
    with pytest.raises(ns.NoteConflict) as e:
        ops.keep_suggestion(cid)
    assert (e.value.reason, e.value.facts) == ("passage_changed", {"current_version": 2})
    assert _raw(note) == (theirs, 2) and state(cid) == "waiting"


def test_a_newer_suggestion_replaces_the_waiting_one(note):
    first = suggest(note, "Sweep the floor.", "Sweep up.")
    second = suggest(note, "Sweep the floor.", "Sweep.", replaces=first)
    assert (state(first), state(second)) == ("replaced", "waiting")
    with pytest.raises(ns.NoteConflict):
        suggest(note, "Sweep the floor.", "Broom.", replaces=first)


def test_an_update_from_an_old_version_is_refused_whole(note):
    ops.update_note(note, "first", expected_version=1)
    with pytest.raises(ns.NoteConflict) as e:
        ops.update_note(note, "second", title="second", expected_version=1)
    assert e.value.facts == {"current_version": 2}
    assert _raw(note) == ("first", 2)
    ops.update_note(note, "third")                          # without it, as before
    assert _raw(note) == ("third", 3)


def test_two_writers_on_one_version_exactly_one_wins(note):
    gate, won, lost = threading.Barrier(2), [], []

    def write(text):
        gate.wait()
        try:
            won.append((text, ops.update_note(note, text, expected_version=1)["new_version"]))
        except ns.NoteConflict as e:
            lost.append(e.reason)
    threads = [threading.Thread(target=write, args=(t,)) for t in ("one", "two")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(won) == 1 and lost == ["stale_version"]
    assert _raw(note) == (won[0][0], 2)


def test_two_people_keeping_at_once_both_land(note):
    ids = [suggest(note, "Sweep the floor.", "Sweep up."), suggest(note, "Check the **kiln**", "Look at the **kiln**")]
    gate, errors = threading.Barrier(2), []

    def keep(cid):
        gate.wait()
        try:
            ops.keep_suggestion(cid)
        except Exception as e:  # noqa: BLE001 — reported below
            errors.append(e)
    threads = [threading.Thread(target=keep, args=(c,)) for c in ids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    text, version = _raw(note)
    assert version == 3 and "Sweep up." in text and "Look at the **kiln**" in text


def test_a_failure_in_the_transaction_leaves_nothing_behind(note):
    said = ops.add_comment(note, "discussion")["id"]

    def fail(_db, _version):
        raise RuntimeError("stop")
    with pytest.raises(RuntimeError):
        ops.update_note(note, "new", expected_version=1, integrate_comments=[said], before_commit=fail)
    assert _raw(note) == (BODY, 1) and ops.get_comment(said)["integrated"] == 0


def test_version_times_always_increase(note, orgs_root):  # noqa: F811
    cid = suggest(note, "Sweep the floor.", "Sweep up.")
    ops.keep_suggestion(cid)
    ops.undo_suggestion(cid)
    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    times = [r[0] for r in conn.execute(
        "SELECT created_at FROM note_versions WHERE source_id = ? ORDER BY version", (note,))]
    conn.close()
    assert len(times) == 3 and times == sorted(set(times))


@pytest.mark.parametrize("before, after, kw, message", [
    ("", "x", {}, "needs the wording"), ("Sweep the floor.", "Sweep the floor.", {}, "same as"),
    ("not there", "x", {}, "does not contain"), ("Sweep the floor.", "x", {"start": 3}, "at 3"),
    ("Sweep the floor.", "x" * 8193, {}, "at most"), ("Sweep the floor.", None, {}, "must be text"),
])
def test_bad_suggestions_are_refused_and_write_nothing(note, before, after, kw, message):
    with pytest.raises(ValueError, match=message):
        suggest(note, before, after, **kw)
    assert ops.read_source_full(note)["comments"] == []


def test_plain_and_anchored_comments_read_as_before(note):
    c = ops.get_comment(ops.add_comment(note, "plain")["id"])
    assert c["anchor"] is None and c["suggestion"] is None and "anchor_json" not in c
    with pytest.raises(LookupError):
        ops.keep_suggestion(c["id"])


def test_a_damaged_record_degrades_to_a_plain_comment(note, orgs_root):  # noqa: F811
    cid = suggest(note, "Sweep the floor.", "Sweep up.")
    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    conn.execute("UPDATE note_comments SET anchor_json = json_set(anchor_json, '$.suggestion.state', 'odd')")
    conn.commit()
    conn.close()
    assert ops.get_comment(cid)["suggestion"] is None


def test_a_suggestion_does_not_change_the_replicated_shape_and_arrives_whole(note, orgs_root, tmp_path):  # noqa: F811
    from tools.network.fleet_sync.codec import decode_stream
    from tools.network.fleet_sync.materialize import materialize
    from tools.network.fleet_sync.snapshot import encode_snapshot
    cid = suggest(note, "Sweep the floor.", "Sweep up.")
    ops.keep_suggestion(cid)
    ops.undo_suggestion(cid)
    here = GraphDB(orgs_root.parent / "personal.db")
    there = GraphDB(tmp_path / "there" / "personal.db")
    try:
        materialize(there.conn, decode_stream(encode_snapshot(here.conn)))
        rows = "SELECT content FROM note_versions WHERE source_id = ? ORDER BY version"
        assert there.conn.execute(rows, (note,)).fetchall() == here.conn.execute(rows, (note,)).fetchall()
        stored = "SELECT anchor_json FROM note_comments WHERE id = ?"
        arrived = there.conn.execute(stored, (cid,)).fetchone()[0]
        assert json.loads(arrived) == json.loads(here.conn.execute(stored, (cid,)).fetchone()[0])
        assert ns.validate(json.loads(arrived))["suggestion"]["state"] == "put_back"
    finally:
        here.close()
        there.close()
