"""Auto is silent while somebody dictates (voice_hush.py)."""
import asyncio
import math
from array import array

import pytest

from tools.dashboard.voice_hush import Hush


def tone(level, ms=100):
    return array("h", [int(level * math.sin(i / 5)) for i in range(16 * ms)]).tobytes()


@pytest.fixture
def told(monkeypatch):
    calls = []
    monkeypatch.setattr(Hush, "_tell", lambda self: calls.append(self.url))
    return calls


def run(frames, url="http://speech:8880/", pause=0.0):
    async def go():
        h, said = Hush(url), []
        for f in frames:
            said.append(h.heard(f))
            await asyncio.sleep(pause)
        await asyncio.gather(*h.tasks)
        return said
    return asyncio.run(go())


def test_speech_is_told_within_two_pieces_and_not_for_each_one(told):
    assert run([tone(6000)] * 10) == [False] + [True] * 9
    assert told == ["http://speech:8880"]


def test_it_is_told_again_while_somebody_goes_on(told):
    run([tone(6000)] * 12, pause=0.1)
    assert len(told) == 2


@pytest.mark.parametrize("frames", [[tone(150)] * 20, [tone(20000, 20)] + [tone(50)] * 10, [b"", b"x", None, "text"]])
def test_a_quiet_room_a_click_or_nonsense_is_no_speech(told, frames):
    assert not any(run(frames)) and not told


def test_without_the_service_nothing_is_looked_at(told, monkeypatch):
    monkeypatch.delenv("SPEECH_URL", raising=False)
    assert not any(run([tone(6000)] * 5, url=None)) and not told


def test_a_service_that_does_not_answer_costs_dictation_nothing():
    assert run([tone(6000)] * 3, url="http://127.0.0.1:9")[-1] is True


def test_whatever_fails_in_there_the_piece_goes_on_and_it_is_said_once(told, monkeypatch, caplog):
    def broken(self, pcm):
        raise RuntimeError("anything")
    monkeypatch.setattr(Hush, "_heard", broken)
    assert run([tone(6000)] * 5) == [False] * 5
    assert len(caplog.records) == 1


def test_outside_of_a_running_loop_it_fails_quietly_too(told):
    h = Hush("http://speech:8880")
    assert [h.heard(tone(6000)) for _ in range(3)] == [False] * 3


def test_it_is_silent_when_the_microphone_opens_before_anybody_spoke(told):
    async def go(url):
        h = Hush(url)
        h.opened()
        await asyncio.gather(*h.tasks)
    asyncio.run(go("http://speech:8880"))
    assert len(told) == 1
    asyncio.run(go(""))
    assert len(told) == 1
    Hush("http://speech:8880").opened()                       # no loop: said, not raised
