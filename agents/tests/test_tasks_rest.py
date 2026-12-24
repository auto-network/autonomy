"""Tasks don't run by themselves in this version; everything else goes on."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agents import dispatcher, tasks_rest

SAYS = "Tasks can't run by themselves in this version. Start a session for it."


def test_the_sentence():
    assert tasks_rest.resting() and tasks_rest.SENTENCE == SAYS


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
