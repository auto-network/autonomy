"""A task whose workspace needs the operator's yes waits; after a no it says so."""
import json
from types import SimpleNamespace

import pytest

from agents import dispatcher, machine_reach


@pytest.fixture
def dispatch(tmp_path, monkeypatch):
    seen = SimpleNamespace(stands=None, waits=[], failed=[], file=tmp_path / "waits.json")
    monkeypatch.setattr(dispatcher, "REACH_WAITS_PATH", seen.file)

    def stands(_workspace):
        if isinstance(seen.stands, Exception):
            raise seen.stands
        return seen.stands
    monkeypatch.setattr(machine_reach, "stands", stands)
    monkeypatch.setattr(dispatcher, "_secret_waits", lambda bead, why: seen.waits.append(why))
    monkeypatch.setattr(dispatcher, "_not_started", lambda bead, workspace, image, why: seen.failed.append(why))
    seen.workspace = SimpleNamespace(id="grype", graph_project="anchore")
    seen.ask = lambda workspace=seen.workspace: dispatcher._operator_allows("auto-x", workspace, "image")
    seen.held = lambda: json.loads(seen.file.read_text()) if seen.file.exists() else []
    return seen


def test_it_waits_until_there_is_an_answer(dispatch):
    assert dispatch.ask() is False and dispatch.held() == ["anchore:grype"] and "yes" in dispatch.waits[-1]
    dispatch.stands = True
    assert dispatch.ask() is True and dispatch.held() == [] and dispatch.failed == []


def test_after_a_no_it_is_blocked_and_no_longer_waits(dispatch):
    dispatch.ask()
    dispatch.stands = False
    assert dispatch.ask() is False and dispatch.held() == [] and "said no" in dispatch.failed[0] and dispatch.waits[-1] is None


def test_not_being_able_to_tell_is_waiting(dispatch):
    dispatch.stands = OSError("the store is away")
    assert dispatch.ask() is False and dispatch.failed == [] and "the store is away" in dispatch.waits[-1]


def test_a_task_of_no_workspace_isnt_asked_about(dispatch):
    assert dispatch.ask(None) is True and dispatch.held() == []
