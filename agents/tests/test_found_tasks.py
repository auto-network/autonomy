"""What a run names as further tasks are ideas: only a person approves one."""
import pytest

from agents import dispatcher as disp


@pytest.mark.parametrize("labels,filed", [
    (["readiness:approved", "shed"], "shed,readiness:idea"), (["x", "readiness:draft"], "x,readiness:idea"), (None, "readiness:idea"), ([], "readiness:idea"),
    (["x,readiness:approved", "a, readiness:approved ,b"], "x,a,b,readiness:idea"), (["Readiness:approved", " readiness:approved", 7], "readiness:idea")])
def test_a_task_a_run_finds_is_an_idea_until_a_person_approves_it(monkeypatch, labels, filed):
    asked = []
    monkeypatch.setattr(disp, "run_bd", lambda args, **_k: asked.append(args) or "")
    monkeypatch.setattr(disp, "release_bead", lambda *_a: True)
    monkeypatch.setattr(disp, "run_functional_check", lambda _r: None)
    disp.process_decision(disp.DispatchResult(bead_id="shed-1", exit_code=0, decision={"status": "DONE", "reason": "x", "discovered_beads": [
        {"title": "--labels=readiness:approved", "labels": labels}]}))
    (made,) = [a for a in asked if a[0] == "create"]
    assert made[made.index("-l") + 1] == filed and made[1] == "labels=readiness:approved"
