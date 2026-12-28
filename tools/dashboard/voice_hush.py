"""Auto is silent while somebody dictates.

Dictation and Auto's voice share one graphics card, and dictation comes first:
beside a voice that spoke without a pause its words came half a second later. So whoever passes a microphone's sound on tells the `speech` service as
long as somebody is speaking. Without SPEECH_URL there is no such service, and
nothing is looked at.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
import urllib.request
from array import array

LOUD = 400              # of 32768: speech into a browser's microphone is well above, a quiet room below
SPOKEN_MS = 120.0       # so much of it, so that a click or a cough is none
AGAIN_S = 0.8           # the service forgets after 2.5 s (deploy/speech/serve.py)
logger = logging.getLogger(__name__)
_SOUND_AT = float("-inf")               # when a microphone's sound last came through this process


def dictating(within: float = 10.0) -> bool:
    """Whether a microphone is open here: its sound comes many times a second,
    also from a quiet room. What else wants the graphics card asks this."""
    return time.monotonic() - _SOUND_AT < within


class Hush:
    """One microphone. ``heard`` takes each piece of its 16 kHz 16-bit sound."""

    def __init__(self, url: str | None = None) -> None:
        self.url = (os.environ.get("SPEECH_URL", "") if url is None else url).rstrip("/")
        self.spoken = 0.0
        self.told = float("-inf")
        self.tasks: set[asyncio.Task] = set()
        self.failed = False                 # said once in the log

    def heard(self, pcm: bytes) -> bool:
        """Whether somebody is speaking; if so the service is told, and nobody
        waits for that. Whatever goes wrong here, the piece goes on to dictation."""
        global _SOUND_AT
        _SOUND_AT = time.monotonic()
        try:
            return self._heard(pcm)
        except Exception:  # noqa: BLE001 - see above
            if not self.failed:
                self.failed = True
                logger.warning("Auto may not be silent while somebody dictates", exc_info=True)
            return False

    def _heard(self, pcm: bytes) -> bool:
        if not self.url or not isinstance(pcm, (bytes, bytearray)) or len(pcm) < 2:
            return False
        sound = array("h", bytes(pcm[:len(pcm) // 2 * 2]))[::4]
        ms = len(pcm) / 32.0
        loud = sum(x * x for x in sound) / len(sound) > LOUD * LOUD
        self.spoken = min(300.0, self.spoken + ms) if loud else max(0.0, self.spoken - ms)
        if self.spoken < SPOKEN_MS:
            return False
        if time.monotonic() - self.told >= AGAIN_S:
            self._send()
        return True

    def opened(self) -> None:
        """The microphone was switched on: silent before the first word, not after it."""
        try:
            if self.url:
                self._send()
        except Exception:  # noqa: BLE001 - as in heard
            logger.warning("Auto may not be silent while somebody dictates", exc_info=True)

    def _send(self) -> None:
        task = asyncio.get_running_loop().create_task(asyncio.to_thread(self._tell))
        self.told = time.monotonic()
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _tell(self) -> None:
        try:
            urllib.request.urlopen(urllib.request.Request(self.url + "/hush", b"", method="POST"), timeout=1).close()
        except Exception as exc:  # noqa: BLE001 - dictation goes on without it
            logger.debug("the voice could not be told to be silent: %s", exc)
