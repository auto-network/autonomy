"""The areas of what an organization works towards (areas.py): what is refused, what the page gets."""
import copy

import pytest

from tools.dashboard.plugins.summary import areas, asks, runtime

GOOD = {"title": "{days} to the fair.", "under": "The first try is on Sunday.", "day": "2027-01-01", "areas": [
    {"name": "Desk", "stands": "The first minute is being built", "state": "threat", "session": "auto-1201-000001@alpha", "runs": ["Returns are scanned"], "missing": ["A second table"]},
    {"name": "Roof", "stands": "Your answer: tin or tiles?", "state": "you", "session": "auto-1201-000002", "ask": "auto-1201-000002/roof"}]}


def test_what_is_right_is_kept_whole():
    row, problems = areas.check(GOOD)
    assert not problems and [a["name"] for a in row["areas"]] == ["Desk", "Roof"] and row["areas"][0]["session"] == "auto-1201-000001"
    assert areas.check({"areas": []}) == ({"areas": []}, [])


@pytest.mark.parametrize("change, said", [
    (lambda g: g.pop("title"), "title"), (lambda g: g.pop("day"), "day is needed"), (lambda g: g.update(day="soon"), "a date like"),
    (lambda g: g["areas"][0].update(stands="x" * 61), "at most 60"), (lambda g: g["areas"][0].update(stands=""), "words are missing"),
    (lambda g: g["areas"][0].update(state="done"), "one of threat"), (lambda g: g["areas"][1].update(name="desk"), "twice"),
    (lambda g: g["areas"][0].update(session="somebody"), "directs it"), (lambda g: g["areas"][1].update(ask="roof"), "ASK-ID"),
    (lambda g: g["areas"][0].update(runs=["See auto-1201-000001"]), "a session id"), (lambda g: g["areas"][0].update(missing="much"), "a list of"),
    (lambda g: g.update(areas=g["areas"] * 8), "at most 14"), (lambda g: g.update(areas="none"), "a list is needed")])
def test_what_is_wrong_is_said(change, said):
    g = copy.deepcopy(GOOD)
    change(g)
    assert any(said in p for p in areas.check(g)[1])


def test_an_answered_question_no_longer_waits_and_a_session_that_is_gone_is_left_out():
    row, _ = areas.check(GOOD)
    there = areas.for_page(row, session_of=lambda n: {"ref": n[0] + "@alpha", "label": "The desk"}, open_ask=lambda a: "k1")
    assert there["lines"][1]["ask"] == "k1" and there["lines"][1]["state"] == "you" and there["lines"][0]["session"]["label"] == "The desk"
    gone = areas.for_page(row, session_of=lambda n: None, open_ask=lambda a: "")
    assert (gone["lines"][1]["state"], gone["lines"][1]["stands"]) == ("way", "You've answered; it goes on") and "ask" not in gone["lines"][1]
    assert "session" not in gone["lines"][0] and areas.for_page({"areas": []}, session_of=None, open_ask=None) is None


def test_they_are_kept_and_taken_off_again(monkeypatch):
    kept = {}
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "_areas_load", lambda org: {k: v for (o, k), v in kept.items() if o == org})
    monkeypatch.setattr(runtime, "_areas_save", lambda org, key, row: kept.__setitem__((org, key), row))
    monkeypatch.setattr(runtime, "session_to_ask", lambda org, names, rows=None: None)
    monkeypatch.setattr(asks, "card_state", lambda r: "ask")
    assert runtime.page_areas("o", []) is None
    assert runtime.keep_areas("o", {"areas": [{"name": "Desk"}]}, "s@alpha") and not kept          # with a problem nothing is written
    assert runtime.keep_areas("o", GOOD, "s@alpha") == [] and kept[("o", "areas")]["by"] == "s@alpha" and kept[("o", "areas")]["at"]
    rows = [("auto-1201-000002@tag:roof", {"session": "auto-1201-000002", "ask_id": "roof", "state": "shown"})]
    assert runtime.page_areas("o", rows)["lines"][1]["ask"] == "auto-1201-000002@tag:roof"
    assert runtime.keep_areas("o", {"areas": []}, "s@alpha") == [] and runtime.page_areas("o", rows) is None


def _rec(name, *sessions, **more):
    return {"name": name, "members": [{"session": s} for s in sessions], **more}


def test_a_section_put_into_another_is_gone_and_its_sessions_belong_there():
    from tools.dashboard.plugins.summary import projects
    recs = {"a": _rec("Desk", "s1"), "b": _rec("Phone", "s2", "s1", into="a"), "c": _rec("Voice", "s3", into="b"), "d": _rec("Lost", "s4", into="gone"),
            "e": _rec("One", "s5", into="f"), "f": _rec("Two", "s6", into="e")}
    out = projects.together(recs)
    assert set(out) == {"a", "d", "e", "f"} and [m["session"] for m in out["a"]["members"]] == ["s1", "s2", "s3"]
    assert projects.project_of(out, "s3@x") == "a" and len(recs["a"]["members"]) == 1            # what is stored stays as it is


def test_a_section_is_renamed_or_put_into_another(monkeypatch):
    from threading import RLock
    from types import SimpleNamespace
    recs = {"a": _rec("Desk"), "b": _rec("Phone"), "c": _rec("Voice")}
    monkeypatch.setattr(runtime, "status_service", lambda: SimpleNamespace(_lock=RLock(), load=lambda o: {k: dict(v) for k, v in recs.items()}, save=lambda o, k, r: recs.__setitem__(k, r)))
    assert runtime.change_section("o", "b", None, "a") == "" and recs["b"]["into"] == "a"
    assert "itself" in runtime.change_section("o", "a", None, "b") and "no section" in runtime.change_section("o", "a", None, "x")
    assert "no section" in runtime.change_section("o", "x", "Home", None) and "that name" in runtime.change_section("o", "a", "voice", None)
    assert runtime.change_section("o", "a", "Phone", None) == "" and recs["a"]["name"] == "Phone"      # the one that was put away doesn't hold it
    assert runtime.change_section("o", "b", None, "") == "" and "24" in runtime.change_section("o", "c", "x" * 25, None)
