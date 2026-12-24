"""One line on the front page about backups: judged by the last good copy, from
any of a person's computers, and never for a single hiccup."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from tools.dashboard.plugins.backup import node_run, state

NOW = 1_800_000_000.0
HOUR = 3600.0
ME, OTHER, GONE = "a" * 64, "b" * 64, "c" * 64


def _iso(hours):
    return datetime.fromtimestamp(NOW - hours * HOUR, timezone.utc).isoformat()


def _run(tier, hours, verdict="complete", offsite="skipped", why=""):
    stamp = datetime.fromtimestamp(NOW - hours * HOUR, timezone.utc)
    return f"{tier}:{stamp:%Y%m%d-%H%M%S}", {
        "verdict": verdict, "finished_at": _iso(hours), "offsite": offsite,
        "failures": [node_run.SAID[why]] if why else []}


@pytest.mark.parametrize("why", [w for w in node_run.SAID if w != "inside"])       # that is said when choosing
def test_two_failures_in_a_row_are_said_with_their_reason(why):
    good = _run("daily", 50)
    assert state.judge([_run("daily", 1, "failed", why=why), good], [], NOW)["state"] == "ok"
    row = state.judge([good, _run("daily", 1, "failed", why=why), _run("daily", 2, "failed", why=why)], [], NOW)
    assert (row["state"], row["why"]) == ("failed", why) and row["since"] == NOW - 2 * HOUR
    assert row["good_at"] == NOW - 50 * HOUR


def test_the_offsite_part_has_its_own_state():
    failing = [_run("hourly", h, offsite="failed") for h in range(72)] + [_run("hourly", 72, offsite="complete")]
    row = state.judge(failing, [], NOW)
    assert row["state"] == "offsite-failed" and row["since"] == NOW - 71 * HOUR and row["good_at"] == NOW
    assert state.judge([_run("hourly", h, offsite="incomplete") for h in range(3)], [], NOW)["state"] == "offsite-incomplete"
    assert state.judge([_run("hourly", 1, offsite="complete")], [], NOW)["state"] == "ok"


def test_a_failed_trial_restore_counts_when_nothing_worse_stands():
    drill = [("20260101", {"verdict": "pass", "snapshot_id": "a1"}), ("20260201", {"verdict": "fail", "snapshot_id": "b2", "finished_at": _iso(48)})]
    assert state.judge([_run("daily", 1)], drill, NOW)["state"] == "drill-failed"
    assert state.judge([_run("daily", h, "failed", why="full") for h in (1, 2)], drill, NOW)["state"] == "failed"


def test_a_trial_that_never_began_is_no_failure():
    """Where restic isn't installed nothing was tried, and nobody could cure it from the page."""
    never = {"verdict": "fail", "snapshot_id": "", "finished_at": _iso(48),
             "checks": [{"name": "restore", "status": "fail", "detail": "restic restore failed"}], "evidence": "restic: command not found"}
    assert state.judge([_run("daily", 1)], [("20260201", never)], NOW)["state"] == "ok"
    real = {"verdict": "fail", "snapshot_id": "b2", "finished_at": _iso(99)}
    assert state.judge([_run("daily", 1)], [("20260101", real), ("20260201", never)], NOW)["state"] == "drill-failed"


def test_a_computer_without_backups_says_nothing():
    assert state.judge([], [], NOW) is None


@pytest.fixture
def store(monkeypatch):
    from tools.dashboard import session_presence, tokens_rollup
    from tools.dashboard.plugins.backup.entrypoints import schemas as ours
    from tools.graph import settings_ops
    s = SimpleNamespace(state={}, runs=[], writes=0, away=None)
    monkeypatch.setattr(tokens_rollup, "machine_identity", lambda: ME)
    monkeypatch.setattr(session_presence, "_active_roster", lambda: {"p": ME, "q": OTHER})
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {ME: "Attic", OTHER: "Cellar"})

    def read_set(set_id, *, org, peers):
        rows = s.state.items() if set_id == state.SET_ID else s.runs if set_id == state.RUN_SET_ID else []
        return SimpleNamespace(members=[SimpleNamespace(key=k, payload=p) for k, p in rows])

    def write(set_id, revision, key, payload, *, org):
        from tools.graph import schemas
        if set_id == state.AWAY_SET_ID:
            assert org == "machine"
            ours.BackupPutAwayV1.validate(payload)
            s.away = payload
            return
        assert (set_id, org) == (state.SET_ID, "personal")
        schemas.validate_payload(set_id, revision, payload)
        s.state[key] = payload
        s.writes += 1
    monkeypatch.setattr(settings_ops, "read_set", read_set)
    monkeypatch.setattr(settings_ops, "read_set_key",
                        lambda set_id, key, *, org, peers: ({"payload": s.away} if s.away else None) if set_id == state.AWAY_SET_ID
                        else {"payload": s.state[key]} if key in s.state else None)
    monkeypatch.setattr(settings_ops, "upsert_by_key", write)
    return s


def test_the_row_is_written_for_news_and_a_few_times_a_day(store):
    assert not state.report(NOW) and not store.state
    store.runs = [_run("daily", 1)]
    assert state.report(NOW) and not state.report(NOW + 60)
    assert state.report(NOW + 7 * HOUR)                      # it says that the computer lives
    store.runs = [_run("daily", h, "failed", why="full") for h in (0.1, 0.2)] + store.runs
    assert state.report(NOW + 7 * HOUR + 60) and store.state[ME]["why"] == "full"
    began = store.state[ME]["since"]
    store.runs = store.runs[:1] + [_run("daily", 0.05, "failed", why="full")]                # its first runs are forgotten
    assert state.report(NOW + 14 * HOUR) and store.state[ME]["since"] == began


def _row(what="ok", good=1, since=1, every=24, why="", reported=0, unread=0):
    ago = lambda h: NOW - h * HOUR
    return {"state": what, "since": ago(since), "good_at": ago(good), "interval_s": int(every * HOUR), "reported_at": ago(reported), "why": why, "unread": unread}


@pytest.mark.parametrize("row,said", [
    (_row(), None),
    (_row("failed", why="no-place"), "The last backup of Cellar failed: the chosen place isn\u2019t connected."),
    (_row("failed", why="error"), "The last backup of Cellar failed."),
    (_row(good=60), None),
    (_row(good=24 * 5), "The last backup of Cellar is from 5 days ago."),              # it is off, or its timer stopped
    (_row("offsite-failed", since=24 * 21), "The offsite copy of Cellar has failed for 21 days. The local backup is fine."),
    (_row("offsite-incomplete", since=24 * 3), "The offsite copy of Cellar has been missing some files for 3 days."),
    (_row("offsite-incomplete", since=24 * 3, unread=9), "The offsite copy of Cellar has been missing 9 files for 3 days."),
    (_row("offsite-incomplete", since=0, unread=1), "The last offsite copy of Cellar is missing 1 file."),
    (_row("drill-failed", since=24 * 9), "The last test restore of Cellar failed 9 days ago."),
])
def test_what_the_front_page_says(store, row, said):
    store.state[OTHER] = row
    assert (state.warning(NOW) or {}).get("text") == said


def test_only_the_worst_and_nothing_of_a_computer_they_took_out(store):
    store.state = {ME: _row("offsite-failed"), OTHER: _row("failed", why="full"), GONE: _row("failed")}
    assert state.warning(NOW)["text"] == "The last backup of Cellar failed: the chosen place is full."


def test_somebody_with_one_computer_reads_no_name(store, monkeypatch):
    from tools.dashboard import session_presence
    monkeypatch.setattr(session_presence, "_active_roster", lambda: {})
    store.state = {ME: _row("failed", why="full")}
    assert state.warning(NOW)["text"] == "The last backup failed: the chosen place is full."


def test_put_away_it_comes_back_after_a_day_and_another_trouble_at_once(store):
    store.state[OTHER] = _row("offsite-failed")
    state.put_away(state.warning(NOW)["about"], NOW)
    assert state.warning(NOW + HOUR) is None and state.warning(NOW + 24 * HOUR)
    store.state[OTHER] = _row("failed", why="full")
    assert "is full" in state.warning(NOW + HOUR)["text"]


def test_files_that_stay_closed_on_purpose_may_be_fine_until_more_are_missing(store):
    store.state[OTHER] = _row("offsite-incomplete", since=72, unread=9)
    said = state.warning(NOW)
    assert (said["fine"], said["unread"]) == (True, 9)
    state.put_away(said["about"], NOW, fine=True, unread=9)
    state.put_away(f"{ME}:failed", NOW)                      # putting another one away doesn't bring it back
    assert "missing" not in (state.warning(NOW + 90 * 24 * HOUR) or {"text": ""})["text"]
    store.state[OTHER] = _row("offsite-incomplete", since=72, unread=8)
    assert state.warning(NOW + 48 * HOUR) is None
    store.state[OTHER] = _row("offsite-incomplete", since=72, unread=10)
    assert "missing 10 files" in state.warning(NOW + 48 * HOUR)["text"]


def test_a_failed_backup_is_never_fine(store):
    store.state[OTHER] = _row("failed", why="full")
    said = state.warning(NOW)
    assert not said["fine"]
    with pytest.raises(ValueError):
        state.put_away(said["about"], NOW, fine=True)


def test_how_many_files_are_missing_comes_from_the_last_run():
    run = [(k, {**p, "offsite_unread": {"files": 9}}) for k, p in (_run("daily", h, offsite="incomplete") for h in (1, 25))]
    assert state.judge(run, [], NOW)["unread"] == 9 and state.judge([_run("daily", 1)], [], NOW)["unread"] == 0


def test_a_trouble_older_than_the_hourly_runs_that_are_kept():
    hourly = [_run("hourly", h, offsite="failed") for h in range(1, 50)]
    daily = [_run("daily", 6 + 24 * d, offsite="failed") for d in range(21)]
    fine = _run("daily", 6 + 24 * 21, offsite="complete")
    row = state.judge(hourly + daily + [fine], [], NOW)
    assert row["state"] == "offsite-failed" and row["since"] == NOW - (6 + 24 * 20) * HOUR
    # Repaired today but for some files: that is how long the copy hasn't been whole.
    now = [_run("hourly", 0, offsite="incomplete")] + hourly
    assert state.judge(now + daily + [fine], [], NOW)["since"] == NOW - (6 + 24 * 20) * HOUR
    # A daily run that was whole meanwhile: only the hourly ones count.
    whole = [_run("daily", 6, offsite="complete")] + daily[1:]
    assert state.judge(hourly + whole, [], NOW)["since"] == NOW - 49 * HOUR


def test_it_says_when_the_page_that_tells_more_is_on_another_computer(store):
    store.state[OTHER] = _row("failed", why="full")
    assert state.warning(NOW)["elsewhere"] == "Cellar"
    store.state = {ME: _row("failed", why="full")}
    assert "elsewhere" not in state.warning(NOW)
