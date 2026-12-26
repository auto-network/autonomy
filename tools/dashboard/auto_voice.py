"""Auto's page speaks its answers, with the voice service of this computer (deploy/SPEECH.md).

For the person at this dashboard only: no session, no member of an organization
and no other computer comes through. The text goes to the service and the sound
back; neither is kept, and neither stands in a log. An answer is said once,
whichever of their open pages asks first. Without the service, or while it
can't speak, the answer here is 204: the page is as it is without a voice.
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

from tools.dashboard import api_auth, auto_choice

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
    if not there or not mine["aloud"] or not _once(answer, body.get("again") is True):
        return Response(status_code=204)
    voice = mine["voice"] if mine["voice"] in there else FIRST_VOICE if FIRST_VOICE in there else there[0]
    c = _client()
    try:
        r = await c.send(c.build_request("POST", "/v1/audio/speech", json={"input": text, "voice": voice}), stream=True)
        if r.status_code != 200:                       # somebody dictates, others are waiting, or it can't speak
            logger.info("the voice was asked and said %s", r.status_code)
            await r.aclose()
            await c.aclose()
            return Response(status_code=204)
    except httpx.HTTPError as exc:
        logger.info("the voice was asked and didn't answer: %s", type(exc).__name__)
        await c.aclose()
        return Response(status_code=204)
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

    return StreamingResponse(sound(), media_type="audio/pcm", headers={"Cache-Control": "no-store"})


routes = [
    Route("/api/auto/voice", get_voice, methods=["GET"]),
    Route("/api/auto/wake", post_wake, methods=["POST"]),
    Route("/api/auto/say", post_say, methods=["POST"]),
]
