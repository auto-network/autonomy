"""A set-up that has a name and a key, and no password yet.

In the set-up's new order the person's key exists before they choose a
password: the address needs it. Until then the key is sealed with a hold,
256 random bits that the browser of the set-up keeps
(static/js/ceremony/setup-hold.js). Whether that is still so is read off the
key itself: it carries a factor of that name. Saving the password takes the
hold out in the same signed change, so a finished key never has one.

While it is so this dashboard answers what the set-up needs and nothing else:
:data:`ALLOWED` names it, everything not named is refused. No organization, no
second computer, no invitation, no session and no secret comes before there is
a password to protect it.
"""
from __future__ import annotations

import asyncio
import functools
import logging
import re
import time

from starlette.responses import JSONResponse, RedirectResponse

logger = logging.getLogger("uvicorn.error")

HOLD_FACTOR = "hold"
ERROR = "setup_unfinished"
SENTENCE = "Finish setting Autonomy up first: your password is still missing."

#: What the set-up asks for before the password is saved, with why. A route is
#: refused by not being here.
ALLOWED: dict[str, str] = {
    "who is here and what the key says": """
        GET /api/identity/status
        GET /api/identity/personal
        GET /api/identity/factor-policy
        GET /api/identity/session
        GET /api/identity/profile
        PATCH /api/identity/profile
        POST /api/identity/profile/avatar
        DELETE /api/identity/profile/avatar
        PUT /api/auto/choice
    """,
    "the recovery code and the password; the key's own rule is no_longer_a_hold": """
        POST /api/identity/factor-policy/preview
        POST /api/identity/factor-policy/commit
    """,
    "signing in with the hold, as a sign-in does": """
        POST /api/identity/unlock/password/options
        POST /api/identity/unlock/password
        GET /api/identity/unlock/preparation
        POST /api/identity/unlock/vault-keys
        GET /api/identity/vault-anchors
        POST /api/identity/vault-anchors
        POST /api/identity/vault-anchors/{anchor_id}/classes
        POST /api/identity/vault-anchors/{anchor_id}/classes/{class_id}/generations
        POST /api/identity/personal-persona
        POST /api/identity/ceremony-error
        POST /api/fleet/runtime
        POST /api/fleet/restore
        GET /api/fleet/restore
        POST /api/network/unlock-report
        GET /api/vault/status
        POST /api/identity/lock
    """,
    "registering the person and giving this dashboard its address": """
        GET /api/network/registration-choice
        POST /api/network/registration-choice
        GET /api/network/binding
        GET /api/network/org-key
        POST /api/network/register
        POST /api/network/renew
        GET /api/network/unlock-plan
        POST /api/network/serve-cert
        GET /api/network/remote-access/status
        GET /api/network/remote-access/name
        POST /api/network/remote-access/own-domain
        GET /api/network/remote-access/label/check
        POST /api/network/remote-access/publish
        POST /api/network/remote-access/handoff
        POST /api/identity/unfinished/carry
        POST /api/identity/unfinished/carry/take
        POST /api/network/remote-access/gate/handoff
    """,
    "the page itself, and beginning again": """
        GET /api/onboarding/state
        POST /api/onboarding/state
        GET /api/orgs
        GET /api/graph/settings-key/dashboard.feature_flags
        GET /api/graph/settings-key/autonomy.schema
        GET /api/events
        GET /api/identity/unfinished/start-again
        POST /api/identity/unfinished/start-again
        GET /api/ping
        GET /api/health
        POST /api/internal/restart-notice
    """,
}
#: Pages, by path. "/" shows the set-up itself while nobody has finished it.
PAGES = frozenset({"/", "/welcome", "/unlock", "/pages/welcome", "/favicon.ico", "/service-worker.js"})


@functools.lru_cache(maxsize=1)
def _allowed() -> tuple[frozenset[tuple[str, str]], tuple[tuple[str, re.Pattern], ...]]:
    named = [tuple(line.split()) for lines in ALLOWED.values() for line in lines.split("\n") if line.strip()]
    return (frozenset(one for one in named if "{" not in one[1]),
            tuple((method, re.compile(re.sub(r"\{[^}]*\}", "[^/]+", path))) for method, path in named if "{" in path))


def allows(method: str, path: str) -> bool:
    """Whether the unfinished set-up may ask for this."""
    method = "GET" if method == "HEAD" else method
    if path.startswith("/api/"):
        exact, shaped = _allowed()
        return (method, path) in exact or any(method == m and shape.fullmatch(path) for m, shape in shaped)
    return method == "GET" and (path in PAGES or path.startswith("/static/"))


# ── whether it is so ──────────────────────────────────────────────────


@functools.lru_cache(maxsize=8)
def held(armor: str) -> bool:
    """Whether this key still carries the hold."""
    from tools.network.idkit.armor import armor_version
    from tools.network.idkit.root_factor_policy import parse_armored_envelope

    if armor_version(armor) != 3:
        return False
    return any(factor["factor_id"] == HOLD_FACTOR for factor in parse_armored_envelope(armor)["factors"])


_TTL_S = 3.0
_seen: dict = {"value": False, "at": float("-inf")}


def bust() -> None:
    """The key was changed: read it again at the next request."""
    _seen["at"] = float("-inf")


def _fresh() -> bool:
    return time.monotonic() - _seen["at"] < _TTL_S


def unfinished() -> bool:
    from tools.dashboard import identity_routes, unlock_routes

    if unlock_routes._mock_mode():
        return False
    if _fresh():
        return _seen["value"]
    now = time.monotonic()
    try:
        member = identity_routes._personal_member()
        armor = (member.payload if member is not None else {}).get("armored_private_key")
        value = bool(armor) and held(armor)
    except Exception:       # noqa: BLE001 - the store is busy: as it was last
        logger.warning("whether the set-up is finished could not be read; as before", exc_info=True)
        return _seen["value"]
    _seen.update(value=value, at=now)
    return value


def no_longer_a_hold(factors: list[dict], *, before: list[dict] | None = None) -> None:
    """The key's own rule, for every change of it: the hold stands alone, and
    only in a key that began with one. Raises ValueError otherwise."""
    ids = {factor["factor_id"] for factor in factors}
    if HOLD_FACTOR not in ids:
        return
    if len(ids) > 1:
        raise ValueError("the first password or passkey takes the place of the set-up's hold in the same change")
    if before is not None and HOLD_FACTOR not in {factor["factor_id"] for factor in before}:
        raise ValueError("a finished key takes no hold")


# ── while it begins again ─────────────────────────────────────────────

BEGINS_AGAIN = "setup_begins_again"
BEGINS_AGAIN_SENTENCE = "The set-up is beginning again."
_again = {"begins": False}


def begins_again(value: bool | None = None) -> bool:
    """Whether start_again.py is at work. From then on nothing is written for
    any request, and no password is saved into a key that is going: until this
    worker has ended, or it broke off before anything was changed."""
    if value is not None:
        _again["begins"] = value
    return _again["begins"]


def _meanwhile(method: str, path: str) -> bool:
    """What the page asks that waits for the next worker, and a second tap."""
    if path == "/api/identity/unfinished/start-again":
        return method == "POST"
    return method in ("GET", "HEAD") and (
        path in PAGES or path.startswith("/static/") or path in ("/api/ping", "/api/identity/status"))


# ── the gate ──────────────────────────────────────────────────────────


class UnfinishedSetupMiddleware:
    """Pure ASGI, so web sockets are covered."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path, method = scope.get("path", ""), scope.get("method", "GET")
        if begins_again():
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 4403})
            elif _meanwhile(method, path):
                await self.app(scope, receive, send)
            else:
                await JSONResponse({"ok": False, "error": BEGINS_AGAIN_SENTENCE, "code": BEGINS_AGAIN}, status_code=409)(scope, receive, send)
            return
        if scope["type"] == "http" and allows(method, path):
            await self.app(scope, receive, send)
            return
        so = _seen["value"] if _fresh() else await asyncio.to_thread(unfinished)
        if not so or self._dispatcher(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4403})
            return
        if method in ("GET", "HEAD") and not path.startswith(("/api/", "/pages/")):
            await RedirectResponse("/welcome", status_code=303)(scope, receive, send)
            return
        await JSONResponse({"ok": False, "error": SENTENCE, "code": ERROR}, status_code=409)(scope, receive, send)

    @staticmethod
    def _dispatcher(scope) -> bool:
        """The dispatcher asks how it stands; it has nothing to start yet."""
        from tools.dashboard.api_auth import ApiPrincipalKind

        principal = (scope.get("state") or {}).get("api_principal")
        return (scope["type"] == "http" and principal is not None and principal.kind is ApiPrincipalKind.EXTERNAL_SERVICE
                and principal.application_scope == "dispatcher-monitor")
