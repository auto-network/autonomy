"""When a librarian comes back to the same thing (pace.py)."""
import pytest

from tools.dashboard.plugins.librarians import pace as p

PACE, T = p.Pace(), 1_800_000_000.0
MIN, DAY = 60, 86400
OLD = [f"u{n}" for n in range(9)]


def decide(state, there, *, quiet=PACE.quiet_s, now=T):
    return p.decide(PACE, state, there, changed_at=now - quiet, now=now)


def test_it_waits_until_the_target_is_quiet():
    d = decide(None, OLD, quiet=4 * MIN)
    assert (d.ready, d.why, d.until) == (False, "still changing", T + 6 * MIN)
    assert decide(None, OLD) == p.Decision(True, "first look")


def test_after_feedback_one_more_look_at_what_is_new():
    state = p.gave_feedback(p.looked(PACE, None, OLD, now=T - 20 * MIN))
    assert decide(state, OLD).why == "nothing new" and decide(state, OLD[:3]).why == "nothing new"      # taken out is not new
    d = decide(state, [*OLD, "new"])
    assert d.ready and d.follow_up and d.only == {"new"}
    after = p.gave_feedback(p.looked(PACE, state, [*OLD, "new"], now=T, follow_up=d.follow_up))
    d = decide(after, [*OLD, "newer"], now=T + 20 * MIN)
    assert (d.ready, d.why, d.until) == (False, "rests", T + DAY)       # its own echo ends here


@pytest.mark.parametrize("new,ready", [(4, False), (5, True)])
def test_a_resting_target_is_looked_at_when_a_third_is_new(new, ready):
    state = p.looked(PACE, None, OLD, now=T - 20 * MIN)
    assert decide(state, [*OLD, *(f"n{k}" for k in range(new))]).ready is ready


def test_or_on_the_next_day_however_little_is_new():
    state = p.looked(PACE, None, OLD, now=T - DAY)
    d = decide(state, [*OLD, "new"])
    assert d.ready and d.why == "rested" and d.only == {"new"} and not d.follow_up


def test_never_more_than_four_looks_a_day_even_when_every_look_gives_feedback_and_everything_changes():
    state, looks, now = None, 0, T
    for n in range(24 * 6):                             # a loop: a change every ten minutes for a day
        now = T + n * 10 * MIN
        there = [f"{n}-{k}" for k in range(9)]
        d = decide(state, there, now=now)
        if d.ready:
            looks += 1
            state = p.gave_feedback(p.looked(PACE, state, there, now=now, follow_up=d.follow_up))
    assert looks == PACE.most
    assert decide(state, ["x"], now=T + DAY + 10 * MIN).ready


def test_a_look_that_failed_counts_and_leaves_everything_as_new_as_it_was():
    state, now = None, T
    for n in range(PACE.most):
        assert decide(state, OLD, now=now).ready
        state, now = p.tried(PACE, state, now=now), now + 20 * MIN
    assert decide(state, OLD, now=now) == p.Decision(False, "rests", until=T + DAY)
    told = p.gave_feedback(p.looked(PACE, None, OLD, now=T))
    d = decide(p.tried(PACE, told, now=T + 20 * MIN), [*OLD, "new"], now=T + 40 * MIN)
    assert d.ready and d.follow_up and d.only == {"new"}            # the look after feedback is still owed


def test_units_are_sentences_whatever_their_layout():
    a = p.units("# Title\n\nOne thing. Another thing!\n\n- A third")
    assert len(a) == 4 and a == p.units("# Title\nOne thing.\nAnother *thing*!\n\nA third\n")
    assert p.fresh({"units": a}, p.units("# Title\n\nOne thing. Another matter!")) == [p.unit("Another matter!")]
    assert p.units("\n---\n") == []
