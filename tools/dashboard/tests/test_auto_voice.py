"""Auto's page speaks its answers (auto_voice.py): for the person at this dashboard, once, or not at all."""
import logging

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import auto_choice, auto_voice
from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind as Kind


class Service:
    """The voice service as the dashboard sees it."""

    def __init__(self):
        self.asked, self.status, self.away, self.closed = [], 200, False, 0

    async def __call__(self, request):
        if self.away:
            raise httpx.ConnectError("nobody there")
        self.asked.append((request.method, request.url.path, request.content))
        if request.url.path == "/health":
            return httpx.Response(200, json={"state": "asleep", "voices": ["walt", "pip"]})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "Somebody is dictating."})
        service = self

        class Sound(httpx.AsyncByteStream):
            async def __aiter__(self):
                for i in range(3):
                    yield bytes([i]) * 480

            async def aclose(self):
                service.closed += 1
        return httpx.Response(200, stream=Sound(), headers={"content-type": "audio/pcm"})

    def said(self):
        import json
        return [json.loads(c) for m, p, c in self.asked if p == "/v1/audio/speech"]


@pytest.fixture
def service(monkeypatch):
    s = Service()
    monkeypatch.setenv("SPEECH_URL", "http://speech:8880/")
    monkeypatch.setattr(auto_voice, "_client", lambda: httpx.AsyncClient(base_url="http://speech:8880", transport=httpx.MockTransport(s)))
    monkeypatch.setattr(auto_voice, "_looked", (float("-inf"), []))
    auto_voice._said.clear()
    return s


@pytest.fixture
def mine(monkeypatch):
    kept = {"figure": "", "voice": "pip", "aloud": True}
    monkeypatch.setattr(auto_choice, "read", lambda: dict(kept))
    return kept


def client(monkeypatch, kind=Kind.OPERATOR_COOKIE):
    monkeypatch.setattr(auto_voice.api_auth, "principal_from_request", lambda r: ApiPrincipal(kind, subject="x"))
    return TestClient(Starlette(routes=auto_voice.routes))


def say(c, text="It ran this morning.", answer="msg:s7@tag:1/0", **more):
    return c.post("/api/auto/say", json={"text": text, "answer": answer, **more})


TOLD = {"end": "spoken", "why": "", "state": "running", "waited": 300, "ready": 320, "bytes": 1440, "played": 30}


@pytest.mark.parametrize("kind", [k for k in Kind if k is not Kind.OPERATOR_COOKIE])
def test_nobody_but_the_person_at_this_dashboard(monkeypatch, service, mine, kind):
    c = client(monkeypatch, kind)
    assert [c.get("/api/auto/voice").status_code, c.post("/api/auto/wake").status_code, say(c).status_code, c.post("/api/auto/told", json=TOLD).status_code] == [403] * 4
    assert not service.asked


def test_an_answer_is_said_in_the_voice_they_chose_and_once(monkeypatch, service, mine, caplog):
    c = client(monkeypatch)
    with caplog.at_level(logging.DEBUG):
        r = say(c)
    assert (r.status_code, r.headers["content-type"], len(r.content)) == (200, "audio/pcm", 1440)
    assert service.said() == [{"input": "It ran this morning.", "voice": "pip"}] and service.closed == 1
    assert say(c).status_code == 204, "another open page of theirs"
    assert say(c, again=True).status_code == 200, "they tapped the loudspeaker"
    assert "ran this morning" not in caplog.text


@pytest.mark.parametrize("why", ["off", "no service", "away", "dictating", "stuck"])
def test_when_it_cannot_speak_the_page_is_told_why(monkeypatch, service, mine, why):
    if why == "off":
        mine["aloud"] = False
    if why == "no service":
        monkeypatch.setenv("SPEECH_URL", "")
    service.away = why == "away"
    service.status = {"dictating": 409, "stuck": 503}.get(why, 200)
    c = client(monkeypatch)
    r = say(c)
    assert (r.status_code, r.content) == (204, b"")
    assert r.headers["X-Auto-Voice"] == {"off": "off", "dictating": "busy"}.get(why, "service")
    service.away, service.status = False, 200
    mine["aloud"] = True
    if why in ("dictating", "stuck"):
        assert say(c).status_code == 204, "nothing is said later instead"


def test_an_address_in_an_answer_is_not_spelled_out(monkeypatch, service, mine):
    c = client(monkeypatch)
    assert say(c, "Please open http://localhost:8098 in Safari.").status_code == 200
    assert say(c, "https://example.com/x", answer="msg:s7@tag:2/0").status_code == 200
    assert [s["input"] for s in service.said()] == ["Please open in Safari.", "It's on your page."]


def test_the_sound_is_not_packed_on_its_way(monkeypatch, service, mine):
    from starlette.middleware.gzip import GZipMiddleware
    monkeypatch.setattr(auto_voice.api_auth, "principal_from_request", lambda r: ApiPrincipal(Kind.OPERATOR_COOKIE, subject="x"))
    r = say(TestClient(GZipMiddleware(Starlette(routes=auto_voice.routes), minimum_size=0)))
    assert r.headers["content-encoding"] == "identity" and len(r.content) == 1440


def test_what_became_of_an_answer_stands_in_the_log(monkeypatch, caplog):
    c = client(monkeypatch)
    with caplog.at_level(logging.WARNING):
        r = c.post("/api/auto/told", json=TOLD, headers={"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) secret"})
    assert r.status_code == 204
    assert "spoken  on iPhone: first piece after 300 ms, output ready after 320 ms, 1440 bytes, played 30 ms, output running" in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize("more", [{"text": "x"}, {"end": "x"}, {"why": "It ran."}, {"state": "a\nb"}, {"waited": -1}, {"bytes": True}, {"played": "3"}, {"why": []}])
def test_and_nothing_but_fixed_words_and_numbers(monkeypatch, caplog, more):
    assert client(monkeypatch).post("/api/auto/told", json={**TOLD, **more}).status_code == 400
    assert not [r for r in caplog.records if r.name != "httpx"]       # that one is the test's own client, when an earlier test left its level low


def test_what_the_page_may_show(monkeypatch, service, mine):
    c = client(monkeypatch)
    assert c.get("/api/auto/voice").json() == {"here": True, "aloud": True}
    service.away = True
    monkeypatch.setattr(auto_voice, "_looked", (float("-inf"), []))
    assert c.get("/api/auto/voice").json() == {"here": False, "aloud": False}


def test_a_voice_this_computer_does_not_have_is_the_first(monkeypatch, service, mine):
    mine["voice"] = "hazel"
    say(client(monkeypatch))
    assert service.said()[0]["voice"] == "walt"


@pytest.mark.parametrize("body", [{}, {"text": "x"}, {"text": " ", "answer": "a"}, {"text": "x" * 801, "answer": "a"}, {"text": "x", "answer": "a b"},
                                  {"text": "x", "answer": "a", "voice": "walt"}, {"text": ["x"], "answer": "a"}])
def test_anything_else_is_refused(monkeypatch, service, mine, body):
    assert client(monkeypatch).post("/api/auto/say", json=body).status_code == 400
    assert not service.said()


def test_it_is_woken_only_where_it_is_wanted(monkeypatch, service, mine):
    with client(monkeypatch) as c:
        assert c.post("/api/auto/wake").status_code == 204
        c.portal.call(_settle)
        assert ("POST", "/wake", b"") in service.asked
        service.asked.clear()
        mine["aloud"] = False
        c.post("/api/auto/wake")
        c.portal.call(_settle)
    assert not [a for a in service.asked if a[1] == "/wake"]


async def _settle():
    import asyncio
    await asyncio.gather(*auto_voice._WAKING)
