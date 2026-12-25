"""What is typed while Claude works stands in the transcript as it is queued and
again as it is taken up. It is filed once; nothing else is lost by that, and
the other turns keep their numbers."""
import hashlib
import json

import pytest

from tools.graph import ops
from tools.graph.db import GraphDB
from tools.graph.ingest import ClaudeTurnExtractor, ingest_session_file


class Transcript:
    def __init__(self):
        self.lines, self.n, self.at = [], 0, 0

    def _add(self, **entry):
        self.n += 1
        self.lines.append({"timestamp": f"2026-05-01T10:{self.at // 60:02}:{self.at % 60:02}.{self.n:03}Z", **entry})
        return self

    def later(self):
        """Two minutes go by."""
        self.at += 120
        return self

    def queue(self, text): return self._add(type="queue-operation", operation="enqueue", content=text)
    def into_the_turn(self, text): return self._add(type="queue-operation", operation="remove", content=text)
    def next_up(self): return self._add(type="queue-operation", operation="dequeue")
    def user(self, text): return self._add(type="user", uuid=f"u{self.n}", message={"role": "user", "content": text})
    def claude(self, text): return self._add(type="assistant", uuid=f"a{self.n}", message={"role": "assistant", "content": text})


def _turns(lines, cut=None):
    """The turns, read in one go or with the reader set down at *cut*."""
    one = ClaudeTurnExtractor()
    turns = [one.feed(e) for e in lines[:cut]]
    if cut is not None:
        one = ClaudeTurnExtractor.from_state(json.loads(json.dumps(one.state)))
        turns += [one.feed(e) for e in lines[cut:]]
    return [(t["turn_number"], t["content"]) for t in turns if t]


def _said(t, cut=None):
    return [text for _n, text in _turns(t.lines, cut)]


BUSY = (Transcript().user("Count the ladders").queue("Oil the drills").queue("Sweep the floor")
        .into_the_turn("Oil the drills").claude("Nine ladders").next_up().user("Sweep the floor").claude("All is done"))


def test_each_is_filed_once_and_the_others_keep_their_numbers():
    assert _turns(BUSY.lines) == [(1, "Count the ladders"), (2, "Oil the drills"), (3, "Sweep the floor"),
                                  (5, "Nine ladders"), (7, "All is done")]


@pytest.mark.parametrize("cut", range(len(BUSY.lines) + 1))
def test_also_when_the_reader_is_set_down_in_between(cut):
    assert _turns(BUSY.lines, cut) == _turns(BUSY.lines)


@pytest.mark.parametrize("t, filed", [
    # two at once, taken up one after the other (the assistant had no way out)
    (Transcript().queue("Oil it").queue("Sweep up").next_up().next_up().user("Oil it").user("Sweep up"), ["Oil it", "Sweep up"]),
    # the end of the answer is written after the queue was asked, before the entry
    (Transcript().user("Count them").queue("Oil it").queue("Sweep up").next_up().next_up().claude("Nine ladders")
     .user("Oil it").user("Sweep up"), ["Count them", "Oil it", "Sweep up", "Nine ladders"]),
    # sent and never taken up; and the same words typed later, by themselves
    (Transcript().queue("Lock the door").claude("Good night").user("Lock the door"),
     ["Lock the door", "Good night", "Lock the door"]),
    # said twice while it worked, and once more after
    (Transcript().queue("Go on now").queue("Go on now").into_the_turn("Go on now").into_the_turn("Go on now")
     .claude("On it now").user("Go on now"), ["Go on now", "Go on now", "On it now", "Go on now"]),
    # taken up, but no entry came; a while later the same words are new
    (Transcript().queue("Lock the door").next_up().claude("Good night").later().user("Lock the door"),
     ["Lock the door", "Good night", "Lock the door"]),
    # what the program queues keeps its place and is filed as little as before
    (Transcript().queue("<task-notification>x</task-notification>").queue("Oil it").next_up()
     .user("<task-notification>x</task-notification>").next_up().user("Oil it"), ["Oil it"]),
    # rows that don't fit are filed, not dropped
    (Transcript().into_the_turn("Oil the drills").next_up().user("Sweep up"), ["Oil the drills", "Sweep up"]),
])
def test_nothing_but_a_repetition_is_left_out(t, filed):
    if "task-notification" in t.lines[0].get("content", ""):
        assert [s for s in _said(t) if "task-notification" not in s] == filed
    else:
        assert _said(t) == filed


def test_a_reader_from_before_this_goes_on_as_it_did():
    """Its state knows of no queue: what it had queued is filed again, as then."""
    old = ClaudeTurnExtractor.from_state({"turn_number": 2})
    assert old.feed(Transcript().into_the_turn("Oil the drills").lines[0])["turn_number"] == 3


def test_a_correction_finds_it_by_the_id_it_got_when_taken_up(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPH_DB", str(tmp_path / "graph.db"))
    file = tmp_path / "abc.jsonl"
    file.write_text("".join(json.dumps(e) + "\n" for e in BUSY.lines))
    db = GraphDB(tmp_path / "graph.db")
    source = ingest_session_file(db, file)["source_id"]
    taken_up = next(e["uuid"] for e in BUSY.lines if e["type"] == "user" and e["message"]["content"] == "Sweep the floor")

    def correct(words):
        return ops.persist_corrected_thought(
            org=None, session_uuid="abc", target_message_id=taken_up, corrected_text="Sweep the floors",
            original_sha256=hashlib.sha256(words.encode()).hexdigest())
    assert correct("Something never said") is None
    made = correct("Sweep the floor")
    was = db.conn.execute("SELECT t.content FROM edges e JOIN thoughts t ON t.id = e.target_id WHERE e.source_id = ?",
                          (made["thought_id"],)).fetchone()
    assert made["source_id"] == source and was[0] == "Sweep the floor"
    db.close()
