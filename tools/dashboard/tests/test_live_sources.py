"""Live status sources: fresh or nothing, on time or nothing, and only the
session's own organization."""
import threading
import time

import pytest

from tools.dashboard import live_runs, live_sources
from tools.dashboard.live_sources import BadRef, Reading
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401  (a signed organization store)


@pytest.fixture
def make(monkeypatch):
    monkeypatch.setattr(live_sources, "_SOURCES", dict(live_sources._SOURCES))
    clock = {"t": 1000.0}
    r = live_sources.Reader(clock=lambda: clock["t"])
    r.t = clock

    def add(fn, **kw):
        live_sources.live_source("proof", **{"kind": "work", "words": "Proving", "fresh_s": 30, **kw})(fn)
        return lambda ref=None: r.read({"source": "proof", "ref": ref or {}}, "autonomy", "s1")
    add.reader = r
    return add


def test_a_reading_becomes_a_ring(make):
    seen = []
    read = make(lambda ref, ctx: seen.append((ref, ctx.org, ctx.session)) or Reading(at=990, done=3, total=12))
    assert read({"id": "a"}) == {"kind": "work", "done": 3, "total": 12, "label": "Proving"}
    assert seen == [({"id": "a"}, "autonomy", "s1")]
    assert make(lambda ref, ctx: Reading(at=999, part=0.634, words="Proving lemma four of the whole paper"))({"id": "b"}) == {
        "kind": "work", "done": 63, "total": 100, "label": "Proving lemma four of th"}
    assert make(lambda ref, ctx: Reading(at=999))({"id": "c"})["total"] == 0        # running, no idea how far


@pytest.mark.parametrize("reading", [None, Reading(at=969, done=6, total=10), Reading(at=999, done=10, total=10),
                                     Reading(at=999, part=1)])
def test_nothing_running_gone_quiet_or_finished_is_no_ring(make, reading):
    assert make(lambda ref, ctx: reading)() is None


@pytest.mark.parametrize("bad", [Reading(at=999, done=float("nan"), total=3), Reading(at=999, done=-1, total=3), {"done": 1},
                                 Reading(at=999, done="3", total=4), ValueError("boom")])
def test_a_ref_that_fails_rests_alone_and_then_gets_another_chance(make, bad, caplog):
    calls = []

    def fn(ref, ctx):
        calls.append(ref["id"])
        if ref["id"] == "good":
            return Reading(at=ctx.now, done=3, total=10)
        if isinstance(bad, Exception):
            raise bad
        return bad
    read, r = make(fn), make.reader
    assert read({"id": "good"})["done"] == 3
    assert read({"id": "bad"}) is None and read({"id": "bad"}) is None
    assert calls == ["good", "bad"] and "could not read" in caplog.text
    assert r.problem({"source": "proof", "ref": {"id": "bad"}}, "autonomy", "s1")
    assert not r.problem({"source": "proof", "ref": {"id": "good"}}, "autonomy", "s1")
    for _ in range(5):                                  # the page keeps asking for both (coordinator's review)
        r.t["t"] += 3
        read({"id": "bad"})
        assert read({"id": "good"})["done"] == 3
    assert calls.count("bad") == 1
    r.t["t"] += live_sources.REST_S
    read({"id": "bad"})
    assert calls.count("bad") == 2


def test_a_slow_source_is_no_ring_and_is_never_started_twice(make):
    go, calls = threading.Event(), []

    def slow(ref, ctx):
        calls.append(1)
        go.wait(5)
        return Reading(at=ctx.now, done=1, total=2)
    read = make(slow, budget_ms=30)
    t = time.monotonic()
    assert read() is None and time.monotonic() - t < 1
    make.reader.t["t"] += live_sources.REST_S + 1                        # rested, but the first call is still stuck
    assert read() is None and len(calls) == 1
    other = make.reader.read({"source": "tests", "ref": {}}, "autonomy", "nobody")
    assert other is None and make.reader._resting.keys() == {"proof"}        # and it held up only itself
    go.set()
    for _ in range(100):
        make.reader.t["t"] += live_sources.REST_S + 1
        if read():
            break
        time.sleep(0.01)
    assert len(calls) == 2


def test_one_reading_serves_every_page_for_a_moment_and_two_at_once_both_get_it(make):
    calls = []

    def fn(ref, ctx):
        calls.append(1)
        time.sleep(0.02)
        return Reading(at=ctx.now, done=1, total=2)
    read, got = make(fn, budget_ms=200), []
    threads = [threading.Thread(target=lambda: got.append(read())) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1 and len(got) == 5 and all(got)
    make.reader.t["t"] += 3
    assert read() and len(calls) == 2


def test_a_source_must_say_how_fresh_and_how_fast_when_it_registers():
    for bad in ({"fresh_s": 0}, {"budget_ms": 5000}, {"kind": "magic"}):
        with pytest.raises(ValueError):
            live_sources.live_source("y", **{"kind": "work", "words": "x", "fresh_s": 5, **bad})(lambda r, c: None)


def test_the_tests_source_reads_the_sessions_run_or_the_one_named(monkeypatch):
    monkeypatch.setattr(live_runs, "_RUNS", {})
    r = live_sources.Reader()
    live_runs.report("s1", "old", "tests", done=1, total=9)
    live_runs.report("s1", "new", "tests", done=2, total=5)
    live_runs.report("s2", "theirs", "tests", done=7, total=8)
    read = lambda ref: r.read({"source": "tests", "ref": ref}, "autonomy", "s1")  # noqa: E731
    assert (read({})["done"], read({"run": "old"})["done"], read({"run": "theirs"})) == (2, 1, None)
    live_runs._RUNS[("s1", "new")]["at"] -= 20
    assert live_sources.Reader().read({"source": "tests", "ref": {"run": "new"}}, "autonomy", "s1") is None


def test_the_setting_source_reads_only_the_sessions_own_organization(org):  # noqa: F811
    from tools.dashboard.plugins.summary.entrypoints import schemas  # noqa: F401
    from tools.graph import settings_ops
    settings_ops.write_by_key("summary.project", 1, "lean", {"name": "Proof", "failures": 2, "created_at": 1.5}, org=ORG)
    spec = live_sources.parse_spec("setting=summary.project/lean:failures/8")
    r = live_sources.Reader()
    assert (r.read(spec, ORG, "s1")["done"], r.read(spec, ORG, "s1")["total"]) == (2, 8)
    assert live_sources.Reader().read(spec, "elsewhere", "s1") is None
    late = live_sources.Reader(clock=lambda: time.time() + 700)
    assert late.read(spec, ORG, "s1") is None                            # nobody has written it for ten minutes
    words = live_sources.parse_spec("setting=summary.project/lean:name/8")
    assert live_sources.Reader().read(words, ORG, "s1") is None          # not a number


@pytest.mark.parametrize("spec,why", [
    ("setting=summary.look/look:dials.light/1", "own sets"), ("setting=autonomy.vault.audited/x:a/b", "own sets"),
    ("setting=no.such.set/x:a/b", "does not know"), ("setting=summary.project/x", "two of its fields"),
    ("setting=summary.project/x:a;b/c", "two of its fields"), ("tests=../../x y", "run id"), ("curl=http://x", "no live source"),
    ("", "no live source")])
def test_refs_are_refused_in_words(spec, why):
    from tools.dashboard.plugins.summary.entrypoints import schemas  # noqa: F401
    with pytest.raises(BadRef, match=why):
        live_sources.parse_spec(spec)


def test_a_stored_ref_is_checked_again_when_it_is_read(org):  # noqa: F811
    forged = {"source": "setting", "ref": {"set": "autonomy.vault.audited", "key": "k", "done": "a", "total": "b"}}
    assert live_sources.Reader().read(forged, ORG, "s1") is None
