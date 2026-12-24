"""Tasks don't run by themselves in this version; everything else goes on."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agents import dispatcher, tasks_rest

SAYS = "Tasks can't run by themselves in this version. Start a session for it."


@pytest.fixture
def machine(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("machine").close()

    def say(run):
        from tools.graph import settings_ops
        settings_ops.upsert_by_key("autonomy.machine.tasks-run", 1, "default", {"run": run}, org="machine")
    yield say
    GraphDB.close_all_pooled()


def test_they_rest_until_this_computer_says_otherwise(machine):
    assert tasks_rest.resting() and tasks_rest.SENTENCE == SAYS
    machine(True)
    assert not tasks_rest.resting()
    machine(False)
    assert tasks_rest.resting()


def test_they_rest_when_nobody_can_tell(monkeypatch):
    from tools.graph import settings_ops
    monkeypatch.setattr(settings_ops, "read_set_member", lambda *_a, **_k: (_ for _ in ()).throw(OSError("gone")))
    assert tasks_rest.resting()


def test_the_platforms_git_folder_goes_only_where_they_dont_rest(machine):
    from agents import machine_reach
    platforms = str(dispatcher.REPO_ROOT / ".git")
    with pytest.raises(machine_reach.NotGiven, match="Start a session"):
        machine_reach.a_copys(platforms)
    machine(True)
    assert machine_reach.a_copys(platforms) == platforms
    with pytest.raises(machine_reach.NotGiven):
        machine_reach.a_copys(str(dispatcher.REPO_ROOT / "data" / "orgs"))


@pytest.mark.parametrize("answer, goes_on", [({"tasks_rest": False}, True), ({"tasks_rest": True}, False), ({}, False), (OSError("no"), False)])
def test_the_command_in_a_session_asks_the_dashboard(monkeypatch, capsys, answer, goes_on):
    from tools.graph import dispatch_cmd

    def api(*_a, **_k):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setenv("GRAPH_API", "https://x")
    monkeypatch.setattr(dispatch_cmd, "_api_call", api)
    if goes_on:
        dispatch_cmd._not_while_tasks_rest()
    else:
        with pytest.raises(SystemExit):
            dispatch_cmd._not_while_tasks_rest()
        assert SAYS in capsys.readouterr().err


@pytest.mark.parametrize("command", ["cmd_dispatch_approve", "cmd_dispatch_reset"])
def test_the_command_releases_none(command, capsys):
    from tools.graph import dispatch_cmd

    with patch("subprocess.run") as ran, pytest.raises(SystemExit) as end:
        getattr(dispatch_cmd, command)(SimpleNamespace(bead_ids=["auto-x"], bead_id="auto-x"))
    assert end.value.code == 1 and SAYS in capsys.readouterr().err
    ran.assert_not_called()


def test_one_released_before_isnt_started_and_the_small_jobs_go_on(capsys):
    with (patch.object(dispatcher, "poll_and_collect"), patch.object(dispatcher, "poll_and_collect_librarians"),
          patch.object(dispatcher, "poll_and_collect_agentic") as actions, patch.object(dispatcher, "db_is_paused", return_value=False),
          patch.object(dispatcher, "is_label_paused", return_value=False), patch.object(dispatcher, "_effective_bead_max_concurrent", return_value=2),
          patch.object(dispatcher, "get_ready_beads", return_value=[{"id": "auto-x", "labels": ["readiness:approved"]}]),
          patch.object(dispatcher, "start_agent") as started, patch.object(
              dispatcher, "start_librarian", return_value=SimpleNamespace(job_type="review_report", job_id="j", container_name="c")) as small,
          patch.object(dispatcher, "dequeue", side_effect=[{"id": "j", "job_type": "review_report"}, None]),
          patch.object(dispatcher, "list_jobs", return_value=[]), patch.object(dispatcher, "_record_librarian_launch"),
          patch.object(dispatcher.use_gate, "admit", return_value=SimpleNamespace(allowed=True)),
          patch.object(dispatcher, "run_bd", return_value="")):
        assert dispatcher.dispatch_cycle(dispatcher.DispatcherConfig(), [], []) == 0
    started.assert_not_called()
    actions.assert_called_once()
    small.assert_called()
    assert SAYS in capsys.readouterr().out


def test_no_script_of_a_task_is_run(tmp_path):
    (tmp_path / "functional_check.sh").write_text("touch ran")
    with patch.object(dispatcher.subprocess, "run") as ran:
        assert dispatcher.run_functional_check(SimpleNamespace(output_dir=str(tmp_path))) is None
    ran.assert_not_called()
