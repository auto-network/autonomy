"""The minute after the set-up: the first session is there, its first question isn't yet."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tools.dashboard import server  # noqa: F401  (server first: its import resets the process's signer)
from tools.dashboard.plugins.summary import quiet, runtime
from tools.dashboard.plugins.summary.tests.test_quiet import patient, web  # noqa: F401
from tools.dashboard.plugins.summary.tests.test_setup_left import page  # noqa: F401

NOW = 1_800_000_000.0


@pytest.fixture
def row(tmp_path):
    def make(name="auto-1", state="ACTIVE", ran=None, created=60, **kw):
        """*ran*, *created*: seconds ago; ran None: nothing written yet."""
        path = tmp_path / f"{name}.jsonl"
        if ran is not None:
            at = datetime.fromtimestamp(NOW - ran, timezone.utc).isoformat().replace("+00:00", "Z")
            path.write_text(json.dumps({"type": "summary"}) + "\n" + json.dumps({"timestamp": at}) + "\n" + json.dumps({"timestamp": "2000-01-01T00:00:00Z"}) + "\n")
        return {"tmux_name": name, "project": quiet.FIRST, "state": state, "created_at": NOW - created, "jsonl_path": str(path), **kw}
    return make


def stands(*rows, spoke=()):
    return quiet.first_session(list(rows), lambda r: r["state"], lambda names: bool(names & set(spoke)), NOW)


@pytest.mark.parametrize("state,ran,created,says", [
    ("LAUNCHING", None, 20, "ready"), ("LAUNCHING", None, 900, "ready"),        # its start says itself when it fails
    ("ACTIVE", 5, 300, "ready"), ("ACTIVE", 299, 900, "ready"),                 # from its running, not from its launch
    ("ACTIVE", 301, 320, "late"), ("ACTIVE", 86000, 86300, "late"),
    ("ACTIVE", None, 100, "ready"), ("ACTIVE", None, 601, "late"),
    ("ENDED", 400, 500, "ended"), ("FAILED", None, 500, "failed"),              # never "it is taking longer"
])
def test_what_is_said_until_the_first_question(row, state, ran, created, says):
    assert stands(row(state=state, ran=ran, created=created)) == {"name": "auto-1", "state": says}


GROK = Path(server.__file__).parent / "tests" / "fixtures" / "grok" / "updates.jsonl"


@pytest.mark.parametrize("lines,at", [
    (['{"type":"mode"}', '{"timestamp":"2026-12-24T07:00:00.500Z"}', '{"timestamp":"2030-01-01T00:00:00Z"}'], 1798095600.5),      # Claude Code, Codex
    ([GROK.read_text().splitlines()[0]], 1790055717.0), (['{"timestamp":1790055717250}'], 1790055717.25),                          # Grok; and in milliseconds
    (["{half a li", "[]", '{"timestamp":"soon"}', '{"timestamp":0}', '{"timestamp":1790055717}'], 1790055717.0),
    ([], 0.0), (['{"type":"mode"}'], 0.0), (["{half a li"], 0.0)])
def test_every_assistants_transcript_says_when_it_began(tmp_path, lines, at):
    (tmp_path / "t.jsonl").write_text("\n".join(lines))
    assert quiet.running_since({"jsonl_path": str(tmp_path / "t.jsonl")}) == at


def test_without_a_transcript_nothing_is_known_of_it(tmp_path):
    assert [quiet.running_since(r) for r in ({}, {"jsonl_path": None}, {"jsonl_path": str(tmp_path / "none")}, {"jsonl_path": str(tmp_path)})] == [0.0] * 4


def test_five_minutes_are_five_minutes_with_grok(row):
    r = row(created=400)
    with open(r["jsonl_path"], "w") as f:
        f.write(json.dumps({"timestamp": int(NOW - 301), "method": "session/update"}))
    assert stands(r)["state"] == "late"


def test_it_says_nothing_once_there_is_anything_else(row):
    first = row(ran=400)
    assert stands() is None and stands({**first, "project": "desk"}) is None
    assert stands(first, spoke=["auto-1"]) is None                              # its card, or a word to it
    assert stands({**first, "last_input_at": NOW - 5}) is None                  # they talk with it in its own view
    assert stands(first, row("auto-2", project="desk")) is None and stands(row(state="STOPPING")) is None


@pytest.mark.parametrize("state", ["LAUNCHING", "ACTIVE", "ENDED", "FAILED"])
def test_a_day_later_it_is_no_first_minute_any_more(row, state):
    """A computer whose only session was long ago has the ordinary quiet page."""
    assert stands(row(state=state, ran=86000, created=86399)) is not None and stands(row(state=state, ran=86000, created=86400)) is None
    old, new = row("auto-1", state=state, ran=90000, created=90000), row("auto-2", ran=5, created=20)
    assert stands(old, new) == {"name": "auto-2", "state": "ready"} and stands(old, new, spoke=["auto-1"]) is None


def test_two_that_were_started_are_one_the_first_that_is_there(row):
    one, two = row("auto-1", ran=400, created=420), row("auto-2", ran=10, created=20)
    assert stands(two, one) == {"name": "auto-1", "state": "late"}
    assert stands(one, two, spoke=["auto-2"]) is None
    for over in ("ENDED", "FAILED"):
        assert stands({**one, "state": over}, two) == {"name": "auto-2", "state": "ready"}                  # started another one
    assert stands({**one, "state": "ENDED"}, {**two, "state": "FAILED"}) == {"name": "auto-2", "state": "failed"}


@pytest.mark.parametrize("text,says", [("# Ready to help\n\nx", "Ready to help"), ("intro\n#  Two   words \n# No", "Two words"), ("## Small\ntext", ""), ("", ""), ("# " + "long " * 30, "")])
def test_the_headline_of_an_overview(text, says):
    assert quiet.headline(text) == says


@pytest.mark.parametrize("chosen,opens", [(None, "personal"), ("acorn", "acorn")])
def test_the_page_opens_where_its_question_will_stand(page, monkeypatch, chosen, opens):  # noqa: F811
    """Founded or joined an organization a minute ago: its own session runs in their own space, and there is the question."""
    was = runtime._org_state
    monkeypatch.setattr(runtime, "_org_state", lambda org, seen, now: {**was(org, seen, now), **({"quiet": {"lately": [], "first": {"state": "ready", "ref": "auto-1@x"}}} if org == "personal" else {})})
    shown, opened, _ = page("acorn", "birch", "personal", **({"org": chosen} if chosen else {}))
    assert "personal" in shown and opened == opens


@pytest.mark.parametrize("line,opens", [({"started": {"state": "starting"}}, "personal"), ({"started": {"state": "has"}}, "personal"),
                                        ({"replies": [{"text": "Done."}]}, "acorn")])
def test_what_they_wrote_in_their_own_space_stands_there(page, monkeypatch, line, opens):  # noqa: F811
    """The session has their words now, so it is no first minute any more; the words are what is there."""
    was = runtime._org_state
    monkeypatch.setattr(runtime, "_org_state", lambda org, seen, now: {**was(org, seen, now), **({"talk": {"to": None, "lines": [
        {"kind": "comment", "id": "msg:m1", "text": "Sort my photos.", **line}]}} if org == "personal" else {})})
    shown, opened, _ = page("acorn", "birch", "personal")
    assert shown == ["acorn", "birch", "personal"] and opened == opens
    monkeypatch.setattr(runtime, "_org_state", lambda org, seen, now: {**was(org, seen, now), "talk": {"to": {"ref": "s1@x"}, "lines": []}})
    assert page("acorn", "birch", "personal")[0] == ["acorn", "birch"]          # nothing was said


def test_from_the_page_to_the_page(web, monkeypatch):  # noqa: F811
    """Their sentence for the wordless first session: sent, and read back from what is stored."""
    monkeypatch.setattr(runtime, "first_session", lambda org: {"state": "ready", "ref": "auto-7@x"})
    web.state = "ACTIVE"
    assert web.say("Sort my photos.").status_code == 200
    monkeypatch.setattr(runtime, "first_session", lambda org: None)
    [line] = [x for o in runtime.build_state()["orgs"] for x in runtime.said_there(o)]
    assert line["text"] == "Sort my photos." and line["started"]["state"] == "has"


def test_but_a_question_elsewhere_comes_first(page, monkeypatch):  # noqa: F811
    was = runtime._org_state

    def state(org, seen, now):
        s = was(org, seen, now)
        if org == "birch":
            s["topics"] = [{"id": "desk", "asks": [{"id": "q"}]}]
        return {**s, **({"quiet": {"lately": [], "first": {"state": "ready", "ref": "auto-1@x"}}} if org == "personal" else {})}
    monkeypatch.setattr(runtime, "_org_state", state)
    assert page("acorn", "birch", "personal")[1] == "acorn"                     # as before


@pytest.mark.parametrize("state,starts", [("late", False), ("ready", False), ("ended", True), ("failed", True)])
def test_what_they_write_then_goes_to_that_session_and_starts_no_second_one(web, monkeypatch, state, starts):  # noqa: F811
    monkeypatch.setattr(runtime, "first_session", lambda org: {"state": state, "ref": "auto-7@x"})
    web.state = "ACTIVE"
    r = web.say("Sort my photos.")
    assert r.status_code == 200 and bool(web.started) is starts
    if not starts:
        assert [ref for ref, _t in web.heard] == ["auto-7@x"] and "Sort my photos." in web.heard[0][1]
        assert web.say("Sort my photos.").json()["id"] == r.json()["id"] and len(web.heard) == 1            # the same tap again


def test_from_the_records_of_this_computer(monkeypatch, tmp_path):
    """The real reader over a real record: another organization's session changes nothing, and a card ends it."""
    from types import SimpleNamespace

    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "machine_label", lambda: "Here")
    monkeypatch.setattr(session_presence, "session_org", lambda r: "acorn" if r["project"] == "desk" else None)
    rows = [{"tmux_name": "auto-0", "project": "desk", "state": "ACTIVE", "created_at": time.time() - 900},
            {"tmux_name": "auto-1", "project": quiet.FIRST, "state": "ACTIVE", "created_at": time.time() - 20}]
    monkeypatch.setattr(dashboard_db, "get_conn", lambda: SimpleNamespace(execute=lambda q: rows))
    asks_, words = [], []
    monkeypatch.setattr(runtime, "ask_service", lambda: SimpleNamespace(current=lambda org: asks_))
    monkeypatch.setattr(runtime, "message_service", lambda: SimpleNamespace(current=lambda org: words))
    monkeypatch.setattr(runtime, "newest_overviews", lambda org, names=None: {})
    monkeypatch.setattr("tools.dashboard.plugins.getting_started.first.is_first", lambda workspace, name: True)
    assert runtime.first_session("personal") == {"state": "ready", "ref": "auto-1@Here"} and runtime.first_session("acorn") is None
    rows[1].update(state="FAILED", lifecycle_detail=json.dumps({"reason": "The assistant isn't signed in."}))
    assert runtime.first_session("personal")["state"] == "failed"
    rows[1]["state"] = "ACTIVE"
    for said in (asks_, words):
        said.append(("k", {"session_ref": "auto-1@Here", "to": "auto-1@Here"}))
        assert runtime.first_session("personal") is None
        said.clear()
    said = {"auto-1": {"markdown": "# Ready to help you begin\n\nI'm your first assistant here."}}
    monkeypatch.setattr(runtime, "newest_overviews", lambda org, names=None: said)
    assert runtime.first_session("personal")["state"] == "ready"                # it writes its overview first: the question is still to come
    rows[1]["created_at"] = time.time() - 700                                   # and never came: its own headline stands there, not "Nothing has come yet."
    assert runtime.first_session("personal") == {"state": "late", "ref": "auto-1@Here", "says": "Ready to help you begin"}
    said.clear()
    assert runtime.first_session("personal") == {"state": "late", "ref": "auto-1@Here"}
    monkeypatch.setattr(runtime, "ask_service", lambda: 1 / 0)
    assert runtime.first_session("personal") is None                            # the page stands without it
