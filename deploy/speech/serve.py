"""Auto's voice: text in, sound out, on this computer's own graphics card.

One door, the same for every model behind it:

    POST /v1/audio/speech  {"input": "Hello.", "voice": "walt"}
        -> 24 kHz mono 16-bit sound (audio/pcm), sent while it is being made
    POST /wake             load the model now, so that the first sentence is quick
    POST /hush             somebody dictates: be silent, now and for QUIET_S more
    GET  /health           {"state": "asleep" | "waking" | "ready" | "speaking", "voices": [...]}

What holds here:
- It is reachable inside the Compose project only. It keeps neither the text
  nor the sound, and writes neither into its log.
- A voice is one that ships in voices/. Nothing in a request can bring another
  one along, least of all a recording.
- The model lives in a process of its own. After IDLE_S without a sentence that
  process ends, and with it every byte it held on the card.
- Dictation comes first (tools/dashboard/voice_hush.py). While somebody speaks
  into it nothing is made here: a sentence under way ends, a new one is refused,
  and the model isn't loaded.
- One sentence at a time. A caller that goes away ends its sentence within one
  piece of sound.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import multiprocessing as mp
import os
import threading
import time
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

import engines

HERE = Path(__file__).resolve().parent
VOICES = {v["id"]: v for v in json.loads((HERE / "voices" / "voices.json").read_text())}
MAX_CHARS = 800                         # about a minute of speech
WAITING = 3                             # callers in the queue; the next one is refused
IDLE_S = float(os.environ.get("SPEECH_IDLE_SECONDS", "600"))
WAKE_S = float(os.environ.get("SPEECH_WAKE_SECONDS", "90"))
QUIET_S = 2.5                           # so long after the last /hush
PIECE_S = 30.0                          # no piece of sound takes longer; else the process is stuck
logger = logging.getLogger("speech")


class Unavailable(RuntimeError):
    """It can't speak now; the message is for whoever asked."""


class Hushed(Unavailable):
    """Somebody dictates; it can be asked again in a moment."""


class Speaker:
    """The process that holds the model, and who may use it."""

    def __init__(self, engine: str) -> None:
        self.engine = engine
        self.process = self.pipe = self.heard = self.stop = None
        self.state, self.used, self.waiting = "asleep", time.monotonic(), 0
        self.quiet_until = 0.0
        self.lock = asyncio.Lock()
        self._ctx = mp.get_context("spawn")

    def _listen(self, pipe, heard: asyncio.Queue) -> None:
        """The one reader of a process's pipe, for as long as that process
        lives. Whoever waits for a sound waits at the queue, so somebody who
        stops waiting takes nothing along."""
        loop = asyncio.get_running_loop()

        def read() -> None:
            with contextlib.suppress(RuntimeError):         # the service itself has ended
                try:
                    while True:
                        loop.call_soon_threadsafe(heard.put_nowait, pipe.recv())
                except (EOFError, OSError):
                    loop.call_soon_threadsafe(heard.put_nowait, (0, "gone", None))
            pipe.close()
        threading.Thread(target=read, daemon=True, name="speech-pipe").start()

    async def _next(self, timeout: float):
        """The next message of the process; Unavailable when it is gone or silent."""
        try:
            number, kind, what = await asyncio.wait_for(self.heard.get(), timeout)
        except TimeoutError:
            kind = "gone"
        if kind == "gone":
            await asyncio.to_thread(self.end)
            raise Unavailable("The voice stopped. Try again.")
        return number, kind, what

    async def _wake(self) -> None:
        if self.process is not None and self.process.is_alive():
            return
        while self.hushed:
            await asyncio.sleep(0.1)
        await asyncio.to_thread(self.end)
        self.state, begun = "waking", time.monotonic()
        self.pipe, theirs = self._ctx.Pipe()
        self.stop = self._ctx.Value("Q", 0)                  # sentences up to this number are over
        self.sentence = 0
        self.process = self._ctx.Process(target=engines.run, args=(self.engine, theirs, self.stop), daemon=True)
        self.process.start()
        theirs.close()                                       # so that its end is heard when it dies
        self.heard = asyncio.Queue()
        self._listen(self.pipe, self.heard)
        try:
            _, kind, what = await self._next(WAKE_S)
        except Unavailable as exc:
            raise Hushed("Somebody is dictating.") if self.hushed else exc
        if kind != "ready":
            await asyncio.to_thread(self.end)
            logger.error("the model did not load: %s", what)
            raise Unavailable("The voice could not be loaded.")
        self.state = "ready"
        logger.info("awake after %.1f s", time.monotonic() - begun)

    @property
    def hushed(self) -> bool:
        return time.monotonic() < self.quiet_until

    def hush(self) -> None:
        self.quiet_until = time.monotonic() + QUIET_S
        if self.state == "waking" and self.process is not None:
            self.process.kill()                                # loading uses the card as well; it begins again afterwards
        elif self.stop is not None:
            self.stop.value = self.sentence

    async def wake(self) -> None:
        async with self.lock:
            await self._wake()
            self.used = time.monotonic()

    async def say(self, text: str, voice: str):
        """Pieces of sound. The first is there before the answer begins, so a
        failure can still be told as one."""
        async with self.lock:
            await self._wake()
            self.state = "speaking"
            self.sentence = mine = self.sentence + 1
            try:
                if self.hushed:
                    raise Hushed("Somebody is dictating.")
                try:
                    self.pipe.send((mine, text, voice))
                except OSError as exc:                         # it died a moment ago
                    await asyncio.to_thread(self.end)
                    raise Unavailable("The voice stopped. Try again.") from exc
                while True:
                    number, kind, what = await self._next(PIECE_S)
                    if number != mine:
                        continue
                    if kind == "sound":
                        yield what
                        continue
                    if kind == "failed":
                        logger.error("a sentence failed: %s", what)
                        raise Unavailable("This could not be said.")
                    return
            finally:
                # Also when the caller is gone. Nothing is waited for here: what
                # is still on its way carries this sentence's number, and the
                # next one passes it over.
                if self.process is not None:
                    self.stop.value = mine
                    self.state = "ready"
                self.used = time.monotonic()

    def end(self) -> None:
        if self.process is not None:
            self.process.kill()                                # its pipe closes with it, and the reader goes
            self.process.join(5)
        self.process = self.pipe = None
        self.state = "asleep"

    async def rest_when_idle(self) -> None:
        while True:
            await asyncio.sleep(min(5.0, IDLE_S / 4))
            if self.process is not None and not self.lock.locked() and time.monotonic() - self.used > IDLE_S:
                async with self.lock:
                    if time.monotonic() - self.used > IDLE_S:
                        await asyncio.to_thread(self.end)
                        logger.info("asleep; the card is free")


def refuse(status: int, why: str) -> JSONResponse:
    return JSONResponse({"error": why}, status_code=status)


async def speech(request: Request):
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or set(body) - {"input", "voice", "response_format"}:
        return refuse(400, "input and voice, nothing else")
    text, voice = body.get("input"), body.get("voice")
    if body.get("response_format", "pcm") != "pcm":
        return refuse(400, "the sound is pcm")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_CHARS:
        return refuse(400, f"input is 1 to {MAX_CHARS} characters")
    if not isinstance(voice, str) or voice not in VOICES:
        return refuse(400, "voice is one of " + ", ".join(VOICES))
    speaker: Speaker = request.app.state.speaker
    if speaker.hushed:
        return refuse(409, "Somebody is dictating.")
    if speaker.waiting >= WAITING:
        return refuse(429, "others are waiting to be heard")
    speaker.waiting += 1
    pieces = speaker.say(text.strip(), voice)
    try:
        first = await anext(pieces, b"")
    except Unavailable as exc:
        return refuse(409 if isinstance(exc, Hushed) else 503, str(exc))
    finally:
        speaker.waiting -= 1

    async def sound():
        try:
            yield first
            async for piece in pieces:
                yield piece
        finally:
            await pieces.aclose()

    return StreamingResponse(sound(), media_type="audio/pcm",
                             headers={"X-Sample-Rate": str(engines.RATE), "Cache-Control": "no-store"})


async def wake(request: Request) -> JSONResponse:
    try:
        await request.app.state.speaker.wake()
    except Unavailable as exc:
        return refuse(409 if isinstance(exc, Hushed) else 503, str(exc))
    return JSONResponse({"state": request.app.state.speaker.state})


async def hush(request: Request) -> JSONResponse:
    request.app.state.speaker.hush()
    return JSONResponse({"seconds": QUIET_S})


async def health(request: Request) -> JSONResponse:
    return JSONResponse({"state": request.app.state.speaker.state, "voices": list(VOICES)})


def app(engine: str | None = None) -> Starlette:
    @contextlib.asynccontextmanager
    async def life(app_: Starlette):
        app_.state.speaker = Speaker(engine or os.environ.get("SPEECH_ENGINE", "qwen3"))
        rest = asyncio.create_task(app_.state.speaker.rest_when_idle())
        try:
            yield
        finally:
            rest.cancel()
            app_.state.speaker.end()

    return Starlette(lifespan=life, routes=[
        Route("/v1/audio/speech", speech, methods=["POST"]),
        Route("/wake", wake, methods=["POST"]),
        Route("/hush", hush, methods=["POST"]),
        Route("/health", health, methods=["GET"]),
    ])


if __name__ == "__main__":
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    uvicorn.run(app(), host="0.0.0.0", port=int(os.environ.get("SPEECH_PORT", "8880")), access_log=False)
