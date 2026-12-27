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
    text = b.words(b.TEXT)
    n = len(text)
    at = lambda s: [i * 0.4 + s for i in range(n)]  # noqa: E731
    alone = (text, at(0))
    calm = b.compare(alone, (text, at(0.1)))
    assert b.verdict(calm, b.compare(alone, (text, at(0.2)))) == []
    assert "words come later" in b.verdict(calm, b.compare(alone, (text, at(0.6))))[0]
    assert "missing: 6" in b.verdict(calm, b.compare(alone, (text[:30] + text[36:], at(0))))[0]
    # Two words too many when it was alone are none that the voice took away.
    chatty = (text + ["thank", "you"], at(0) + [n * 0.4, n * 0.4])
    assert b.verdict(b.compare(chatty, chatty), b.compare(chatty, alone)) == []
    one_gap = (text, [i * 0.4 + (3 if i > n - 10 else 0) for i in range(n)])
    assert "much later" in b.verdict(calm, b.compare(alone, one_gap))[0]


def test_the_dictation_check_says_which_words_differ():
    import beside_dictation as b
    assert b.changed("the train leaves at nine".split(), "the train leaves at nine".split()) == []
    assert b.changed("good morning the train".split(), "the train now".split()) == [
        "at word 1: good morning -> (nothing)", "at word 5: (nothing) -> now"]
