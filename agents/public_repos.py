"""Whether GitHub hands a repository to anybody, without a sign-in.

Only GitHub knows. The check of what a workspace needs asks it before it says
that a token is missing, and a session's start tells what it saw. Asked is only
for repositories that a workspace's own rows name, with no sign-in of this
computer's (workspace_manager._no_sign_in_env). An answer holds for an hour;
no answer is kept as none.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import time
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait

logger = logging.getLogger(__name__)

#: How long an answer holds, and how long GitHub has for one.
HOLDS_S, ASKED_S = 3600.0, 5.0
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._][A-Za-z0-9._-]*")

_lock = threading.Lock()
_answers: dict[str, tuple[bool, float]] = {}
_asked: dict[str, Future] = {}
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="public-repos")


def saw(slug: str, public: bool) -> None:
    """What a real fetch of ``owner/name`` without a sign-in has shown just now."""
    with _lock:
        _answers[slug.lower()] = (public, time.monotonic())


def ask(slugs: Iterable[str], *, within: float) -> dict[str, bool | None]:
    """``{slug: public}`` for each ``owner/name``: True, False where GitHub
    wants a sign-in, None where no answer came *within* that many seconds. A
    late one is there for the next question."""
    slugs = set(slugs)
    waiting = []
    with _lock:
        for slug in {s.lower() for s in slugs if _SLUG.fullmatch(s)}:
            held = _answers.get(slug)
            if held is not None and time.monotonic() - held[1] < HOLDS_S:
                continue
            _answers.pop(slug, None)
            if slug not in _asked:
                _asked[slug] = _pool.submit(_ask_and_keep, slug)
            waiting.append(_asked[slug])
    if waiting:
        wait(waiting, timeout=within)
    with _lock:
        return {slug: _answers.get(slug.lower(), (None,))[0] for slug in slugs}


def _ask_and_keep(slug: str) -> None:
    try:
        public = _ask_github(slug)
        if public is not None:
            saw(slug, public)
    except Exception:  # noqa: BLE001 — no answer is one of the answers
        logger.warning("whether %s is public could not be asked", slug, exc_info=True)
    finally:
        with _lock:
            _asked.pop(slug, None)


def _ask_github(slug: str) -> bool | None:
    from agents import workspace_manager as wm

    try:
        wm._run_git(["ls-remote", f"https://github.com/{slug}.git", "HEAD"],
                    timeout=ASKED_S, env=wm._no_sign_in_env())
    except wm.WorkspaceError as exc:
        return False if wm.sign_in_wanted(exc) else None
    return True
