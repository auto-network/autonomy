"""Watch mode: what the program would have done, that the numbers can't
flatter it, and that it does nothing itself. The cases are the night of
2026-12-22 as auto-1222-192551 found them in review."""
from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace

import pytest

from tools.disclosure.scan_key import scan_key
from tools.disclosure.verdicts import rules_version
from tools.graph import settings_ops
from tools.graph.schemas.landing import LANDING_REQUEST_REVISION, LANDING_REQUEST_SET_ID
from tools.graph.schemas.registry import validate_payload
from tools.landing import record, watch
from tools.landing.tests.test_landing import store  # noqa: F401 -- the fixture

ORG, READER, AUTHOR = "autonomy", "auto-reader@SJC", "auto-author@Home"
NONE = {"too_early": 0, "same": 0, "refused": 0, "unrecognised": 0, "left": 0, "would_now": 0}


@pytest.fixture
def world(tmp_path, monkeypatch, store):  # noqa: F811
    """Master and a clock that both the records and git follow."""
    repo, now = tmp_path / "repo", SimpleNamespace(at=0)
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)

    def stamp():
        return f"2026-12-23T01:{now.at // 60:02d}:{now.at % 60:02d}Z"

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
            capture_output=True, text=True, check=True, env={**os.environ, "GIT_COMMITTER_DATE": stamp()}).stdout.strip()

    def tick(seconds=10):
        now.at += seconds

    def commit(name, text="x\n", message=None):
        (repo / name).write_text(text)
        git("add", "-A")
        git("commit", "-q", "-m", message or f"add {name}")
        return git("rev-parse", "HEAD")

    monkeypatch.setattr(record, "_now", stamp)
    clear: dict[str, dict] = {}
    monkeypatch.setattr("tools.disclosure.verdicts.read", lambda keys, org: {k: clear[k] for k in keys if k in clear})
    commit("base", "".join(f"line {n}\n" for n in range(9)))
    git("checkout", "-q", "-b", "work")
    shas = [commit("a"), commit("b")]
    git("checkout", "-q", "master")
    tick()

    def ask(shas=tuple(shas)):
        request_id = record.request(ORG, AUTHOR, "autonomy",
                                    [{"sha": s, "key": scan_key(repo, s), "title": "t"} for s in shas],
                                    base=git("rev-parse", "HEAD"))
        tick()
        return request_id

    def ready(request_id):
        for item in store[request_id]["commits"]:
            clear.setdefault(item["key"], {"verdict": "clear", "rubric": rules_version(), "scanned_at": stamp()})
        act(request_id, AUTHOR, "tested", passed=3, failed=0)
        act(request_id, READER, "review", clear=True)

    def act(request_id, by, action, **body):
        record.act(ORG, by, request_id, action, body, [READER])
        tick()

    def land(*args):
        git("cherry-pick", *(args or shas))
        tick()

    return SimpleNamespace(repo=repo, shas=shas, git=git, tick=tick, commit=commit, ask=ask, ready=ready, act=act,
                           land=land, rows=store, look=lambda: watch.look(ORG, repo, [READER]), stamp=stamp)


def _count(world, **some):
    assert record.compare(world.rows) == {**NONE, **some}


# ── 1. what it would have landed too early ──────────────────────────────────


@pytest.mark.parametrize("by, action, body, why", [
    ("auto-coordinator@SJC", "hold", {"text": "wait"}, "On hold by auto-coordinator@SJC: wait"),
    ("auto-coordinator@SJC", "tested", {"passed": 9, "failed": 3}, "auto-coordinator@SJC reported 3 failed tests"),
    (READER, "review", {"clear": False, "text": "a fault"}, "auto-reader@SJC did not clear it: a fault"),
    (AUTHOR, "withdraw", {}, "Its request was withdrawn")])
def test_ready_and_then_stopped_is_the_first_number(world, by, action, body, why):
    request_id = world.ask()
    world.ready(request_id)
    world.look()
    first = world.rows[request_id]["would_land_at"]
    assert first
    world.act(request_id, by, action, **body)
    world.look()
    assert world.rows[request_id]["would_land_at"] == first         # never taken back
    assert record.stopped_after(world.rows[request_id]) == [why]
    _count(world, too_early=1)


def test_withdrawn_before_any_look_is_counted_too(world):
    ready, never = world.ask(), world.ask(world.shas[:1])
    world.ready(ready)
    world.act(ready, AUTHOR, "withdraw")
    world.act(never, AUTHOR, "withdraw")
    assert world.look() == [ready] and world.look() == []
    assert world.rows[never]["would_land_at"] == ""
    _count(world, too_early=1)


def test_it_stays_too_early_when_it_lands_after_all(world):
    request_id = world.ask()
    world.ready(request_id)
    world.act(request_id, "auto-holder@SJC", "hold", text="wait")
    world.act(request_id, "auto-holder@SJC", "lift")
    world.land()
    world.look()                                                    # the first look comes only now
    assert world.rows[request_id]["state"] == "landed"
    _count(world, too_early=1)


def test_a_hold_before_it_was_ready_is_no_mistake(world):
    request_id = world.ask()
    world.act(request_id, "auto-holder@SJC", "hold", text="wait")
    world.ready(request_id)
    world.act(request_id, "auto-holder@SJC", "lift")
    world.look()
    assert world.rows[request_id]["would_land_at"] == world.rows[request_id]["holds"][0]["lifted_at"]
    _count(world, would_now=1)


# ── 2. landed, taken back, handed over again ────────────────────────────────


def test_the_same_change_again_after_a_revert_is_not_landed_yet(world):
    world.land()
    world.git("revert", "--no-edit", "HEAD", "HEAD~1")
    world.tick()
    request_id = world.ask()
    world.look()
    assert world.rows[request_id]["state"] == "waiting" and world.rows[request_id]["seen_as"] == []
    world.act(request_id, "auto-holder@SJC", "hold", text="still open to a hold")
    world.act(request_id, "auto-holder@SJC", "lift")
    world.ready(request_id)
    world.land()
    world.look()
    assert world.rows[request_id]["state"] == "landed"
    _count(world, same=1)


def test_a_better_form_after_a_revert_stays_open_until_it_lands(world):
    world.land(world.shas[0])
    world.git("revert", "--no-edit", "HEAD")
    world.tick()
    world.git("checkout", "-q", "-b", "again")
    better = world.commit("a", "better\n", "add a")                 # the same message
    world.git("checkout", "-q", "master")
    request_id = world.ask((better,))
    world.look()
    assert (world.rows[request_id]["state"], world.rows[request_id]["seen_as"]) == ("waiting", [])
    world.act(request_id, READER, "review", clear=False, text="not yet")        # and not "too late"


def test_what_landed_and_was_then_taken_back_is_not_landed(world):
    request_id = world.ask()
    world.land()
    world.git("revert", "--no-edit", "HEAD")
    world.look()
    assert world.rows[request_id]["state"] == "waiting"


def test_a_revert_that_was_itself_taken_back_leaves_it_landed(world):
    request_id = world.ask()
    world.land()
    world.git("revert", "--no-edit", "HEAD")
    world.git("revert", "--no-edit", "HEAD")
    world.look()
    assert world.rows[request_id]["state"] == "landed"


@pytest.mark.parametrize("revert", ['Revert "add b"', "Revert {b}: it did not work"])
def test_a_revert_that_only_its_title_names_counts_too(world, revert):
    """f837cfcbb took 042a7ad9a out with no "This reverts commit" line."""
    request_id = world.ask()
    world.land()
    head = world.git("rev-parse", "HEAD")
    world.git("rm", "-q", "b")
    world.git("commit", "-q", "-m", revert.format(b=head[:9]), "-m", "The operator: back to what was there before.")
    world.look()
    assert world.rows[request_id]["state"] == "waiting"


# ── a fast-forward keeps each commit's own id and time ──────────────────────


def _fast_forward(world):
    world.git("merge", "-q", "--ff-only", "work")
    at = world.stamp()
    world.tick()
    return at


@pytest.mark.parametrize("kept", [True, False])
def test_a_fast_forward_is_a_landing_at_the_moment_master_moved(world, kept):
    """od149: committed 02:27 to 02:29, handed over 02:36, landed 02:49."""
    request_id = world.ask()
    if not kept:                                    # a request from before they kept master's commit
        del world.rows[request_id]["base"]
    world.act(request_id, AUTHOR, "tested", passed=3, failed=0)
    at = _fast_forward(world)
    world.ready(request_id)                         # reviewed and scanned only after it had landed
    world.commit("later")
    world.look()
    row = world.rows[request_id]
    assert (row["state"], row["landed"], row["ended_at"]) == ("landed", world.shas, at)
    assert "No reviewer has cleared it" in row["stopped_by"] and "No test result" not in row["stopped_by"]
    _count(world, refused=1)


def test_a_ready_change_landed_by_fast_forward_is_the_same(world):
    request_id = world.ask()
    world.ready(request_id)
    _fast_forward(world)
    world.look()
    assert world.rows[request_id]["landed"] == world.shas
    _count(world, same=1)


def test_what_was_on_master_before_the_request_is_not_its_landing(world):
    _fast_forward(world)
    request_id = world.ask()
    world.look()
    assert world.rows[request_id]["state"] == "waiting"


def test_when_git_no_longer_says_when_it_is_the_look_that_saw_it(world):
    request_id = world.ask()
    _fast_forward(world)
    world.git("reflog", "expire", "--expire=all", "--all")
    world.look()
    assert (world.rows[request_id]["state"], world.rows[request_id]["ended_at"]) == ("landed", world.stamp())


# ── 3. what it is not sure of ───────────────────────────────────────────────


def _lands_altered(world):
    world.land()
    (world.repo / "b").write_text("x\nchanged while landing\n")
    world.git("commit", "-q", "-a", "--amend", "--no-edit")


def test_what_landed_in_another_form_is_noted_and_never_closed(world):
    request_id = world.ask()
    world.ready(request_id)
    _lands_altered(world)
    world.look()
    row = world.rows[request_id]
    assert row["state"] == "waiting" and row["seen_as"][1] == world.git("rev-parse", "HEAD")
    assert world.look() == []
    world.act(request_id, "auto-holder@SJC", "hold", text="still taken")
    assert record.compare(world.rows)["unrecognised"] == 1 and record.compare(world.rows)["same"] == 0


def test_only_a_reviewer_or_the_operator_closes_it_by_hand(world):
    request_id = world.ask()
    _lands_altered(world)
    head = world.git("rev-parse", "HEAD")
    for by, landed in ((AUTHOR, [head]), (READER, ["HEAD"]), (READER, [])):
        with pytest.raises(record.Refused):
            world.act(request_id, by, "landed", landed=landed)
    world.act(request_id, READER, "landed", landed=[head])
    assert world.rows[request_id]["state"] == "unrecognised"
    _count(world, unrecognised=1)


def test_a_request_left_waiting_for_a_day_is_counted(world):
    request_id = world.ask()
    world.rows[request_id]["requested_at"] = "2026-01-01T00:00:00Z"
    _count(world, left=1)


# ── 4. judged as it was when it landed ──────────────────────────────────────


def test_what_was_written_after_the_landing_does_not_make_it_the_same(world):
    request_id = world.ask()
    world.land()
    world.ready(request_id)                                         # the dashboard was restarting; the look comes late
    world.look()
    row = world.rows[request_id]
    assert "No reviewer has cleared it" in row["stopped_by"] and "No test result" in row["stopped_by"]
    assert sum("not checked for private information yet" in why for why in row["stopped_by"]) == 2
    assert row["would_land_at"] == ""
    _count(world, refused=1)


def test_a_hold_lifted_after_the_landing_still_stood_then(world):
    request_id = world.ask()
    world.act(request_id, "auto-holder@SJC", "hold", text="not yet")
    world.ready(request_id)
    world.land()
    world.act(request_id, "auto-holder@SJC", "lift")
    world.look()
    assert world.rows[request_id]["stopped_by"] == ["On hold by auto-holder@SJC: not yet"]
    _count(world, refused=1)


# ── and that it does nothing itself ─────────────────────────────────────────


def test_a_landing_it_would_have_made_too_and_moves_nothing(world):
    request_id = world.ask()
    world.ready(request_id)
    world.land()
    head = world.git("rev-parse", "HEAD")
    assert world.look() == [request_id]
    assert world.rows[request_id]["landed"] == [world.git("rev-parse", "HEAD~1"), head]
    assert world.git("rev-parse", "HEAD") == head and world.look() == []
    _count(world, same=1)


def test_half_a_change_is_not_landed(world):
    request_id = world.ask()
    world.land(world.shas[0])
    assert world.look() == [] and world.rows[request_id]["state"] == "waiting"


def test_one_that_git_cannot_answer_for_does_not_hide_the_others(world, caplog):
    """Its base is gone, after a reset say. It is said once, not every minute."""
    broken, good = world.ask(world.shas[:1]), world.ask()
    world.rows[broken]["base"] = "0" * 40
    world.land()
    assert world.look() == [good] and world.look() == []
    assert world.rows[good]["state"] == "landed" and world.rows[broken]["state"] == "waiting"
    assert len([r for r in caplog.records if broken in r.getMessage()]) == 1


def test_a_record_from_before_watch_mode_is_read_as_one_of_today(world, monkeypatch):
    """Five waited when it came (2026-12-23): the look stopped at each, and
    the list answered with an error. The real reading, down to what is stored."""
    from tools.dashboard import jobs

    request_id = world.ask()
    stored = {key: value for key, value in world.rows[request_id].items()
              if key not in ("base", "would_land_at", "seen_as")} | {"ready_at": ""}
    monkeypatch.undo()
    monkeypatch.setattr(jobs, "_read_rows", lambda *_a: ("genesis", [({"key": request_id, "payload": stored}, "me", "")]))
    monkeypatch.setattr(jobs, "operator_persona", lambda _genesis: "me")
    monkeypatch.setattr(jobs, "_payload", lambda row: dict(row["payload"]))
    found = record.read_all(ORG)
    assert record.compare(found)["left"] in (0, 1) and record.stopped_after(found[request_id]) == []
    validate_payload(LANDING_REQUEST_SET_ID, LANDING_REQUEST_REVISION, found[request_id])
    written = {}
    monkeypatch.setattr(settings_ops, "upsert_by_key", lambda _s, _r, key, payload, org: written.update({key: payload}))
    monkeypatch.setattr("tools.data_paths.DATA_ROOT", world.repo.parent)
    monkeypatch.setattr("tools.disclosure.verdicts.read", lambda keys, org: {})
    world.git("cherry-pick", *world.shas)
    assert watch.look(ORG, world.repo, [READER]) == [request_id] and written[request_id]["state"] == "landed"


def test_only_the_machine_that_keeps_the_records_looks(monkeypatch):
    from tools.landing import routes

    looked = []
    monkeypatch.setattr(watch, "look", lambda *args: looked.append(args) or ["x"])
    monkeypatch.setattr(routes, "_local", lambda: ("sjc", "SJC"))
    for home in ({}, {"machine_pub": "home"}):
        monkeypatch.setattr(routes, "_home", lambda home=home: home)
        assert watch.once() == []
    assert looked == []
    monkeypatch.setattr(routes, "_home", lambda: {"machine_pub": "sjc"})
    assert watch.once() == ["x"]


def test_the_command_prints_every_number_and_whose_rules_they_are(monkeypatch, capsys):
    from tools.graph import landing_cmd

    said = {"too_early": 11, "same": 22, "refused": 33, "unrecognised": 44, "left": 55, "would_now": 66}
    monkeypatch.setattr(landing_cmd, "_call", lambda *_a: {"requests": [], "compared": said})
    landing_cmd.cmd_list(SimpleNamespace(all=False))
    out = capsys.readouterr().out
    assert all(str(n) in out for n in said.values()) and "by the program's own rules" in out
    assert out.index("11 it would have landed, and somebody stopped them") < out.index("22 landed")
