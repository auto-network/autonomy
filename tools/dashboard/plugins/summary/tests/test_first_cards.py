"""The front page of a new user: the onboarding in the overview's place, and Auto, which the last button of the set-up starts."""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from tools.dashboard import server  # noqa: F401  (server first: its import resets the process's signer)
from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.getting_started import first as first_text
from tools.dashboard.plugins.summary import quiet, runtime

WISH = "Your first site: Invite people to a birthday party"
IMAGES = {"state": "building", "started_at": None}


@pytest.fixture
def new_here(monkeypatch):
    """Nobody has worked here, one assistant is connected; what is started and sent is noted."""
    it = SimpleNamespace(never={"personal": True}, connected=True, launched=[], sent=[], fails="", current=[], rows=[], images=IMAGES)

    async def launch(org, workspace, launched_by, text=None, harness=None):
        it.launched.append((org, workspace, launched_by, text, harness))
        if it.fails:
            return "", it.fails
        it.rows.append(row(f"auto-{len(it.rows) + 1}", "LAUNCHING"))
        it.never["personal"] = False
        return it.rows[-1]["tmux_name"], ""

    def send(org, **kw):
        it.sent.append((org, kw["to"], kw["text"], kw["files"], kw["comment"]["started"]))
        it.current.append((f"k{len(it.sent)}", {"to": kw["to"], "place": kw["place"], "delivery": "pending"}))
        return {"status": "sent", "key": f"k{len(it.sent)}"}

    def pass_on(org, key, to):
        dict(it.current)[key]["to"] = to
    service = SimpleNamespace(current=lambda org: it.current, send=send, sent=lambda *a: None, again=lambda *a: None, pass_on=pass_on)
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "never_a_session", lambda org: it.never[org])
    monkeypatch.setattr(runtime, "assistant_connected", lambda orgs=(): it.connected)
    monkeypatch.setattr(runtime, "message_service", lambda: service)
    monkeypatch.setattr(runtime, "machine_label", lambda: "here")
    monkeypatch.setattr(runtime, "_launch", launch)
    monkeypatch.setattr(runtime, "_say_when_running", lambda *a: asyncio.sleep(0))
    monkeypatch.setattr(first_text, "harness", lambda: "codex")
    monkeypatch.setattr(dashboard_db, "get_conn", lambda: SimpleNamespace(execute=lambda sql, by=("",): [r for r in it.rows if r["launched_by"] != by[0]] if "IS NOT" in sql else it.rows))
    monkeypatch.setattr("tools.dashboard.session_lifecycle_worker.derive_lifecycle_state", lambda r: r["state"])
    monkeypatch.setattr("tools.dashboard.launch_failures.shown", lambda r, state: {"reason": "No room on the disk."})
    monkeypatch.setattr("tools.dashboard.personal_profile.get_effective_profile", lambda: {"display_name": "Robin Vale"})
    monkeypatch.setattr("tools.dashboard.auto_choice.read", lambda: {"figure": "sprout"})
    monkeypatch.setattr("tools.dashboard.image_build_worker.state", lambda: it.images)
    return it


def row(name, state, by=first_text.FIRST_WISH, age=5):
    return {"tmux_name": name, "state": state, "launched_by": by, "created_at": time.time() - age}


FACE = {"name": "Robin", "figure": "sprout"}


def test_a_new_user_finds_the_onboarding_in_the_place_of_the_overview(new_here):
    assert runtime.onboarding("personal") == {"state": "idle", **FACE, "wait": "Preparing sessions\u2026"}
    assert runtime.onboarding("tools") is None


@pytest.mark.parametrize("change", [
    {"never": {"personal": False}}, {"rows": [{"launched_by": None}]}, {"connected": False}, {"current": [("k", {})]}])
def test_nobody_else_does(new_here, change):
    vars(new_here).update(change)
    assert runtime.onboarding("personal") is None


@pytest.mark.parametrize("state,out", [
    ("LAUNCHING", {"state": "starting", "wait": "Preparing sessions\u2026"}), ("ACTIVE", {"state": "ready"}), ("FAILED", {"state": "failed", "why": "No room on the disk."})])
def test_it_says_how_auto_stands(new_here, state, out):
    new_here.rows, new_here.never["personal"] = [row("auto-1", state)], False
    assert runtime.onboarding("personal") == {**out, **FACE, "ref": "auto-1@here"}


def test_it_goes_when_somebody_else_works_or_a_day_after_the_first_words(new_here):
    new_here.never["personal"] = False
    new_here.rows = [row("auto-1", "ACTIVE", age=2 * 86400)]
    assert runtime.onboarding("personal")["state"] == "ready"           # they haven't said a word yet
    new_here.current = [("k", {})]
    assert runtime.onboarding("personal") is None
    new_here.rows = [row("auto-1", "ACTIVE"), row("auto-2", "ACTIVE", "front-page")]
    assert runtime.onboarding("personal") is None
    new_here.rows = [row("auto-1", "ENDED")]
    assert runtime.onboarding("personal") is None


def test_what_cannot_be_read_is_left_out_and_the_page_stands(new_here, monkeypatch):
    def broken():
        raise RuntimeError("unreadable")
    for name in ("personal_profile.get_effective_profile", "auto_choice.read"):
        monkeypatch.setattr("tools.dashboard." + name, broken)
    assert runtime.onboarding("personal") == {"state": "idle", "name": "", "figure": "", "wait": "Preparing sessions\u2026"}
    monkeypatch.setattr("tools.dashboard.image_build_worker.state", broken)
    assert runtime.onboarding("personal") is None


def test_the_last_button_starts_auto_once_also_while_the_images_are_built(new_here):
    assert asyncio.run(runtime.begin_auto()) == {"started": True}
    assert asyncio.run(runtime.begin_auto()) == {"started": False}
    assert new_here.launched == [("personal", "getting-started", first_text.FIRST_WISH, None, "codex")] and not new_here.sent


def test_after_a_failed_start_it_can_be_tried_again(new_here):
    new_here.rows, new_here.never["personal"] = [row("auto-1", "FAILED")], False
    assert asyncio.run(runtime.begin_auto()) == {"started": True}
    new_here.rows[-1]["state"], new_here.fails = "FAILED", "session lifecycle queue is full"
    with pytest.raises(quiet.CantStart, match="Couldn\u2019t start Auto"):
        asyncio.run(runtime.begin_auto())


@pytest.mark.parametrize("change", [{"connected": False}, {"rows": [{"launched_by": "front-page"}]}])
def test_without_an_assistant_or_where_somebody_works_nothing_starts(new_here, change):
    vars(new_here).update(change)
    assert asyncio.run(runtime.begin_auto()) == {"started": False} and not new_here.launched


@pytest.mark.parametrize("state", ["LAUNCHING", "ACTIVE"])
def test_every_word_of_theirs_goes_to_auto_and_no_second_session_starts(new_here, state):
    new_here.rows, new_here.never["personal"] = [row("auto-1", state)], False
    for text in (WISH, "And in the garden, please"):
        assert asyncio.run(runtime.start_with("personal", text, "me", "", [{"name": "garden.jpg"}]))["status"] == "sent"
    assert not new_here.launched and new_here.sent == [("personal", "auto-1@here", t, [{"name": "garden.jpg"}], True) for t in (WISH, "And in the garden, please")]


@pytest.mark.parametrize("rows", [[], ["FAILED"]])
def test_a_card_starts_auto_where_the_button_did_not(new_here, rows):
    new_here.rows, new_here.never["personal"] = [row("auto-1", s) for s in rows], not rows
    asyncio.run(runtime.start_with("personal", WISH, "me", ""))
    assert new_here.launched == [("personal", "getting-started", first_text.FIRST_WISH, None, "codex")]
    assert new_here.sent == [("personal", f"auto-{len(rows) + 1}@here", WISH, None, True)]


def test_words_for_one_that_did_not_start_go_to_the_next(new_here):
    asyncio.run(runtime.start_with("personal", WISH, "me", ""))
    new_here.rows[-1]["state"] = "FAILED"
    new_here.current.append(("old", {"to": "auto-1@here", "place": {"kind": "overview"}, "delivery": "delivered"}))
    asyncio.run(runtime.begin_auto())
    assert {k: r["to"] for k, r in new_here.current} == {"k1": "auto-2@here", "old": "auto-1@here"}


def test_auto_is_called_auto_also_when_it_did_not_start(monkeypatch):
    monkeypatch.setattr(runtime, "_here", lambda ref: "auto-1")
    monkeypatch.setattr(first_text, "auto_here", lambda: "")
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"launched_by": first_text.FIRST_WISH, "label": ""})
    assert runtime.session_name("auto-1@here") == "Auto"


def test_what_keeps_it_from_starting_is_said_and_nothing_is_sent(new_here):
    new_here.fails = "session lifecycle queue is full"
    with pytest.raises(quiet.CantStart, match="Couldn\u2019t start Auto"):
        asyncio.run(runtime.start_with("personal", WISH, "me", ""))
    assert not new_here.sent


def test_auto_speaks_on_the_page_as_long_as_they_chose_nobody(new_here, monkeypatch):
    monkeypatch.setattr(runtime, "my_persona", lambda org: "")
    assert runtime.who_answers("personal") == ""
    new_here.rows, new_here.never["personal"] = [row("auto-1", "ACTIVE")], False
    assert runtime.who_answers("personal") == "auto-1@here" and runtime.who_answers("tools") == ""


@pytest.mark.parametrize("org,new,status,code", [("personal", {"state": "starting"}, "sent", 200), ("tools", None, "nobody", 409)])
def test_the_box_of_the_page_reaches_auto_before_it_runs(monkeypatch, org, new, status, code):
    from tools.dashboard.plugins.summary.entrypoints import api
    got = []

    async def start_with(*a):
        got.append(a)
        return {"status": "sent", "key": "k"}

    async def act(rt, f):
        return f()
    rt = SimpleNamespace(comment_service=lambda: SimpleNamespace(send=lambda *a, **kw: {"status": "nobody"}), onboarding=lambda o: new, start_with=start_with,
                         page_comments=lambda o: [{"id": "msg:k", "text": "Water the plants"}])
    monkeypatch.setattr(api, "_act", act)
    monkeypatch.setattr(api.api_auth, "principal_from_request", lambda r: SimpleNamespace(persona_id="me", subject=""))
    out = asyncio.run(api._comment(rt, None, org, "Water the plants", [], "n1", ""))
    assert out.status_code == code and json.loads(out.body)["status"] == status
    assert got == ([(org, "Water the plants", "me", "n1", [])] if new else [])


def test_it_gets_the_text_for_a_first_session_though_its_sentence_is_there_already(monkeypatch):
    rows = {"auto-1": {"launched_by": first_text.FIRST_WISH}, "auto-2": {"launched_by": first_text.FROM_THE_PAGE}}
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: rows.get(name))
    monkeypatch.setattr(dashboard_db, "launch_choices", lambda row: {})
    monkeypatch.setattr(first_text, "_wrote_here", lambda: True)
    monkeypatch.setattr(first_text, "_on_their_page", lambda: True)
    assert first_text.is_first(first_text.WORKSPACE, "auto-1") and not first_text.is_first(first_text.WORKSPACE, "auto-2")


@pytest.mark.parametrize("phase,age,state", [
    ("waiting_image", 3000, {"state": "starting", "wait": "Preparing sessions\u2026"}),        # longer than any other start takes
    ("requested", 5, {"state": "starting"}), ("requested", 3000, {"state": "has"})])
def test_a_start_that_waits_for_its_image_says_so_as_long_as_it_does(monkeypatch, phase, age, state):
    row = {"tmux_name": "auto-1", "state": "LAUNCHING", "startup_state": phase, "created_at": time.time() - age}
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "_here", lambda ref: "auto-1")
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: row)
    monkeypatch.setattr("tools.dashboard.session_lifecycle_worker.derive_lifecycle_state", lambda r: "LAUNCHING")
    monkeypatch.setattr("tools.dashboard.image_build_worker.state", lambda: IMAGES)
    monkeypatch.setattr(server, "_start_failure", lambda row: None)
    assert runtime.started_state("auto-1@here") == state


def test_the_harness_is_the_one_they_connected(monkeypatch):
    from tools.graph import harness_credentials as hv
    monkeypatch.setattr(hv, "list_accounts", lambda one, org=None, strict=False: [{}] if one == "grok" else [])
    assert first_text.harness() == "grok"
    monkeypatch.setattr(hv, "list_accounts", lambda one, org=None, strict=False: [])
    assert first_text.harness() is None
