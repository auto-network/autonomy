"""Auto's page speaks its answers, with the voice service of this computer (deploy/SPEECH.md).

For the person at this dashboard only: no session, no member of an organization
and no other computer comes through. The text goes to the service and the sound
back; neither is kept, and neither stands in a log. What became of an answer does: the
page tells it (``/told``), as numbers and fixed words. An answer is said once,
whichever of their open pages asks first. Without the service, or while it
can't speak, the answer here is 204, with the reason in ``X-Auto-Voice``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections import OrderedDict

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from tools.dashboard import api_auth, auto_choice, spoken

MAX_CHARS = 800                         # as the service has it; an answer of Auto's has at most 400
ANSWER_RE = re.compile(r"[\w:./@+-]{1,200}")
FIRST_VOICE = "walt"
SAID = 500                              # answers remembered as said
LOOK_S = 20.0
logger = logging.getLogger(__name__)

_said: OrderedDict[str, None] = OrderedDict()
_looked: tuple[float, list[str]] = (float("-inf"), [])


def url() -> str:
    return os.environ.get("SPEECH_URL", "").rstrip("/")


def _guard(request: Request) -> JSONResponse | None:
    if api_auth.principal_from_request(request).kind is api_auth.ApiPrincipalKind.OPERATOR_COOKIE:
        return None
    return JSONResponse({"error": "only the person at this dashboard"}, status_code=403)


def _client() -> httpx.AsyncClient:
    # No proxy of the environment: the service is inside the project.
    return httpx.AsyncClient(base_url=url(), timeout=httpx.Timeout(35.0, connect=1.0), trust_env=False)


async def voices() -> list[str]:
    """The voices this computer can speak with now; [] without the service."""
    global _looked
    if not url():
        return []
    if time.monotonic() - _looked[0] < LOOK_S:
        return _looked[1]
    try:
        async with _client() as c:
            r = await c.get("/health", timeout=1.5)
        got = [str(v) for v in r.json()["voices"]] if r.status_code == 200 else []
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        got = []
    _looked = (time.monotonic(), got)
    return got


def _once(answer: str, again: bool) -> bool:
    """Whether this one may be said: the first who asks has it."""
    if answer in _said and not again:
        return False
    _said[answer] = None
    while len(_said) > SAID:
        _said.popitem(last=False)
    return True


async def get_voice(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    there = await voices()
    mine = await asyncio.to_thread(auto_choice.read)
    return JSONResponse({"here": bool(there), "aloud": bool(there) and mine["aloud"]})


async def post_wake(request: Request) -> Response:
    """Somebody opened Auto's page: load the voice, so that the first answer needn't wait for it."""
    denied = _guard(request)
    if denied is not None:
        return denied
    if (await voices()) and (await asyncio.to_thread(auto_choice.read))["aloud"]:
        async def wake() -> None:
            try:
                async with _client() as c:
                    await c.post("/wake", timeout=120)
            except httpx.HTTPError:
                pass
        task = asyncio.create_task(wake())
        _WAKING.add(task)
        task.add_done_callback(_WAKING.discard)
    return Response(status_code=204)


_WAKING: set[asyncio.Task] = set()


def _silent(why: str, more: str = "") -> Response:
    logger.warning("auto voice: not given: %s %s", why, more)          # warnings are what this log keeps
    return Response(status_code=204, headers={"X-Auto-Voice": why})


ENDS = {"spoken", "cut", "failed", "skipped"}
WHYS = {"", "tap", "microphone", "left", "hidden", "newer", "said", "busy", "service", "silent", "nothing", "old", "elsewhere"}
STATES = {"none", "running", "suspended", "interrupted", "closed"}


async def post_told(request: Request) -> Response:
    """What became of an answer on the page. Fixed words and numbers only: nothing of what was said."""
    denied = _guard(request)
    if denied is not None:
        return denied
    try:
        b = await request.json()
    except ValueError:
        b = None
    if not (isinstance(b, dict) and set(b) == {"end", "why", "state", "waited", "ready", "bytes", "played"}
            and all(isinstance(b[k], str) for k in ("end", "why", "state")) and b["end"] in ENDS and b["why"] in WHYS and b["state"] in STATES
            and all(type(b[k]) is int and 0 <= b[k] < 10**8 for k in ("waited", "ready", "bytes", "played"))):
        return JSONResponse({"error": "what became of it"}, status_code=400)
    agent = request.headers.get("user-agent", "")
    device = next((d for d in ("iPhone", "iPad", "Macintosh", "Android", "Windows") if d in agent), "other")
    logger.warning("auto voice: %s %s on %s: first piece after %d ms, output ready after %d ms, %d bytes, played %d ms, output %s",
                   b["end"], b["why"], device, b["waited"], b["ready"], b["bytes"], b["played"], b["state"])
    return Response(status_code=204)


async def post_say(request: Request) -> Response:
    denied = _guard(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or set(body) - {"text", "answer", "again"}:
        return JSONResponse({"error": "text and answer"}, status_code=400)
    text, answer = body.get("text"), body.get("answer")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_CHARS or not isinstance(answer, str) or not ANSWER_RE.fullmatch(answer):
        return JSONResponse({"error": f"text of 1 to {MAX_CHARS} characters, and which answer it is"}, status_code=400)
    there, mine = await voices(), await asyncio.to_thread(auto_choice.read)
    if not there or not mine["aloud"]:
        return _silent("service" if mine["aloud"] else "off")
    if not _once(answer, body.get("again") is True):
        return _silent("said")
    voice = mine["voice"] if mine["voice"] in there else FIRST_VOICE if FIRST_VOICE in there else there[0]
    text = spoken.speakable(text) or "It's on your page."       # no address, path or id is ever spelled out
    c = _client()
    try:
        r = await c.send(c.build_request("POST", "/v1/audio/speech", json={"input": text, "voice": voice}), stream=True)
        if r.status_code != 200:                       # somebody dictates, others are waiting, or it can't speak
            await r.aclose()
            await c.aclose()
            return _silent("busy" if r.status_code in (409, 429) else "service", str(r.status_code))
    except httpx.HTTPError as exc:
        await c.aclose()
        return _silent("service", type(exc).__name__)
    except BaseException:
        await c.aclose()
        raise

    async def sound():
        try:
            async for piece in r.aiter_raw():
                yield piece
        except httpx.HTTPError:
            return
        finally:                                        # the page is gone or was silenced: the service stops as well
            await r.aclose()
            await c.aclose()

    # Said to be as it is, so that nobody packs it (server.py's GZipMiddleware): a packer holds back what should be heard now.
    return StreamingResponse(sound(), media_type="audio/pcm", headers={"Cache-Control": "no-store", "Content-Encoding": "identity"})


routes = [
    Route("/api/auto/voice", get_voice, methods=["GET"]),
    Route("/api/auto/wake", post_wake, methods=["POST"]),
    Route("/api/auto/say", post_say, methods=["POST"]),
    Route("/api/auto/told", post_told, methods=["POST"]),
]
