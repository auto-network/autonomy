"""Does dictation suffer while Auto speaks? Run in the dashboard container, when nobody dictates.

The same recording is played to `whisper` three times, at the speed of speech,
as a browser would send it: alone, beginning in the middle of a sentence of the
voice, which tries to go on all the time, and alone again. The two runs alone
show how much it differs by itself. With --not-hushed nobody tells the voice to
be silent, as they would without voice_hush.py.
"""
from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import re
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
FRAME_S = 0.1
TEXT = ("Good morning. The train leaves at a quarter past nine, so there is time for a second cup of coffee. "
        "Bring a warm coat, because the wind at the harbor is colder than it looks from the window. "
        "The library closes early today. If you want that book about bridges, call them before noon and ask them to keep it. "
        "Afterwards we could walk along the river, and buy bread, apples and a bit of cheese for the evening.")    # what dictation.wav says
SAY = ("The road along the lake is open again, and the ferry goes every half hour. If it rains, take the train. "
       "There is a small bakery at the station, and they keep the last loaf for people who ask. I would leave before eight.")


def words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]", " ", text.lower()).split()


async def dictate(url: str, pcm: bytes, rate: int, hush=None) -> tuple[list[str], list[float]]:
    """The words in the end, and for the n-th word the second at which n words stood there."""
    from tools.dashboard.voice_whisperlive import WHISPERLIVE_MODEL, WhisperLiveClient
    finals: list[str] = []
    seen: list[float] = []
    errors: list[str] = []
    begun = 0.0

    def note(partial: str) -> None:
        n = len(words(" ".join([*finals, partial])))
        while len(seen) < n:
            seen.append(time.monotonic() - begun)

    async def partial(text: str) -> None:
        note(text)

    async def final(text: str) -> None:
        finals.append(text)
        note("")

    async def error(text: str) -> None:
        errors.append(text)

    client = WhisperLiveClient(url=url, uid=f"beside-{time.time_ns()}", model=WHISPERLIVE_MODEL,
                               on_partial=partial, on_final=final, on_error=error)
    if hush is not None:
        hush.opened()                                         # as voice_transport does when a microphone is switched on
    await client.connect_and_wait_ready(ready_timeout=60)
    last = [""]
    client.on_partial = lambda text: (last.__setitem__(0, text), partial(text))[1]
    try:
        begun, step = time.monotonic(), int(rate * FRAME_S) * 2
        for i, at in enumerate(range(0, len(pcm), step)):
            await asyncio.sleep(max(0.0, begun + i * FRAME_S - time.monotonic()))
            if hush is not None:
                hush.heard(pcm[at:at + step])
            await client.send_audio(pcm[at:at + step])
        for _ in range(60):                                   # silence, so that the last sentence is finished
            await client.send_audio(b"\0" * step)
            await asyncio.sleep(FRAME_S)
    finally:
        await client.close()
    if errors:
        raise SystemExit("dictation reported: " + errors[0])
    text = words(" ".join(finals))
    tail = words(last[0])
    if tail and text[-len(tail):] != tail:                    # never made final: it stood on the screen all the same
        text += tail
    return text, seen


class Talking(threading.Thread):
    """The voice, one sentence after the other until told to stop."""

    def __init__(self, url: str) -> None:
        super().__init__(daemon=True)
        self.url, self.over, self.sentences, self.refused, self.failed = url, threading.Event(), 0, 0, ""
        self.last = time.monotonic()                          # when the last piece of sound came

    def run(self) -> None:
        try:
            while not self.over.is_set():
                body = json.dumps({"input": SAY, "voice": "walt"}).encode()
                ask = urllib.request.Request(self.url + "/v1/audio/speech", body, {"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(ask, timeout=120) as answer:
                        while answer.read(4096) and not self.over.is_set():
                            self.last = time.monotonic()
                    self.sentences += 1
                except urllib.error.HTTPError as exc:
                    if exc.code != 409:
                        raise
                    self.refused += 1                         # somebody dictates
                    time.sleep(0.1)
        except Exception as exc:  # noqa: BLE001 - told at the end
            self.failed = f"{type(exc).__name__}: {exc}"


async def _silent_after(talk: Talking, begun: float) -> float:
    """When the voice first gave no sound for a second."""
    while time.monotonic() - talk.last < 1.0:
        await asyncio.sleep(0.05)
    return talk.last - begun


def compare(alone: tuple, other: tuple) -> dict:
    same = difflib.SequenceMatcher(None, alone[0], other[0], autojunk=False).ratio()
    later = [b - a for a, b in zip(alone[1], other[1])] or [0.0]
    later.sort()
    text = words(TEXT)
    lost = len(text) - sum(b.size for b in difflib.SequenceMatcher(None, text, other[0], autojunk=False).get_matching_blocks())
    return {"same words": round(same, 3), "of the text missing": lost, "later, median s": round(statistics.median(later), 2),
            "later, 95 of 100 s": round(later[int(len(later) * 0.95) - 1], 2)}


def changed(alone: list[str], other: list[str]) -> list[str]:
    """Where the words differ: 'at word 12: quarter past -> (nothing)'. The recording is the service's own, so they may be shown."""
    parts = difflib.SequenceMatcher(None, alone, other, autojunk=False).get_opcodes()
    return [f"at word {a + 1}: {' '.join(alone[a:b]) or '(nothing)'} -> {' '.join(other[c:d]) or '(nothing)'}"
            for kind, a, b, c, d in parts if kind != "equal"]


def verdict(by_itself: dict, beside: dict) -> list[str]:
    """What got worse beyond what dictation differs by itself; empty is good."""
    out = []
    if beside["of the text missing"] > by_itself["of the text missing"]:
        out.append(f"words of the text are missing: {beside['of the text missing']}, by itself {by_itself['of the text missing']}")
    if beside["later, median s"] > max(0.0, by_itself["later, median s"]) + 0.3:
        out.append(f"words come later: {beside['later, median s']} s in the middle")
    if beside["later, 95 of 100 s"] > max(0.0, by_itself["later, 95 of 100 s"]) + 1.0:
        out.append(f"some words come much later: {beside['later, 95 of 100 s']} s")
    return out


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--whisper", default="ws://whisper:9090")
    ap.add_argument("--speech", default="http://speech:8880")
    ap.add_argument("--sound", default=str(HERE / "dictation.wav"))
    ap.add_argument("--not-hushed", action="store_true")
    a = ap.parse_args()
    with wave.open(a.sound) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000), "16 kHz mono, 16 bit"
        pcm, rate = w.readframes(w.getnframes()), w.getframerate()
    first = await dictate(a.whisper, pcm, rate)
    print(f"alone: {len(first[0])} words", flush=True)
    talk = Talking(a.speech)
    urllib.request.urlopen(urllib.request.Request(a.speech + "/wake", b"", method="POST"), timeout=120).read()
    talk.start()
    await asyncio.sleep(1)
    from tools.dashboard.voice_hush import Hush
    begun = time.monotonic()
    watch = asyncio.create_task(_silent_after(talk, begun))
    beside = await dictate(a.whisper, pcm, rate, None if a.not_hushed else Hush(a.speech))
    still = talk.is_alive()
    talk.over.set()
    print(f"beside the voice: {len(beside[0])} words; it began {talk.sentences} sentences and was refused {talk.refused} times", flush=True)
    print(f"the voice was silent {await watch:.2f} s after dictation began" if not a.not_hushed else "the voice was not told to be silent", flush=True)
    if talk.failed or not still:
        print("THE VOICE STOPPED, so nothing was shown:", talk.failed)
        return 2
    await asyncio.to_thread(talk.join, 30)
    again = await dictate(a.whisper, pcm, rate)
    by_itself, with_it = compare(first, again), compare(first, beside)
    print("alone again     ", by_itself)
    print("beside the voice", with_it)
    for name, run in (("alone", first), ("beside the voice", beside), ("alone again", again)):
        print(f"{name}: {len(run[0])} words, the text has {len(words(TEXT))};", "; ".join(changed(words(TEXT), run[0])) or "exactly the text")
    worse = verdict(by_itself, with_it)
    print("DICTATION SUFFERS: " + "; ".join(worse) if worse else "DICTATION DOES NOT SUFFER")
    return 1 if worse else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
