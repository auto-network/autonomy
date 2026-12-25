"""Whom an entry written on a mission is relayed to. The session comes from the
mission's record; a session's own token reaches whom it reaches by CrossTalk."""
import asyncio

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, crosstalk_delivery
from tools.dashboard.plugins.mission.entrypoints import api
from tools.dashboard.tests.test_who_sees_whose_sessions import LOCAL, THERE, VIEWERS, world  # noqa: F401


@pytest.fixture
def mission(world, monkeypatch):
    """``ask(who, seat, asked_by)`` writes a reply and a chat line; the sessions reached."""
    def ask(who, seat, asked_by=""):
        reached = []

        async def paste(name, text, **kw):
            reached.append(name)

        async def far(name, machine, text, **kw):
            if machine not in ("SJC", THERE):
                return {"ok": False, "refusal": "unknown-machine"}
            reached.append(f"{name}@{machine}")
            return {"ok": True}

        async def noted(*row):
            pass
        kind, subject, org = VIEWERS[who]
        world(who)                                        # the world's table without the row of the one who asks
        principal = api_auth.ApiPrincipal(kind, subject=subject, org=org)
        monkeypatch.setattr(crosstalk_delivery, "_tmux_session_exists", lambda n: n in LOCAL or not n.replace("-", "").isalnum())
        monkeypatch.setattr(crosstalk_delivery, "tmux_send", paste)
        monkeypatch.setattr(crosstalk_delivery, "note_delivered", noted)
        monkeypatch.setattr("tools.dashboard.member_message_client.remote_crosstalk", far)
        monkeypatch.setattr(api, "_owning_org", lambda request, mid: "alpha")
        monkeypatch.setattr(api.compose, "load_pillars", lambda org, mid: [{"pillar_id": "p", "coordinator_session": seat}])
        monkeypatch.setattr("tools.dashboard.dao.dashboard_db.session_exists", lambda n: True)
        monkeypatch.setattr(api.writes, "add_chat", lambda *a, **kw: ["kept"])

        class Stamp:
            def __init__(self, app):
                self.app = app

            async def __call__(self, scope, receive, send):
                if scope["type"] == "http":
                    scope.setdefault("state", {}).update(api_principal=principal, api_organization=org)
                await self.app(scope, receive, send)
        app = Starlette(routes=[
            Route("/r/{mission_id}/{pillar_id}/{item_id}", api._entry_route(
                lambda *a, **kw: {"kind": "question", "asked_by": asked_by}), methods=["POST"]),
            Route("/c/{mission_id}/{pillar_id}", api.post_chat, methods=["POST"])])
        app.add_middleware(Stamp)
        client = TestClient(app)
        answers = [client.post(path, json={"text": "do this"}) for path in ("/r/m/p/q", "/c/m/p")]
        assert all(r.status_code == 200 and r.json()["ok"] for r in answers)      # stored either way
        assert answers[1].json()["entries"] == ["kept"]
        return reached, [r.json() for r in answers]
    return ask


@pytest.mark.parametrize("who, target, arrives", [
    ("auto-a", "auto-a2", True), ("auto-a", "auto-b", False), ("auto-a", "auto-p", False), ("auto-m", "auto-b", False),
    ("operator", "auto-b", True), ("host-1", "auto-b", True), ("auto-a", "far-a@SJC", True), ("operator", "far-b@SJC", True)])
def test_the_coordinator_and_the_asker_are_reached_like_by_crosstalk(mission, who, target, arrives):
    reached, answers = mission(who, target)
    assert bool(reached) is arrives and all(a["relayed"] is arrives for a in answers), reached
    reached, answers = mission(who, "", asked_by=target)
    assert bool(reached) is arrives and answers[0]["asker_notified"] is arrives, reached


@pytest.mark.parametrize("who", ["auto-a", "operator"])
@pytest.mark.parametrize("target", ["auto-b:+0@foo", "auto-b:@0", "auto-b:+@1", "@0", ":@0", "auto-b*", "auto-b:0", "%0",
                                    "auto-b.-@foo", "auto-b.-1@foo"])
def test_a_seat_that_is_no_session_name_reaches_nobody(mission, who, target):
    assert mission(who, target)[0] == [] and mission(who, "", asked_by=target)[0] == []


@pytest.mark.parametrize("to, pasted, sent", [
    ("auto-b", ["auto-b"], []), ("auto-b.-@foo", [], ["auto-b.-@foo"]), ("auto-b.-1@foo", [], ["auto-b.-1@foo"]),
    ("far-b@SJC", [], ["far-b@SJC"])])
def test_an_address_with_a_machine_is_never_looked_for_here(monkeypatch, to, pasted, sent):
    here, there = [], []

    async def paste(name, text, **kw):
        here.append(name)

    async def far(name, machine, text, **kw):
        there.append(f"{name}@{machine}")
        return {"ok": True}

    async def noted(*row):
        pass
    monkeypatch.setattr(crosstalk_delivery, "_tmux_session_exists", lambda n: True)
    monkeypatch.setattr(crosstalk_delivery, "tmux_send", paste)
    monkeypatch.setattr(crosstalk_delivery, "note_delivered", noted)
    monkeypatch.setattr("tools.dashboard.member_message_client.remote_crosstalk", far)
    assert asyncio.run(crosstalk_delivery.deliver_from_chat("chat", to, "hello")) == {"delivered": True, "queued": False}
    assert (here, there) == (pasted, sent)
