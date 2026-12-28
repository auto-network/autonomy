"""Who may set this dashboard up, while nobody has yet.

Until somebody creates an identity here, a dashboard has no password to ask
for. It answers in full only where the person is known to be at the computer
or has shown a code from it:

* the local door — the plain listener (``plain_listener``), which Compose
  publishes on the host's loopback only. It is open when the installer checked
  that this Docker keeps such a port on the computer and said so
  (``AUTONOMY_LOCAL_DOOR=checked``) and this dashboard has not started a
  session yet, whose container shares its network; otherwise it asks for the
  code too. It
  answers only to the names of the computer itself. Where the dashboard's own
  port is published on the loopback only as well (``AUTONOMY_DASHBOARD_BIND``,
  every new installation), ``https://localhost:8080`` is this door too: nobody
  is asked for a code on an address that only their own computer reaches;
* everywhere else — one page that asks for the code. The code is printed in
  the container's output at each start and by this module as a command, works
  once, and lets that one browser in until the set-up is done.

Which listener a request came in by is marked on the ASGI scope by the
listener itself; the address in the request is never asked.

Besides those, only ``/api/ping``, a session of this dashboard with its token,
and the dispatcher and the reload supervisor on their own calls are answered. A machine that has an
identity is not affected: ``unlock_routes`` guards it. An enrollment that
cannot be read counts as enrolled, so it stays closed.

    docker exec -u autonomy autonomy-dashboard-1 python3 -m tools.dashboard.first_setup
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import hmac
import json
import logging
import os
import secrets
import stat
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from tools.dashboard import cookies

logger = logging.getLogger("uvicorn.error")

PAGE = "/first-setup"
#: The reload supervisor's call before a hand-over (reload_with_notice).
RESTART_NOTICE = "/api/internal/restart-notice"
RESTART_TOKEN_HEADER = b"x-dashboard-restart-token"
#: Set on the scope by the plain listener; no HTTP request can carry it.
LOCAL_DOOR_KEY = "autonomy.local_door"
LOCAL_DOOR_ENV = "AUTONOMY_LOCAL_DOOR"
LOCAL_DOOR_CHECKED = "checked"
#: Where docker-compose.yml publishes the dashboard's own port.
BIND_ENV = "AUTONOMY_DASHBOARD_BIND"
LOOPBACK = frozenset({"127.0.0.1", "::1", "[::1]"})
#: What a proxy or a tunnel adds to a request it passes on. One on this same
#: computer may well send it on as "localhost".
PASSED_ON = (b"x-forwarded-", b"forwarded", b"via", b"x-real-ip", b"x-client-ip", b"true-client-ip",
             b"x-original-", b"cf-", b"cdn-", b"tailscale-", b"x-tailscale-", b"ngrok-")
LOCAL_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})

#: No 0, O, 1, I or L: nothing on it can be read as something else.
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 12
CODE_TTL_S = 30 * 60
COOKIE = "autonomy_first_setup"
COOKIE_MAX_AGE_S = 30 * 24 * 3600
MAX_BODY = 1024

COMMAND = ("docker exec -u autonomy autonomy-dashboard-1 "
           "python3 -m tools.dashboard.first_setup")

#: False only in the test suite's own process (conftest.py), whose clients
#: call the app without a listener. Not an environment variable on purpose.
active = True

_wrong_codes = 0
_seen_unenrolled = True


# ── the code and the browser it let in ────────────────────────────────


def _state_dir() -> Path:
    """A private directory of this container and user; not on the data volume,
    so no backup and no session container ever holds it."""
    path = Path(tempfile.gettempdir()) / f"autonomy-first-setup-{os.getuid()}"
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"{path} is not a private directory of this user")
    return path


@contextlib.contextmanager
def _state():
    """The state, read and written under one lock: two workers during a
    hand-over and the command all use it."""
    directory = _state_dir()
    with open(directory / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = directory / "state.json"
        try:
            state = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            state = {}
        before = dict(state)
        yield state
        if state != before:
            fresh = directory / "state.json.new"
            fresh.write_text(json.dumps(state))
            os.replace(fresh, path)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_code() -> str:
    """Make the one valid code; an earlier one stops working."""
    code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    with _state() as state:
        state["code"] = _digest(code)
        state["code_expires"] = time.time() + CODE_TTL_S
    return "-".join(code[i:i + 4] for i in range(0, CODE_LENGTH, 4))


def use_code(typed: str) -> str | None:
    """The token of the browser that typed the right code, else None. The code
    is spent, and a browser let in earlier is not any more."""
    global _wrong_codes
    plain = "".join(ch for ch in typed.upper() if ch.isalnum())
    with _state() as state:
        held = state.get("code") or ""
        right = hmac.compare_digest(_digest(plain), held)
        if right and time.time() < state.get("code_expires", 0):
            token = secrets.token_urlsafe(32)
            state.pop("code")
            state["browser"] = _digest(token)
            logger.warning("First set-up: a browser entered the code and may set this dashboard up")
            return token
    _wrong_codes += 1
    if _wrong_codes & (_wrong_codes - 1) == 0:  # 1, 2, 4, 8 …: never a flood
        logger.warning("First set-up: %d wrong or expired codes entered since the start",
                       _wrong_codes)
    return None


def _browser_admitted(token: str | None) -> bool:
    if not token:
        return False
    try:
        with _state() as state:
            held = state.get("browser") or ""
    except OSError:
        logger.exception("first set-up state could not be read; not letting anyone in by code")
        return False
    return hmac.compare_digest(_digest(token), held)


def forget() -> None:
    """The set-up is done: no code and no browser is let in by one any more."""
    with _state() as state:
        state.clear()


# ── whether it applies ────────────────────────────────────────────────


def applies() -> bool:
    """True while nobody has set this dashboard up. A set-up begun and broken
    off left no identity, so it still counts."""
    from tools.dashboard import unlock_routes

    if not active or unlock_routes._mock_mode() or unlock_routes.gate_disabled():
        return False
    return not unlock_routes.human_auth_enrolled()


def on_start() -> None:
    """At each start of a dashboard nobody has set up: a new code, printed in
    the container's output and in no log file."""
    if not applies():
        return
    try:
        code = new_code()
    except OSError:
        logger.exception("no first set-up code could be made; only the local door can be used")
        return
    if os.environ.get(BIND_ENV):
        # Published on this computer only (docker-compose.yml): an address of
        # this computer would be a closed door for another device.
        way = ("This dashboard is not set up yet, and only this computer reaches it.\n"
               "The installer printed its address and the way in from another device.\n"
               f"Your setup code, if it asks for one: {code}")
    else:
        way = ("This dashboard is not set up yet. To set it up from another device, open\n"
               f"  https://<this computer>:{os.environ.get('DASHBOARD_PORT') or 8080}{PAGE}\n"
               f"Your setup code: {code}")
    print(f"\n{way} (it works once, for {CODE_TTL_S // 60} minutes).\n"
          f"A new code: {COMMAND}\n", file=sys.stderr, flush=True)


# ── the gate ──────────────────────────────────────────────────────────


def _header(scope, name: bytes) -> str:
    for key, value in scope.get("headers") or []:
        if key == name:
            return value.decode("latin-1").strip()
    return ""


def _admitted(scope) -> bool:
    """This browser has shown the code."""
    return any(map(_browser_admitted, cookies.values(Headers(scope=scope), COOKIE)))


def _host_name(host: str) -> str:
    try:
        return (urlsplit("//" + host).hostname or "").lower()
    except ValueError:
        return ""


def _other_site(scope) -> bool:
    """A page of another site sent this from the person's browser."""
    origin = _header(scope, b"origin")
    if not origin:
        return _header(scope, b"sec-fetch-site") == "cross-site" \
            and scope.get("method") not in ("GET", "HEAD")
    return origin == "null" or urlsplit(origin).netloc.lower() != _header(scope, b"host").lower()


def _own_token(scope) -> bool:
    """A session of this dashboard, or the dispatcher or the supervisor of
    this dashboard on their own calls."""
    if scope["type"] != "http":
        return False
    if scope.get("path") == RESTART_NOTICE:
        held = os.environ.get("DASHBOARD_RESTART_TOKEN") or ""
        return bool(held) and hmac.compare_digest(
            _header(scope, RESTART_TOKEN_HEADER).encode(), held.encode())
    from tools.dashboard import unlock_routes
    from tools.dashboard.api_auth import ApiPrincipalKind

    principal = (scope.get("state") or {}).get("api_principal")
    if principal is not None and principal.kind in (
            ApiPrincipalKind.LOCAL_SESSION, ApiPrincipalKind.ORG_SESSION):
        return True
    if principal is not None and principal.kind is ApiPrincipalKind.EXTERNAL_SERVICE:
        return principal.application_scope == "dispatcher-monitor"
    # Outside /api nothing has classified the caller yet.
    return not scope.get("path", "").startswith("/api/") \
        and unlock_routes._valid_bearer_session(scope)


def local_door_open() -> bool:
    """Whether http://localhost lets the person in without the code."""
    if os.environ.get(LOCAL_DOOR_ENV) != LOCAL_DOOR_CHECKED:
        return False
    from tools.dashboard.dao import auth_db

    try:
        return not auth_db.any_session_started()
    except Exception:
        logger.exception("could not tell whether a session was ever started; asking for the code")
        return False


def _by_the_computer_itself(scope) -> bool:
    """Whether the listener this came in by is one that only this computer
    reaches, and it was called by the computer's own name. The plain listener
    is (Compose); the dashboard's own port is where it is published so. What
    was passed on for somebody else is not: whoever puts a proxy that says
    nothing of itself in front does so after the set-up (DEPLOY.md)."""
    if any(key.lower().startswith(PASSED_ON) for key, _value in scope.get("headers") or []):
        return False
    return bool(scope.get(LOCAL_DOOR_KEY)) or (
        os.environ.get(BIND_ENV) in LOOPBACK and _host_name(_header(scope, b"host")) in LOCAL_NAMES)


def where(scope) -> dict:
    """For a set-up without its password yet (unfinished_setup.py): whether
    this browser is at the computer, or has shown a code from it, which counts
    as much: a server has no screen. ``code_page``: a code can be typed at the
    address it uses."""
    if _other_site(scope):
        return {"at_computer": False, "code_page": False}
    here = _by_the_computer_itself(scope) or _admitted(scope)
    passed_on = any(key.lower().startswith(PASSED_ON) for key, _value in scope.get("headers") or [])
    return {"at_computer": here, "code_page": not here and not passed_on}


def door(scope) -> str | None:
    """How this caller is allowed to set the dashboard up: ``local``,
    ``code``, or not at all."""
    local = bool(scope.get(LOCAL_DOOR_KEY))
    if _other_site(scope) or (local and _host_name(_header(scope, b"host")) not in LOCAL_NAMES):
        return None
    if _by_the_computer_itself(scope) and local_door_open():
        return "local"
    return "code" if _admitted(scope) else None


class FirstSetupMiddleware:
    """Pure ASGI, so web sockets are covered. Inside ApiIdentityMiddleware,
    which says whose token a request carries."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        global _seen_unenrolled
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not applies():
            from tools.dashboard import unfinished_setup
            unfinished = active and (path == PAGE or _seen_unenrolled) and await asyncio.to_thread(unfinished_setup.unfinished)
            if unfinished and path == PAGE and scope["type"] == "http" \
                    and (await asyncio.to_thread(where, scope))["code_page"]:
                await (await self._closed(scope, receive))(scope, receive, send)
                return
            if active and _seen_unenrolled and not unfinished:
                _seen_unenrolled = False
                self._forget_if_set_up()
            if path == PAGE and scope["type"] == "http":
                await RedirectResponse("/", status_code=303)(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        _seen_unenrolled = True
        # Run in-process by the remote API, which proved its caller; the key
        # cannot be set over HTTP.
        if "autonomy.remote_caller" in scope or path == "/api/ping" or _own_token(scope):
            await self.app(scope, receive, send)
            return
        how = door(scope)
        if how is not None:
            if path == PAGE and scope["type"] == "http":
                await RedirectResponse("/", status_code=303)(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4401})
            return
        await (await self._closed(scope, receive))(scope, receive, send)

    @staticmethod
    def _forget_if_set_up() -> None:
        from tools.dashboard import unlock_routes

        if unlock_routes._mock_mode() or not unlock_routes.human_auth_enrolled():
            return
        try:
            forget()
        except OSError:
            logger.exception("first set-up state could not be cleared")

    async def _closed(self, scope, receive):
        path, method = scope.get("path", ""), scope.get("method")
        local = bool(scope.get(LOCAL_DOOR_KEY))
        if local and _host_name(_header(scope, b"host")) not in LOCAL_NAMES:
            return JSONResponse({"error": "open this address as http://localhost"}, status_code=421)
        if path == PAGE and method == "POST":
            return await self._enter(scope, receive)
        if method in ("GET", "HEAD") and not path.startswith(("/api/", "/pages/", "/static/")):
            if path != PAGE:
                # The browser carries the part behind the # along.
                return RedirectResponse(PAGE, status_code=302)
            return HTMLResponse(page_html(), headers={
                "cache-control": "no-store", "referrer-policy": "no-referrer"})
        return JSONResponse(
            {"error": "this dashboard is not set up yet", "unlock": PAGE},
            status_code=401, headers={"x-autonomy-unlock": PAGE})

    @staticmethod
    async def _enter(scope, receive):
        if _other_site(scope):
            return JSONResponse({"error": "sent by another site"}, status_code=403)
        body = b""
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return JSONResponse({"error": "no code"}, status_code=400)
            body += message.get("body", b"")
            if len(body) > MAX_BODY:
                return JSONResponse({"error": "too long for a code"}, status_code=413)
            if not message.get("more_body"):
                break
        try:
            typed = json.loads(body)["code"]
        except (ValueError, KeyError, TypeError):
            typed = None
        if not isinstance(typed, str):
            return JSONResponse({"error": "no code"}, status_code=400)
        try:
            token = use_code(typed)
        except OSError:
            logger.exception("first set-up state could not be used")
            return JSONResponse({"error": "the code could not be checked; "
                                          "the container's output says why"}, status_code=503)
        if token is None:
            return JSONResponse({"error": "That code isn't right, or it has run out. "
                                          "Below you see how to get a new one."},
                                status_code=403)
        response = JSONResponse({"ok": True})
        # Secure except on the loopback door, where Safari drops such a cookie.
        response.set_cookie(COOKIE, token, max_age=COOKIE_MAX_AGE_S, path="/", httponly=True,
                            samesite="strict", secure=scope.get("scheme") == "https")
        return response


# ── how it was set up, for the sign-in page ───────────────────────────


def door_name(scope) -> str:
    """The door to record. Asked before the identity is stored: from then on
    the code's browser is forgotten."""
    how = door(scope) or "open"
    return "code-local" if how == "code" and scope.get(LOCAL_DOOR_KEY) else how


def record(how: str) -> None:
    """Keep when and by which door this dashboard was set up. Called once the
    identity is stored; a failure must not undo that."""
    from tools.graph import settings_ops
    from tools.graph.schemas.machine_first_setup import (
        FIRST_SETUP_KEY, FIRST_SETUP_REVISION, FIRST_SETUP_SET_ID)

    try:
        with settings_ops.identity_write_context():
            settings_ops.upsert_by_key(
                FIRST_SETUP_SET_ID, FIRST_SETUP_REVISION, FIRST_SETUP_KEY,
                {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "door": how},
                org="machine")
    except Exception:
        logger.exception("how this dashboard was set up could not be recorded")


def forget_record() -> bool:
    """A restored copy came to another computer: when and by which door it
    was set up isn't true here, so the sign-in page says nothing about it.
    Whether anybody may set this computer up depends on the identity
    (applies()), not on this record. -> whether a record was there."""
    from tools.graph import settings_ops
    from tools.graph.schemas.machine_first_setup import FIRST_SETUP_KEY, FIRST_SETUP_SET_ID

    member = settings_ops.read_owned_set(FIRST_SETUP_SET_ID, org="machine").to_dict().get(FIRST_SETUP_KEY)
    if member is None:
        return False
    with settings_ops.identity_write_context():
        settings_ops.remove_setting(member.id, org="machine")
    return True


def recorded() -> dict | None:
    from tools.graph import settings_ops
    from tools.graph.schemas.machine_first_setup import FIRST_SETUP_KEY, FIRST_SETUP_SET_ID

    try:
        member = settings_ops.read_owned_set(
            FIRST_SETUP_SET_ID, org="machine").to_dict().get(FIRST_SETUP_KEY)
        return dict(member.payload) if member is not None else None
    except Exception:
        logger.exception("how this dashboard was set up could not be read")
        return None


def page_html() -> str:
    return (Path(__file__).parent / "templates" / "first-setup.html").read_text() \
        .replace("__COMMAND__", COMMAND) \
        .replace("__LINE__", (Path(__file__).parent / "static" / "js" / "setup-line.js").read_text())


def _forget_record_in(folder: str) -> int:
    root = Path(folder)
    if not folder or not root.is_dir():
        print(f"no such data folder: {folder!r}", file=sys.stderr)
        return 2
    if not (root / "machine.db").is_file():
        return 0                 # a copy of a release before the record, or none
    # The stores root at this folder; set before anything resolves them.
    if "tools.data_paths" in sys.modules:
        raise RuntimeError("the data folder must be chosen before tools.data_paths is imported")
    os.environ["AUTONOMY_DATA_ROOT"] = str(root.resolve())
    os.environ.pop("AUTONOMY_ORGS_DIR", None)
    forget_record()
    return 0


def main(argv: list[str] | None = None) -> int:
    """Print a new code; with ``--installer``, on the same line, the path to
    open on http://localhost. Exit 3, printing nothing on stdout, when this
    dashboard is set up already; a set-up without its password isn't. With ``--forget-record <data folder>``
    (the installer's --restore, no dashboard running): forget_record() on the
    copy in that folder, silently, 0 also when there is nothing to forget."""
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--forget-record"]:
        return _forget_record_in(args[1] if len(args) > 1 else "")
    if os.getuid() == 0:
        print(f"run it as the dashboard's own user:\n  {COMMAND}", file=sys.stderr)
        return 2
    from tools.dashboard import unfinished_setup
    if not applies() and not unfinished_setup.unfinished():
        print("This dashboard is already set up, or its sign-in is switched off: "
              "no code is needed.", file=sys.stderr)
        return 3
    code = new_code()
    if "--installer" in args:
        print(code, "/" if local_door_open() else f"{PAGE}#code={code}")
        return 0
    print(code)
    print(f"It works once, for {CODE_TTL_S // 60} minutes. An earlier code no longer works.",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
