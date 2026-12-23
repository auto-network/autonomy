"""Duplicate-note guard on ``ops.create_note`` (auto-wfq7l Fix 2).

A create whose body is near-identical to a recently created note refuses
with :class:`ops.DuplicateNoteError` naming the existing id — the backstop
behind the CLI's deterministic quoted-subcommand guard, for the author who
never reached for ``update`` at all. Threshold and margins were measured
on the 2026-08-29 four-id incident corpus (auto-0828-134703): revisions
0.74-0.93, distinct notes <=0.073, default 0.70. Compared word by word since
2026-12-23: by characters a save took up to 110 s.
"""

from __future__ import annotations

import random
import time

import pytest

from tools.graph import ops, similarity
from tools.graph.db import GraphDB


@pytest.fixture
def orgs_root(tmp_path, monkeypatch):
    root = tmp_path / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal").close()
    try:
        yield root
    finally:
        GraphDB.close_all_pooled()


# ~600 chars normalized — comfortably past the 280-char floor.
_BODY = (
    "Dispatch overhaul findings, revision one. The queue drainer promotes "
    "QUEUED rows to PREPARING oldest-first, occupancy counts PREPARING plus "
    "RUNNING, and the only hard rejection left is the runaway ceiling at two "
    "hundred queued rows. Excess dispatches join the approved-waiting section "
    "and launch as slots free, which means the cap governs concurrency and "
    "never availability. The orphan sweep runs on the five minute watcher "
    "timer and fails RUNNING rows whose container is gone, replacing the old "
    "wedge guard that blocked launches for an hour after a crash. Evidence "
    "and timing tables are attached in the run transcript for the burst test."
)


def test_near_duplicate_create_is_refused(orgs_root):
    first = ops.create_note(_BODY)
    revised = _BODY.replace("revision one", "revision two").replace(
        "five minute", "ten minute")
    with pytest.raises(ops.DuplicateNoteError) as exc:
        ops.create_note(revised)
    assert exc.value.similar_id == first["id"]
    assert exc.value.similarity >= 0.70
    msg = str(exc.value)
    assert f"graph note update {first['id'][:12]}" in msg
    assert "--force" in msg


def test_force_bypasses_the_guard(orgs_root):
    ops.create_note(_BODY)
    result = ops.create_note(_BODY + " Appended clarification.", force=True)
    assert result["id"]


def test_short_bodies_are_exempt(orgs_root):
    ops.create_note("Deploy done for service A")
    result = ops.create_note("Deploy done for service B")
    assert result["id"]


def test_distinct_long_bodies_both_create(orgs_root):
    ops.create_note(_BODY)
    other = (
        "Design Studio fixture states for the harness usage strip. Each "
        "account renders one row per rate limit window, windows classify by "
        "duration rather than list position, and the stale badge appears only "
        "once a window's declared reset time has elapsed. Accounts are never "
        "hidden: an errored poll renders the last known values with the error "
        "chip rather than dropping the row, and the sort is stable on harness "
        "then identity so rows do not jump between refreshes. Responsive "
        "breakpoints collapse the sparkline first, then the identity column."
    )
    result = ops.create_note(other)
    assert result["id"]


def test_withdrawn_note_does_not_block(orgs_root):
    first = ops.create_note(_BODY)
    ops.withdraw_note(first["id"])
    result = ops.create_note(_BODY.replace("revision one", "revision three"))
    assert result["id"]


_WORDS = [w.strip(".,") for w in _BODY.split()]


def _prose(seed: int, chars: int = 8000) -> str:
    """A note as they are: two words in five are everybody's, the others are
    of its own subject. By letters any two of them look alike."""
    pick, out = random.Random(seed), []
    subject = ["".join(pick.choices("etaoinshrdlucmfw", k=pick.randint(3, 9))) for _ in range(700)]
    while sum(map(len, out)) + len(out) < chars:
        out.append(pick.choice(_WORDS if pick.random() < 0.4 else subject))
    return " ".join(out)


def _rows(bodies):
    return [{"id": f"note-{i}", "content": body} for i, body in enumerate(bodies)]


def _find(content, rows):
    return ops._find_similar_note(content, rows, threshold=0.70, min_chars=280)


def test_a_hundred_long_notes_are_compared_in_a_moment():
    """By characters this took minutes. CPU time, so a busy machine is no
    fault; the bound is generous, it takes about a tenth of it."""
    rows = _rows(_prose(i) for i in range(100))
    begun = time.thread_time()
    assert _find(_prose(1000), rows) is None
    assert time.thread_time() - begun < 5


def test_the_revision_among_a_hundred_long_notes_is_still_found():
    bodies = [_prose(i) for i in range(100)]
    words = bodies[70].split()
    for i in range(0, len(words), 8):       # every eighth word is another
        words[i] = f"changed{i}"
    found, ratio = _find(" ".join(words), _rows(bodies))
    assert found["id"] == "note-70" and 0.70 <= ratio < 0.95


@pytest.mark.parametrize("body", [
    "yes no " * 14_000,                     # two words, a hundred thousand characters
    " ".join(f"{i % 40}" for i in range(33_000)),
])
def test_no_note_computes_longer_than_the_budget(body):
    rows = _rows(body + f"end {i}" for i in range(100))
    begun = time.thread_time()
    with pytest.raises(similarity.BudgetSpent):
        _find(body + "another end", rows)
    assert time.thread_time() - begun < ops._SIMILARITY_BUDGET_S + 1


def test_a_check_that_takes_too_long_stores_the_note_and_says_so(orgs_root, monkeypatch, caplog):
    ops.create_note(_BODY)
    monkeypatch.setattr(ops, "_SIMILARITY_BUDGET_S", -1.0)
    assert ops.create_note(_BODY + " Once more.")["id"]
    assert "stored without the duplicate check" in caplog.text
