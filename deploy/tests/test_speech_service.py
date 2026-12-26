"""The voice service (deploy/speech): one door, one sentence at a time, the card given back."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anyio
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "deploy" / "speech"), str(ROOT / "deploy" / "tests")]
serve = pytest.importorskip("serve")
from starlette.testclient import TestClient  # noqa: E402


@pytest.fixture
def log(tmp_path, monkeypatch):
    path = tmp_path / "log"
    path.touch()
    monkeypatch.setenv("FAKE_VOICE_LOG", str(path))
    return path


@pytest.fixture
def client(log):
    with TestClient(serve.app("fake_voices:Fake")) as c:
        yield c


def say(client, text="one two three", voice="walt", **more):
    return client.post("/v1/audio/speech", json={"input": text, "voice": voice, **more})


def state(client):
    return client.get("/health").json()["state"]


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_text_in_sound_out_and_the_model_stays_for_the_next(client, log):
    assert state(client) == "asleep"
    r = say(client)
    assert (r.status_code, r.headers["content-type"], r.headers["x-sample-rate"]) == (200, "audio/pcm", "24000")
    assert r.content == b"\x00" * 480 + b"\x01" * 480 + b"\x02" * 480
    assert state(client) == "ready"
    assert say(client, voice="pip").status_code == 200
    assert log.read_text().count("loaded") == 1


@pytest.mark.parametrize("body", [
    {}, [], {"input": "x"}, {"voice": "walt"}, {"input": " ", "voice": "walt"}, {"input": "x" * 801, "voice": "walt"},
    {"input": "x", "voice": "../walt"}, {"input": "x", "voice": ["walt"]}, {"input": "x", "voice": "walt", "response_format": "mp3"},
    {"input": "x", "voice": "walt", "ref_audio": "/etc/passwd"}, {"input": "x", "voice": "walt", "references": [{"audio_path": "x"}]},
])
def test_nothing_else_is_taken_least_of_all_a_recording(client, log, body):
    assert client.post("/v1/audio/speech", json=body).status_code == 400
    assert not log.read_text()                      # nothing was even loaded for it


def test_a_model_that_fails_or_dies_is_told_and_the_next_sentence_is_said(client, caplog):
    with caplog.at_level(logging.INFO):
        assert say(client, "fail").status_code == 503
        assert say(client, "crash").status_code == 503
        assert state(client) == "asleep"
        assert say(client).status_code == 200
    assert "secret" not in caplog.text and "one two three" not in caplog.text


def test_a_model_that_hangs_is_ended(client, monkeypatch):
    monkeypatch.setattr(serve, "PIECE_S", 0.3)
    assert say(client, "stuck").status_code == 503
    assert state(client) == "asleep"


def test_a_model_that_does_not_load_says_so():
    with TestClient(serve.app("fake_voices:Broken")) as c:
        assert c.post("/wake").status_code == 503
        r = say(c)
        assert (r.status_code, r.json()["error"]) == (503, "The voice could not be loaded.")
        assert state(c) == "asleep"


def test_wake_loads_it_before_there_is_anything_to_say(client):
    assert client.post("/wake").json() == {"state": "ready"}


def test_the_card_is_given_back_when_nobody_speaks(log, monkeypatch):
    monkeypatch.setattr(serve, "IDLE_S", 0.4)
    with TestClient(serve.app("fake_voices:Fake")) as c:
        say(c)
        pid = int(log.read_text().split()[1])
        deadline = time.time() + 5
        while state(c) != "asleep" and time.time() < deadline:
            time.sleep(0.05)
        assert state(c) == "asleep" and not alive(pid)
        assert say(c).status_code == 200
        assert log.read_text().count("loaded") == 2


async def _leave(app_, words):
    """What serve does when the browser is gone: the answer's body is closed."""
    speaker = app_.state.speaker
    pieces = speaker.say(" ".join(["w"] * words), "walt")
    await anext(pieces)
    await pieces.aclose()
    return speaker


def test_a_caller_that_leaves_ends_its_sentence(client, log):
    speaker = client.portal.call(_leave, client.app, 200)
    assert log.read_text().count("piece") < 20
    assert speaker.state == "ready"
    assert say(client, "a b").content == b"\x00" * 480 + b"\x01" * 480      # nothing of the old one in the new


def test_one_at_a_time_and_a_long_queue_is_refused(client):
    client.post("/wake")
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda _: say(client, "a b c d e f g h i j"), range(8)))
    codes = sorted(r.status_code for r in got)
    assert codes.count(200) >= 3 and set(codes) <= {200, 429}
    assert all(r.content == b"".join(bytes([i]) * 480 for i in range(10)) for r in got if r.status_code == 200)


def test_every_voice_ships_with_its_recording_and_the_words_of_it():
    assert list(serve.VOICES) == ["walt", "june", "pip", "gus", "hazel"]
    for v in serve.VOICES.values():
        assert (ROOT / "deploy/speech/voices" / v["file"]).stat().st_size > 50_000 and v["text"]


def test_the_dictation_check_tells_worse_from_what_differs_by_itself():
    import beside_dictation as b
    text = [f"w{i}" for i in range(60)]
    alone = (text, [i * 0.4 for i in range(60)])
    late = lambda s: (text, [i * 0.4 + s for i in range(60)])  # noqa: E731
    calm = b.compare(alone, late(0.1))
    assert b.verdict(calm, b.compare(alone, late(0.2))) == []
    assert "words come later" in b.verdict(calm, b.compare(alone, late(0.6)))[0]
    lost = b.compare(alone, (text[:30] + text[36:], [i * 0.4 for i in range(54)]))
    assert "lost" in b.verdict(calm, lost)[0]
    one_gap = (text, [i * 0.4 + (3 if i > 50 else 0) for i in range(60)])
    assert "much later" in b.verdict(calm, b.compare(alone, one_gap))[0]


async def _interrupt(app_, pause, web):
    """Somebody talks over it: their answer is given up while the next piece is awaited, as Starlette does it."""
    speaker = app_.state.speaker

    async def listen():
        async for _ in speaker.say(" ".join(["w"] * 300), "walt"):
            pass
    if web:                                    # a browser that goes: every await in there is cancelled, also while tidying up
        with anyio.move_on_after(pause):
            await listen()
    else:
        heard = asyncio.create_task(listen())
        await asyncio.sleep(pause)
        heard.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heard
    begun = time.monotonic()
    said = b"".join([p async for p in speaker.say("a b", "walt")])
    return speaker.process.pid, said, time.monotonic() - begun


@pytest.mark.parametrize("web", [False, True])
@pytest.mark.parametrize("engine", ["Fake", "Quick"])
def test_interrupted_a_hundred_times_it_goes_on_at_once_in_the_same_process(log, engine, web):
    with TestClient(serve.app("fake_voices:" + engine)) as c:
        c.post("/wake")
        got = [c.portal.call(_interrupt, c.app, (i % 7) * 0.004, web) for i in range(100)]
    assert len({pid for pid, _, _ in got}) == 1
    assert {said for _, said, _ in got} == {b"\x00" * 480 + b"\x01" * 480}
    assert max(took for _, _, took in got) < 1.0


async def _hush_in_the_middle(app_):
    speaker, got = app_.state.speaker, []
    async for piece in speaker.say(" ".join(["w"] * 200), "walt"):
        got.append(piece)
        if len(got) == 3:
            speaker.hush()
    return len(got)


def test_somebody_dictates_and_it_is_silent_at_once_and_for_a_while(client, monkeypatch, log):
    monkeypatch.setattr(serve, "QUIET_S", 0.6)
    client.post("/wake")
    assert client.portal.call(_hush_in_the_middle, client.app) <= 6
    made = log.read_text().count("piece")
    r = say(client)
    assert (r.status_code, r.json()["error"]) == (409, "Somebody is dictating.")
    assert log.read_text().count("piece") == made
    time.sleep(0.7)
    assert say(client, "a b").content == b"\x00" * 480 + b"\x01" * 480


def test_it_does_not_load_while_somebody_dictates(client, monkeypatch, log):
    monkeypatch.setattr(serve, "QUIET_S", 0.6)
    client.post("/hush")
    begun = time.monotonic()
    assert client.post("/wake").status_code == 200              # it waited
    assert time.monotonic() - begun > 0.5
    assert log.read_text().count("loaded") == 1


async def _die_then_say(app_):
    speaker = app_.state.speaker
    os.kill(speaker.process.pid, 9)
    speaker.process.join(5)
    speaker.process.is_alive = lambda: True             # it died a moment after somebody looked
    try:
        return [p async for p in speaker.say("a", "walt")]
    except serve.Unavailable:
        return speaker.state


def test_a_model_that_dies_just_before_a_sentence(client):
    client.post("/wake")
    assert client.portal.call(_die_then_say, client.app) == "asleep"
    assert say(client, "a").status_code == 200


def test_the_dictation_check_says_which_words_differ():
    import beside_dictation as b
    assert b.changed("the train leaves at nine".split(), "the train leaves at nine".split()) == []
    assert b.changed("good morning the train".split(), "the train now".split()) == [
        "at word 1: good morning -> (nothing)", "at word 5: (nothing) -> now"]
