"""The front page of a new user: Auto and the cards, and the first session a card starts."""
import asyncio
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
    it = SimpleNamespace(never={"personal": True, "tools": True}, connected=True, launched=[], sent=[], fails="", current=[])

    async def launch(org, workspace, launched_by, text=None, harness=None):
        it.launched.append((org, workspace, launched_by, text, harness))
        return ("", it.fails) if it.fails else ("auto-1", "")

    def send(org, **kw):
        it.sent.append((org, kw["to"], kw["text"], kw["comment"]["started"]))
        return {"status": "ok", "key": "auto-1@here:1"}
    service = SimpleNamespace(current=lambda org: it.current, send=send, sent=lambda *a: None, again=lambda *a: None)
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "never_a_session", lambda org: it.never[org])
    monkeypatch.setattr(runtime, "shown_orgs", lambda: ["tools"])
    monkeypatch.setattr(runtime, "assistant_connected", lambda orgs=(): it.connected)
    monkeypatch.setattr(runtime, "message_service", lambda: service)
    monkeypatch.setattr(runtime, "machine_label", lambda: "here")
    monkeypatch.setattr(runtime, "first_session", lambda org: None)
    monkeypatch.setattr(runtime, "_launch", launch)
    monkeypatch.setattr(runtime, "_say_when_running", lambda *a: asyncio.sleep(0))
    monkeypatch.setattr(first_text, "harness", lambda: "codex")
    monkeypatch.setattr("tools.dashboard.personal_profile.get_effective_profile", lambda: {"display_name": "Robin Vale"})
    monkeypatch.setattr("tools.dashboard.auto_choice.read", lambda: {"figure": "sprout"})
    monkeypatch.setattr("tools.dashboard.image_build_worker.state", lambda: IMAGES)
    return it


def test_a_new_user_finds_auto_by_the_figure_they_chose(new_here):
    assert runtime.begin_state() == {"name": "Robin", "figure": "sprout", "wait": "Preparing sessions. About 10 minutes."}


@pytest.mark.parametrize("change", [
    {"never": {"personal": False, "tools": True}}, {"never": {"personal": True, "tools": False}}, {"connected": False}, {"current": [("k", {})]}])
def test_nobody_else_does(new_here, change):
    vars(new_here).update(change)
    assert runtime.begin_state() is None


def test_what_cannot_be_read_is_left_out_and_the_page_stands(new_here, monkeypatch):
    def broken():
        raise RuntimeError("unreadable")
    for name in ("personal_profile.get_effective_profile", "auto_choice.read", "image_build_worker.state"):
        monkeypatch.setattr("tools.dashboard." + name, broken)
    assert runtime.begin_state() == {"name": "", "figure": "", "wait": ""}


def test_a_card_starts_auto_on_the_assistant_they_connected_while_the_images_are_still_built(new_here):
    out = asyncio.run(runtime.start_with("personal", WISH, "me", ""))
    assert out["status"] == "ok"
    assert new_here.launched == [("personal", "getting-started", first_text.FIRST_WISH, None, "codex")]
    assert new_here.sent == [("personal", "auto-1@here", WISH, True)]


def test_what_keeps_it_from_starting_is_said_and_nothing_is_sent(new_here):
    new_here.fails = "session lifecycle queue is full"
    with pytest.raises(quiet.CantStart, match="Couldn\u2019t start Auto"):
        asyncio.run(runtime.start_with("personal", WISH, "me", ""))
    new_here.connected = False
    with pytest.raises(quiet.CantStart, match="No assistant is connected"):
        asyncio.run(runtime.start_with("personal", WISH, "me", ""))
    assert not new_here.sent


def test_it_gets_the_text_for_a_first_session_though_its_sentence_is_there_already(monkeypatch):
    rows = {"auto-1": {"launched_by": first_text.FIRST_WISH}, "auto-2": {"launched_by": first_text.FROM_THE_PAGE}}
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: rows.get(name))
    monkeypatch.setattr(dashboard_db, "launch_choices", lambda row: {})
    monkeypatch.setattr(first_text, "_wrote_here", lambda: True)
    monkeypatch.setattr(first_text, "_on_their_page", lambda: True)
    assert first_text.is_first(first_text.WORKSPACE, "auto-1") and not first_text.is_first(first_text.WORKSPACE, "auto-2")


@pytest.mark.parametrize("phase,age,state", [
    ("waiting_image", 3000, {"state": "starting", "wait": "Preparing sessions. About 10 minutes."}),        # longer than any other start takes
    ("requested", 5, {"state": "starting"}), ("requested", 3000, {"state": "has"})])
def test_a_start_that_waits_for_its_image_says_so_as_long_as_it_does(monkeypatch, phase, age, state):
    import time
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
