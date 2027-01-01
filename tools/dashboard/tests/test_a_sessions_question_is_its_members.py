"""What a vote or a refresh sends into a session comes from this member's own
rows. The store, the ledger and the signatures are the real ones."""
from __future__ import annotations

import asyncio
import logging

import pytest

from tools.dashboard import notifications_actions, notifications_settings as ns
from tools.dashboard.settings_mediator import Services
from tools.dashboard.settings_mediator.loop import _HANDLERS, RegisteredAction, _dispatch_event
from tools.dashboard.tests.test_a_members_own_addresses import ORG, org  # noqa: F401

VOTE, REFRESH = ns.ASK_VOTE_SET_ID, ns.ASK_REFRESH_SET_ID


@pytest.fixture
def said(org, monkeypatch):  # noqa: F811
    """What reaches a session after this member's click, as the running loop sends it."""
    for set_id, handler in ((VOTE, notifications_actions.deliver_vote_ping),
                            (REFRESH, notifications_actions.deliver_refresh_ping)):      # other tests empty the list
        monkeypatch.setitem(_HANDLERS, set_id, [RegisteredAction(set_id=set_id, name=set_id, fn=handler, org=None)])

    def ask(who, text, key="auto-a"):
        org.write(who, ns.SESSION_ASK_SET_ID, key, {"session_id": key, "normal": text, "revision_seq": 1},
                  revision=ns.SESSION_ASK_LATEST_REVISION)

    def click(who, set_id, name="ann"):
        if set_id == VOTE:
            org.write(who, VOTE, "auto-a:op", {"ask_id": "auto-a", "direction": "up", "voter_id": name})
        else:
            org.write(who, REFRESH, "auto-a", {"ask_id": "auto-a", "target_revision": 1, "requested_by": name})

    def after(set_id):
        sent = []

        class Recorder:
            async def send(self, *, target, kind, body):
                sent.append((target, body["text"], body["from"].removeprefix("dashboard:")))

        async def session_send(*_a):
            raise AssertionError("not this way")

        asyncio.run(_dispatch_event(
            {"set_id": set_id, "org": ORG, "key": "auto-a:op" if set_id == VOTE else "auto-a"},
            Services(session_send=session_send, log=logging.getLogger("t"), crosstalk=Recorder())))
        return sent

    org.ask, org.click, org.after = ask, click, after
    return org


@pytest.mark.parametrize("set_id", [VOTE, REFRESH])
def test_another_members_question_is_not_sent(said, set_id):
    said.ask(said.ann, "MINE")
    said.ask(said.bob, "THEIRS")                       # the same session, newer
    said.click(said.ann, set_id)
    [(target, text, _)] = said.after(set_id)
    assert target == "auto-a" and "MINE" in text and "THEIRS" not in text


@pytest.mark.parametrize("set_id", [VOTE, REFRESH])
def test_a_question_only_another_member_wrote_sends_nothing(said, set_id):
    said.ask(said.bob, "THEIRS")
    said.click(said.ann, set_id)
    assert said.after(set_id) == []
    said.ask(said.ann, "MINE")
    assert "MINE" in said.after(set_id)[0][1]


@pytest.mark.parametrize("set_id", [VOTE, REFRESH])
def test_another_members_click_is_not_ours(said, set_id):
    said.ask(said.ann, "MINE")
    said.click(said.bob, set_id, name="bob")
    assert said.after(set_id) == []
    said.click(said.ann, set_id)
    said.click(said.bob, set_id, name="bob")           # the same key, newer
    assert [who for _t, _x, who in said.after(set_id)] == ["ann"]
