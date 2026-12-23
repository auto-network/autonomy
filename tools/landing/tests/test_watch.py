"""Watch mode: what the program would have done, and that it does nothing."""
from __future__ import annotations

import subprocess

import pytest

from tools.disclosure.scan_key import scan_key
from tools.landing import record, watch
from tools.landing.tests.test_landing import store  # noqa: F401 -- the fixture

ORG, READER = "autonomy", "auto-reader@SJC"


def _git(repo, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch, store):  # noqa: F811
    """Master, and a session's branch with two commits handed over."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)

    def commit(name):
        (repo / name).write_text("x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", f"add {name}")
        return _git(repo, "rev-parse", "HEAD")

    commit("base")
    _git(repo, "checkout", "-q", "-b", "work")
    shas = [commit("a"), commit("b")]
    _git(repo, "checkout", "-q", "master")
    commit("someone-elses")
    commits = [{"sha": sha, "key": scan_key(repo, sha), "title": "t"} for sha in shas]
    clear: dict[str, dict] = {}
    monkeypatch.setattr("tools.disclosure.verdicts.read", lambda keys, org: {k: clear[k] for k in keys if k in clear})
    request_id = record.request(ORG, "auto-author@Home", "autonomy", commits)

    def ready():
        clear.update({commit["key"]: {"verdict": "clear"} for commit in commits})
        record.act(ORG, "auto-author@Home", request_id, "tested", {"passed": 3, "failed": 0})
        record.act(ORG, READER, request_id, "review", {"clear": True})

    return repo, shas, request_id, ready, store


def _look(repo):
    return watch.look(ORG, repo, [READER])


def test_it_notes_when_nothing_stops_a_change_and_when_something_does_again(world):
    repo, _shas, request_id, ready, rows = world
    assert _look(repo) == [] and rows[request_id]["ready_at"] == ""
    ready()
    assert _look(repo) == [request_id] and rows[request_id]["ready_at"]
    assert _look(repo) == []                    # nothing new, nothing written
    record.act(ORG, "auto-holder@SJC", request_id, "hold", {"text": "wait"})
    assert _look(repo) == [request_id] and rows[request_id]["ready_at"] == ""


def test_a_landing_the_program_would_have_done_too(world):
    repo, shas, request_id, ready, rows = world
    ready()
    _git(repo, "cherry-pick", *shas)            # as an agent lands: other ids, the same changes
    before = _git(repo, "rev-parse", "HEAD")
    assert _look(repo) == [request_id]
    row = rows[request_id]
    assert (row["state"], row["stopped_by"]) == ("landed", [])
    assert row["landed"] == [_git(repo, "rev-parse", "HEAD~1"), before] and row["landed"] != shas
    assert _git(repo, "rev-parse", "HEAD") == before        # it moved nothing
    assert record.compare(rows) == {"same": 1, "refused": 0, "unrecognised": 0, "would_now": 0}


def test_a_landing_it_would_have_refused_says_why(world):
    repo, shas, request_id, ready, rows = world
    ready()
    record.act(ORG, "auto-holder@SJC", request_id, "hold", {"text": "not yet"})
    _git(repo, "cherry-pick", *shas)
    _look(repo)
    assert rows[request_id]["stopped_by"] == ["On hold by auto-holder@SJC: not yet"]
    assert record.compare(rows) == {"same": 0, "refused": 1, "unrecognised": 0, "would_now": 0}


def test_a_change_that_landed_in_another_form_is_not_recognised_and_not_counted(world):
    repo, shas, request_id, ready, rows = world
    ready()
    _git(repo, "cherry-pick", *shas)
    (repo / "b").write_text("x\nchanged while landing\n")
    _git(repo, "commit", "-q", "-a", "--amend", "--no-edit")
    assert _look(repo) == [request_id]
    assert rows[request_id]["state"] == "unrecognised"          # never "still waiting"
    assert rows[request_id]["landed"][1] == _git(repo, "rev-parse", "HEAD")
    assert record.compare(rows) == {"same": 0, "refused": 0, "unrecognised": 1, "would_now": 0}
    assert _look(repo) == []


def test_half_a_change_is_not_landed(world):
    repo, shas, request_id, _ready, rows = world
    _git(repo, "cherry-pick", shas[0])
    assert _look(repo) == [] and rows[request_id]["state"] == "waiting"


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
