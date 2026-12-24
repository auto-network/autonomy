"""Carry a signed-in dashboard session to the dashboard's published address.

Onboarding publishes the dashboard at ``https://dashboard.<label>.serve.auto.
network`` while the person is signed in on ``http://localhost``. Cookies do not
cross hosts, so without this the person arrived at the gate's passkey page and
then at a password prompt (macOS run, 2026-12-03). A handoff token moves the
session once:

1. ``mint`` (the signed-in local dashboard): a random 256-bit token, single use,
   ``TTL_S`` (ten minutes, operator 2026-12-03), bound to the published origin
   and to the session that minted it. Only its SHA-256 is kept, in this
   process's memory; a restart voids every open handoff.
2. The browser carries it in the URL *fragment* of
   ``<origin>/oauth2/handoff#t=<token>``: no server ever receives a fragment.
3. ``redeem`` (the gate's callback, helper-authenticated): the token is burned
   on first use, and only for the host it was minted for. The new session
   keeps the minting session's method and expiry: a continuation, never an
   extension of the sign-in.

A token is never refreshed; the local dashboard mints a new one when the
person asks again ("Open your new dashboard").
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from urllib.parse import urlsplit

TTL_S = 600
#: Open handoffs kept at once; the oldest are dropped past this (each is a
#: few hundred bytes, and minting needs a signed-in session).
MAX_OPEN = 256

_lock = threading.Lock()
_open: dict[str, dict] = {}


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _host_of(origin: str) -> str:
    return (urlsplit(origin).hostname or "").lower()


def _prune(now: float) -> None:
    for key in [k for k, row in _open.items() if row["expires_at"] <= now]:
        _open.pop(key, None)
    while len(_open) > MAX_OPEN:
        _open.pop(next(iter(_open)))


def mint(origin: str, *, method: str, session_expires_at: int, sign_in: bool = True, now: float | None = None) -> dict:
    """A new handoff for *origin* (``https://host``) from a session signed in
    with *method* that expires at *session_expires_at*. Without *sign_in* it
    only opens the gate there: the person signs in with their password, so
    that their browser keeps it for that address."""
    if not origin.startswith("https://") or not _host_of(origin):
        raise ValueError("a handoff targets an https origin")
    now = time.time() if now is None else now
    token = secrets.token_urlsafe(32)
    expires_at = int(now + TTL_S)
    with _lock:
        _prune(now)
        _open[_digest(token)] = {
            "host": _host_of(origin), "method": method,
            "session_expires_at": int(session_expires_at), "expires_at": expires_at, "sign_in": sign_in,
        }
    return {"token": token, "url": f"{origin.rstrip('/')}/oauth2/handoff#t={token}",
            "expires_at": expires_at}


def redeem(token: str, host: str, *, now: float | None = None) -> dict | None:
    """Burn *token* and return ``{method, session_expires_at, sign_in}`` when it is open,
    unexpired and was minted for *host*; else None. A wrong host burns it too:
    a token presented anywhere else has leaked."""
    if not isinstance(token, str) or not token or not isinstance(host, str):
        return None
    now = time.time() if now is None else now
    with _lock:
        row = _open.pop(_digest(token), None)
    if row is None or row["expires_at"] <= now or row["host"] != host.strip().lower():
        return None
    if row["session_expires_at"] <= now:
        return None
    return {"method": row["method"], "session_expires_at": row["session_expires_at"], "sign_in": row["sign_in"]}


def void_sign_ins() -> None:
    """The open links that sign in are worth nothing any more."""
    with _lock:
        for key in [k for k, row in _open.items() if row["sign_in"]]:
            _open.pop(key)


def reset_for_tests() -> None:
    with _lock:
        _open.clear()
