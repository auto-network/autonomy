"""A chat wrote to a session on another machine; that session's answer waits
for it where the chat lies. Both ends are the real dashboard app, only the
transport between them is in process (remote_loopback): the sender is "home",
the chat lies on "sjc-2"."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid

import pytest

from tools.dashboard import server, session_presence
from tools.dashboard import session_control_client as scc
from tools.dashboard.dao import auth_db, mcp_relay_db
from tools.dashboard.tests import remote_loopback as loop

FAR = "a1" * 32
THIRD = "c3" * 32
MACHINES = {"home": loop.CALLER_MACHINE, "sjc-2": FAR, "third": THIRD}
CHAT = "openai-session-1"


@pytest.fixture
def chat(monkeypatch, tmp_path):
    """The chat's handle; *grant* lets it exchange messages with a session."""
    monkeypatch.setattr(mcp_relay_db, "DB_PATH", tmp_path / "mcp.db")
    auth_db.init_db(tmp_path / "auth.db")
    ids = {pub: f"id-{name}" for name, pub in MACHINES.items()}
    monkeypatch.setattr(session_presence, "_active_roster", lambda: ids)
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {f"id-{name}": name for name in MACHINES})
    monkeypatch.setattr(session_presence, "local_machine", lambda: None)
    monkeypatch.setattr(server, "_deliverable", lambda _name: False)
    monkeypatch.setattr(server, "_crosstalk_auth", lambda _request: ("auto-1", None))
    monkeypatch.setattr(server, "_crosstalk_hidden", lambda *_a: False)
    loop.install(monkeypatch, server.app)
    mcp_relay_db.upsert_pending_session(CHAT)
    mcp_relay_db.approve_session(CHAT, autonomy_org="autonomy", level="read", expires_at=None)
    return mcp_relay_db.ensure_handle(CHAT)


def grant(target: str, *, expires_at: float | None = None) -> None:
    approval = f"approval-{uuid.uuid4()}"      # each request has its own
    mcp_relay_db.upsert_pending_crosstalk(CHAT, target, approval_id=approval)
    mcp_relay_db.settle_crosstalk(approval, status=mcp_relay_db.APPROVED, outcome="delivered", expires_at=expires_at)


def answer(handle: str, text: str = "here you are"):
    status, _headers, raw = asyncio.run(loop.http(
        server.app, "POST", "/api/crosstalk/send", body={"target": f"{handle}@sjc-2", "message": text}))
    return status, json.loads(raw)


@pytest.mark.parametrize("machine", ["home", "HOME", loop.CALLER_MACHINE, loop.CALLER_MACHINE[:12]])
def test_the_answer_waits_for_the_chat_however_it_named_the_machine(chat, machine):
    grant(f"auto-1@{machine}")
    status, said = answer(chat)
    assert status == 200 and (said["delivered"], said["queued"]) == (False, True)
    ((sender, text),) = [(m["sender_session"], m["message"]) for m in auth_db.collect_inbox(chat)]
    assert (sender, text) == ("auto-1@home", "here you are")
    assert auth_db.collect_inbox(chat) == []


@pytest.mark.parametrize("granted", [
    "auto-1",                       # the session of that name where the chat lies
    "auto-1@third", "auto-1@sjc-2", # on another machine
    "auto-2@home",                  # another session on the sender's
])
def test_a_grant_for_another_session_is_none_for_this_one(chat, granted):
    grant(granted)
    status, said = answer(chat)
    assert status == 403 and "no approved crosstalk channel" in said["error"]
    assert auth_db.collect_inbox(chat) == []


def test_a_grant_that_has_ended_is_none(chat):
    grant("auto-1@home", expires_at=time.time() - 1)
    assert answer(chat)[0] == 403
    grant("auto-1@home")
    mcp_relay_db.set_crosstalk_status(CHAT, "auto-1@home", mcp_relay_db.REVOKED)
    assert answer(chat)[0] == 403 and auth_db.collect_inbox(chat) == []


def test_nobody_of_that_name_is_said_with_a_sentence(chat):
    status, said = answer("ChatGPT-20200101-000000")
    assert status == 404 and said["error"] == "target session not found: ChatGPT-20200101-000000@sjc-2"


def test_another_member_reaches_no_chat_and_learns_of_none(chat, monkeypatch):
    from tools.dashboard import member_message_client as mmc

    grant("auto-1@home")
    monkeypatch.setattr(scc, "resolve_machine", lambda name, **_: None)
    monkeypatch.setattr(mmc, "resolve_target", lambda _name, _machine: {"machine_pub": FAR, "org": "o" * 8})
    known = asyncio.run(mmc.remote_crosstalk(chat, "theirs", "hi", from_session="auto-1", from_label="x"))
    unknown = asyncio.run(mmc.remote_crosstalk("ChatGPT-0", "theirs", "hi", from_session="auto-1", from_label="x"))
    assert known["refusal"] == unknown["refusal"] == scc.NO_SUCH_SESSION
    assert auth_db.collect_inbox(chat) == []


# ── the store refuses the row ────────────────────────────────────────────


@pytest.fixture
def full(monkeypatch):
    def refuse(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(auth_db, "insert_message", refuse)


def test_a_chats_message_that_cannot_be_kept_is_said_as_not_sent(chat, full):
    grant("auto-1@home")
    status, said = answer(chat)
    assert status == 502 and "not sent" in said["error"]
    grant("auto-1")                         # and where the chat lies on this machine
    status, _headers, raw = asyncio.run(loop.http(
        server.app, "POST", "/api/crosstalk/send", body={"target": chat, "message": "hi"}))
    assert status == 503 and "not sent" in json.loads(raw)["error"]


def test_a_message_that_is_in_the_session_is_delivered_whatever_the_log_does(chat, full, monkeypatch, caplog):
    there = []

    async def send(name, text):
        there.append((name, text))
    monkeypatch.setattr(server, "tmux_send", send)
    monkeypatch.setattr(server, "_deliverable", lambda _name: True)
    for target in ("auto-9", "auto-9@sjc-2"):
        status, _headers, raw = asyncio.run(loop.http(
            server.app, "POST", "/api/crosstalk/send", body={"target": target, "message": "hi"}))
        assert status == 200 and json.loads(raw)["delivered"] is True
    assert [name for name, _ in there] == ["auto-9", "auto-9"]
    assert "is missing in the message log" in caplog.text
