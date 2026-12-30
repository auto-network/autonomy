"""The front page when nothing is happening (design 21534912): what is known of
an organization still stands there, and one sentence starts a session in it.

The session is started the way every other one is (server._create_session_from_
body), in a workspace that can run here, and the sentence is an ordinary message
to it from the overview (messages.py): it goes in once the session runs, and the
answer comes back to the page. Whether one can start is asked before they write,
so that nothing fails after the tap for a reason that was known.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from tools.data_paths import open_session_file

logger = logging.getLogger(__name__)
KEPT_S = 20.0
LATELY = 4
WAIT_S = 0.3                           # the page waits no longer for the first answer, or after a "no"
IMAGES_MIN = 10                        # what preparing the sessions takes on a new computer, as the set-up says it
#: Statuses written longer ago say nothing about now where nobody writes them any more.
OLD_S = 14 * 86400
NO_ASSISTANT = "No assistant is connected yet, so no session can start."
NO_WORKSPACE = "No workspace is ready here yet."


#: The set-up's own session, which puts the first question on the page (plugins/getting_started).
FIRST = "getting-started"
#: What a first session is called before it is about anything: its section, and the headline its text gives it.
FIRST_NAMES = (FIRST, "ready-to-help-you-begin")
FIRST_S = 5 * 60                       # from when it runs; after that it is said that nothing came
FIRST_DAY_S = 86400                    # from its start; later it is no first minute any more, however it stands


def running_since(row: dict) -> float:
    """When a session began to run: the first entry of its transcript with a
    time, which a restart of the dashboard doesn't change. Claude Code and Codex
    write a date there, Grok a number. 0: it has written nothing yet."""
    try:
        with open_session_file(row.get("jsonl_path") or "", encoding="utf-8") as f:
            for line in (x for _, x in zip(range(50), f)):
                try:
                    at = json.loads(line).get("timestamp")
                    if isinstance(at, (int, float)) and at > 0:
                        return at / 1000 if at > 1e11 else float(at)
                    if at:
                        return datetime.fromisoformat(str(at).replace("Z", "+00:00")).timestamp()
                except (ValueError, AttributeError):
                    continue                    # one line that can't be read says nothing about the next
    except (OSError, ValueError):
        pass
    return 0.0


def first_session(rows: list[dict], state: Callable[[dict], str], spoke: Callable[[set[str]], bool], now: float) -> dict | None:
    """The minute after the set-up: what the page says of the first session
    until its first question is there. ``{name, state}``: ready, it runs or
    starts; late, nothing came in FIRST_S; ended, or failed, before anything
    came. *rows*: the sessions of the person's own space on this computer.
    None once there is anything else to stand on: another session, a word to
    it, or a card of its own (*spoke*), and a day after its start. Its overview
    is none: it writes that first, and the question comes after it. Of two the
    first that is still there counts."""
    mine = sorted((r for r in rows if r.get("project") == FIRST), key=lambda r: r.get("created_at") or 0)
    if not mine or len(mine) < len(rows) or any(r.get("last_input_at") for r in mine) or spoke({r["tmux_name"] for r in mine}):
        return None
    mine = [r for r in mine if now - (r.get("created_at") or now) < FIRST_DAY_S]
    if not mine:
        return None
    there = [r for r in mine if state(r) in ("LAUNCHING", "ACTIVE")]
    if not there:
        last = mine[-1]
        return {"name": last["tmux_name"], "state": "failed" if state(last) == "FAILED" else "ended"} if state(last) in ("FAILED", "ENDED") else None
    it = there[0]
    since = running_since(it) or (it.get("created_at") or now) + FIRST_S       # it has written nothing: its start may take as long again
    return {"name": it["tmux_name"], "state": "late" if state(it) == "ACTIVE" and now - since >= FIRST_S else "ready"}


def headline(markdown: str) -> str:
    """The first heading of a session's overview, for the page; "" when it has none that fits."""
    for line in (markdown or "").splitlines():
        if line.startswith("# "):
            title = " ".join(line[2:].split())
            return title if len(title) <= 80 else ""
    return ""


class CantStart(RuntimeError):
    """In words for the operator."""


def lately(over: dict | None, projects: dict[str, dict], ago: Callable[[str], float]) -> list[dict]:
    """[{what, who, at, more}], newest first: what was finished, from the
    overview, or else what the projects' statuses say has changed."""
    out = []
    for x in ((over or {}).get("status") or {}).get("done") or []:
        out.append({"what": x.get("text") or "", "who": "", "at": x.get("at") or over.get("status_at") or "", "more": x.get("detail") or ""})
    if not out:
        for rec in projects.values():
            for x in (rec.get("status") or {}).get("changed") or []:
                out.append({"what": x.get("text") or "", "who": rec.get("name") or "", "at": x.get("at") or rec.get("status_at") or "", "more": x.get("detail") or ""})
    out = [x for x in out if x["what"] and x["at"] and ago(x["at"]) < OLD_S * 2]
    return sorted(out, key=lambda x: x["at"], reverse=True)[:LATELY]


def preparing_words(images: dict | None) -> str:
    """The set-up's words: on a new computer the sessions are prepared first; "" when they are. How
    long that takes is not said: nothing here knows how far it is."""
    if not images or images.get("state") not in ("building", "failed"):
        return ""
    if images["state"] == "failed":
        return str(images.get("reason") or "Couldn't prepare sessions.") + " Retrying\u2026"
    return "Preparing sessions\u2026"


def why_not_prepared(images: dict | None, now: float) -> str:
    """On a new computer the sessions are prepared first, for about ten minutes; "" when they are."""
    if not images or images.get("state") not in ("building", "failed"):
        return ""
    if images["state"] == "failed":
        return str(images.get("reason") or "Your sessions could not be prepared.")
    try:
        gone = (now - datetime.fromisoformat(images["started_at"]).astimezone(timezone.utc).timestamp()) / 60
    except (KeyError, TypeError, ValueError):
        return f"This computer gets ready for sessions, which takes about {IMAGES_MIN} minutes."
    left = round(IMAGES_MIN - gone)
    return "This computer gets ready for sessions, " + (f"about {left} minutes left." if left > 1 else "only a little longer.")


def plain_workspace(name: str, harness: str) -> dict:
    """The first workspace of an organization, as plain as Getting Started's:
    a container of its own, nothing of this computer in it, no secret."""
    return {"name": name, "description": "Made with the first session started on the front page.", "image": "autonomy-session-platform",
            "harness": harness, "working_dir": "/workspace/output", "network_host": False}


def refusing(found: Any) -> list:
    """What keeps a session from starting in the workspace: its blocking
    findings but those it starts without (a key of its environment, which the
    session is told it lacks)."""
    return [f for f in found.blocking if not getattr(f, "starts_without", False)]


def why_blocked(found: Any) -> str:
    """One sentence for the first thing a workspace still needs here."""
    first = (refusing(found) or found.blocking)[0]
    name = str(getattr(first, "name", "") or getattr(first, "subject", "") or "").strip()
    return (f"\u201c{found.name}\u201d still needs \u201c{name}\u201d on this computer before a session can start." if name
            else f"\u201c{found.name}\u201d isn\u2019t ready on this computer yet, so no session can start.")


class Starts:
    """Where a session of an organization can start here, or why none can."""

    def __init__(self, *, workspaces: Callable[[str], list[str]], ready: Callable[[str, str], Any], assistant: Callable[[], bool | None],
                 founded: Callable[[str], bool] = lambda org: False, images: Callable[[], dict | None] = lambda: None, clock: Callable[[], float] = time.monotonic) -> None:
        self.workspaces, self.ready, self.assistant, self.founded, self.images, self.clock = workspaces, ready, assistant, founded, images, clock
        self._asking: dict[str, threading.Event] = {}
        self._kept: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def of(self, org: str) -> dict:
        """{can, workspace} or {can: False, why, needs?}; ``makes``: the one it
        starts in is made with the first sentence (:func:`plain_workspace`). What can't be told is
        no reason to refuse: the start itself says then what is wrong.

        For the page, which hardly waits: the last answer, while it is asked
        anew behind it; a moment (WAIT_S) for the first one, and after a "no"."""
        with self._lock:
            at, out = self._kept.get(org, (float("-inf"), None))
            done = self._asking.get(org)
            if done is None and self.clock() - at >= KEPT_S:
                done = self._asking[org] = threading.Event()
                threading.Thread(target=self._ask, args=(org, done), name="summary-can-start", daemon=True).start()
        if done is not None and (out is None or not out.get("can")):       # an old "no" may be what they have just put right
            done.wait(WAIT_S)
            with self._lock:
                out = self._kept.get(org, (0.0, None))[1]
        return dict(out) if out is not None else {"can": True, "workspace": ""}

    def now(self, org: str) -> dict:
        """The same, asked now: before one is started."""
        out = self._look(org)
        with self._lock:
            self._kept[org] = (self.clock(), out)
        return dict(out)

    def _ask(self, org: str, done: threading.Event) -> None:
        try:
            self.now(org)
        finally:
            with self._lock:
                self._asking.pop(org, None)
            done.set()

    def forget(self) -> None:
        with self._lock:
            self._kept.clear()

    def _look(self, org: str) -> dict:
        try:
            if self.assistant() is False:
                return {"can": False, "why": NO_ASSISTANT, "needs": "assistant"}
            images = self.images()
            wait = why_not_prepared(images, time.time())
            if wait and images["state"] == "failed":        # tried again at that time, or when they press the button
                return {"can": False, "why": wait, "needs": "images", "again_at": images.get("next_try_at") or ""}
            if wait:
                return {"can": False, "why": wait}
            names = self.workspaces(org)
        except Exception:  # noqa: BLE001
            logger.warning("summary: whether a session can start in %s can't be told", org, exc_info=True)
            return {"can": True, "workspace": ""}
        if not names:
            return {"can": True, "workspace": "", "makes": True} if self.founded(org) else {"can": False, "why": NO_WORKSPACE}
        why = ""
        for name in names:
            try:
                found = self.ready(org, name)
            except Exception:  # noqa: BLE001 — unknown is not "no"
                logger.warning("summary: what workspace %s needs can't be told", name, exc_info=True)
                return {"can": True, "workspace": name}
            if not refusing(found):
                return {"can": True, "workspace": name}
            why = why or why_blocked(found)
        return {"can": False, "why": why}
