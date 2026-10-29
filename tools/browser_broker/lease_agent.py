"""Lease agent: the one program that drives a leased browser (auto-8q7oe.5).

Runs inside a lease container (image ``autonomy-browser:local``) and listens on
port 7300 on the ``autonomy-browser`` network, which only the dashboard and
lease containers join. Every request must carry ``X-Lease-Secret`` equal to
``BROWSER_LEASE_SECRET``; the dashboard generates it per lease and never hands
it to a caller. Design of record: graph://c330323d-986.

Endpoints:

- ``GET /health`` — probes the browser, its browsing context and the lease's
  page through CDP; a closed page is unhealthy.
- ``POST /command`` — ``{"op", "args"}`` for the operations in :data:`OPS`.
  None of them runs caller-supplied script.
- ``POST /abort`` — stops the running command and returns once it has stopped.
- ``POST /lock`` — ``{"locked": bool}``; while locked every command is refused
  (409), so none can start after the operator takes control; locking also
  stops the running command.
- ``POST /expiry`` — ``{"expires_at": <unix seconds>}``, passed to the watchdog.

Threads. Playwright's sync API belongs to the thread that started it, so the
main thread runs the browser and executes commands one at a time. HTTP
handlers run on their own threads and reach Chrome for ``/health`` and
``/abort`` over a CDP socket bound to 127.0.0.1 inside the container, on a
random port so a page probing the usual debugging ports finds nothing.

Stopping a command. ``Runtime.terminateExecution`` alone does not stop a
Playwright action that is still waiting for its element (measured,
auto-8q7oe.5): the action runs outside the page script it terminates. So every
command runs as attempts of at most :data:`ATTEMPT_MS` that check the abort
flag between them, ``/abort`` also sends ``Page.stopLoading``, and ``/abort``
returns only when the command thread has stopped.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import queue
import random
import re
import secrets
import signal
import socket
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from tools.browser_broker import notifications, observe
from tools.browser_broker.browser_controller import BrowserController, CommandError

PORT = 7300
SECRET_ENV = "BROWSER_LEASE_SECRET"
PROFILE_DIR = Path("/profile")
DOWNLOAD_DIR = Path("/tmp/downloads")
EXPIRY_FILE = Path("/tmp/lease/expiry")
AGENT_PID_FILE = Path("/tmp/lease/agent.pid")

#: The complete command surface. No operation evaluates caller-supplied
#: script, and none returns cookies or storage contents. ``tabs``/``tab``
#: give the agent the same choice of top-level page the operator has in the
#: viewer (operator ruling 2026-10-04: "There's no control that I should have
#: that you shouldn't be able to do as well").
OPS = frozenset({
    "goto", "snapshot", "screenshot", "click", "fill", "type", "press",
    "wait", "url", "title", "text", "download", "tabs", "tab", "frames", "fetch",
    "capture", "request", "inventory", "evaluate", "tab_new", "tab_close", "notifications", "permission",
})
#: Largest file ``fetch`` saves (bytes).
#: Hosts whose app headers the lease remembers (memory quota).
MAX_HEADER_ORIGINS = 2000

#: A downloaded file's path on the lease agent: its 16-hex file id.
_FILE_PATH_RE = re.compile(r"/files/([0-9a-f]{16})")
_PERMISSION_RE = re.compile(r"^[a-z][a-z-]{0,39}$")
_NOTIFICATIONS_PATH_RE = re.compile(r"/notifications(?:\?since=([0-9]{1,12}))?")
#: CDP target ids are 32 upper-case hex characters.
_TARGET_ID_RE = re.compile(r"[0-9A-Fa-f]{16,64}")
MAX_TABS = 100

#: aria-snapshot roles that carry a user-entered value (a password may be any
#: of them). :meth:`LeaseAgent._strip_field_values` keeps the node's key and
#: drops its value, inline or in child lines.
_FIELD_ROLES = ("textbox", "searchbox", "combobox", "spinbutton")

ATTEMPT_MS = 500
DEFAULT_TIMEOUT_MS = 30_000
#: Longest a command may hold the command thread (a resource bound).
MAX_TIMEOUT_MS = 300_000
#: Longest an evaluate may run.
EVALUATE_MAX_MS = 30_000
ABORT_WAIT_S = 1.0
MAX_TEXT_CHARS = 200_000
MAX_BODY_BYTES = 1 << 20

#: Chrome flags added to patchright's launch. --hide-crash-restore-bubble:
#: Chrome under automation leaves the profile's exit type "Crashed" even after
#: a clean close (measured: Browser.close, then the next start still offered
#: "Restore pages?"), and that bubble covers the small VNC view.
CHROME_ARGS = ("--hide-crash-restore-bubble",)
#: Software WebGL (SwiftShader) unless the lease was given the host GPU.
#: Without --enable-unsafe-swiftshader Chrome in the container has no WebGL
#: context at all, a louder signal than a software renderer (auto-8q7oe.3).
SOFTWARE_GL_ARGS = ("--enable-unsafe-swiftshader",)
#: BROWSER_GPU=wsl: the dashboard mounted WSL2's GPU device and libraries, and
#: Mesa's d3d12 driver renders OpenGL on the host GPU; ANGLE uses it. Measured
#: on Home: WebGL reports "ANGLE (Microsoft Corporation, D3D12 (AMD Radeon(TM)
#: Graphics), OpenGL 4.2)", which is what Chrome on a WSL2 desktop reports,
#: in place of SwiftShader, a renderer no person's desktop uses.
WSL_GPU_ARGS = ("--use-angle=gl", "--ignore-gpu-blocklist")
GPU_ENV = "BROWSER_GPU"


def chrome_args() -> tuple:
    gpu = WSL_GPU_ARGS if os.environ.get(GPU_ENV) == "wsl" else SOFTWARE_GL_ARGS
    return (*CHROME_ARGS, *gpu)
#: Playwright passes --disable-dev-shm-usage by default; the lease gets a sized
#: /dev/shm instead (design: "Resource limits").
CHROME_IGNORED_DEFAULTS = ("--disable-dev-shm-usage",)

# Snapshot refs inside an iframe carry the frame prefix the driver assigns: f3e12.
_REF_RE = re.compile(r"^(?:f[0-9]{1,4})?e[0-9]{1,6}$")
_KEY_RE = re.compile(r"^[A-Za-z0-9]+(\+[A-Za-z0-9]+)*$")
_ROLE_RE = re.compile(r"^[a-z]{1,32}$")


class BadRequest(ValueError):
    """The request is malformed; answered with HTTP 400."""


class Aborted(RuntimeError):
    """The running command was stopped by ``POST /abort``."""


class Locked(RuntimeError):
    """The lease is locked (operator control or a privileged operation)."""


# ── request validation (pure; unit-tested) ─────────────────────────────


def secret_ok(presented: Optional[str], expected: str) -> bool:
    return bool(expected) and hmac.compare_digest(
        (presented or "").encode(), expected.encode())


def _str(args: dict, key: str, *, required: bool = True, limit: int = 4096) -> Optional[str]:
    value = args.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value or len(value) > limit:
        raise BadRequest(f"{key} must be a non-empty string of at most {limit} characters")
    return value


def _timeout_ms(args: dict) -> int:
    value = args.get("timeout_ms", DEFAULT_TIMEOUT_MS)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= MAX_TIMEOUT_MS:
        raise BadRequest(f"timeout_ms must be an integer in 1..{MAX_TIMEOUT_MS}")
    return value


def parse_target(spec: Any) -> tuple[str, ...]:
    """A target names one element in exactly one way:

    ``{"ref": "e3"}`` (from ``snapshot``), ``{"role": "button", "name": "Sign in"}``,
    ``{"label": "Email"}``, ``{"text": "Continue"}`` or ``{"css": "#main"}``.
    Any but ``ref`` may add ``"frame": {"url": ...} | {"name": ...}`` (from
    ``frames``) to look inside that embedded frame. CSS is always parsed by
    the CSS engine, never as another selector kind.
    """
    if not isinstance(spec, dict):
        raise BadRequest("target must be an object")
    if "frame" in spec:
        frame = spec["frame"]
        if not isinstance(frame, dict) or len(frame) != 1 or not (
                set(frame) <= {"url", "name"}) or not isinstance(next(iter(frame.values())), str):
            raise BadRequest('frame must be {"url": ...} or {"name": ...}, from frames')
        inner = parse_target({k: v for k, v in spec.items() if k != "frame"})
        if inner[0] == "ref":
            raise BadRequest("a ref already names its frame (f3e12); don't add frame")
        kind, value = next(iter(frame.items()))
        return ("frame", kind, value[:4096]) + inner
    keys = set(spec)
    if keys == {"ref"}:
        ref = _str(spec, "ref", limit=12)
        if not _REF_RE.fullmatch(ref):
            raise BadRequest("ref must look like e12 or f3e12, from snapshot")
        return ("ref", ref)
    if keys == {"role", "name"}:
        role = _str(spec, "role", limit=32)
        if not _ROLE_RE.fullmatch(role):
            raise BadRequest("role must be an ARIA role name")
        return ("role", role, _str(spec, "name", limit=256))
    for kind in ("label", "text", "css"):
        if keys == {kind}:
            return (kind, _str(spec, kind, limit=1024))
    raise BadRequest("target needs exactly one of ref, role+name, label, text or css")


def validate_command(body: Any, quotas: "observe.Quotas | None" = None) -> tuple[str, dict]:
    """``(op, args)`` with every argument checked, or BadRequest. *quotas* is
    the lease's own (the lease agent passes them; the dashboard checks shape
    with the defaults)."""
    if not isinstance(body, dict) or set(body) - {"op", "args"}:
        raise BadRequest("command must be {\"op\", \"args\"}")
    op = body.get("op")
    if op not in OPS:
        raise BadRequest(f"unknown operation: {op!r}")
    args = body.get("args", {})
    if not isinstance(args, dict):
        raise BadRequest("args must be an object")
    allowed = {
        "goto": {"url", "timeout_ms"},
        "snapshot": set(),
        "screenshot": {"full_page"},
        "click": {"target", "x", "y", "timeout_ms"},
        "fill": {"target", "value", "timeout_ms"},
        "type": {"target", "text", "timeout_ms"},
        "press": {"target", "key", "timeout_ms"},
        "wait": {"text", "url", "target", "ms", "timeout_ms"},
        "url": set(),
        "title": set(),
        "text": {"target", "timeout_ms"},
        "download": {"target", "timeout_ms"},
        "tabs": set(),
        "tab": {"index", "target_id"},
        "tab_new": {"url", "timeout_ms"},
        "tab_close": {"index", "target_id"},
        "notifications": {"since"},
        "permission": {"action", "origin", "permissions", "timeout_ms"},
        "frames": set(),
        "fetch": {"url", "timeout_ms"},
        "capture": {"action", "prefix", "methods", "origin", "kinds", "capture", "since"},
        "request": {"url", "origin", "path", "method", "query", "body", "body_text",
                    "content_type", "timeout_ms"},
        "inventory": {"action", "since"},
        "evaluate": {"expression", "frame", "timeout_ms"},
    }[op]
    extra = set(args) - allowed
    if extra:
        raise BadRequest(f"{op} does not take {sorted(extra)}")
    out: dict = {"timeout_ms": _timeout_ms(args)}
    if op == "goto":
        url = _str(args, "url")
        if urlparse(url).scheme not in {"http", "https"}:
            raise BadRequest("goto only accepts http(s) URLs")
        out["url"] = url
    elif op == "screenshot":
        full = args.get("full_page", False)
        if not isinstance(full, bool):
            raise BadRequest("full_page must be a boolean")
        out["full_page"] = full
    elif op == "click" and ("x" in args or "y" in args):
        if "target" in args:
            raise BadRequest("click takes a target or x and y, not both")
        for axis in ("x", "y"):
            value = args.get(axis)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100_000:
                raise BadRequest("x and y are page coordinates in CSS pixels, as in a screenshot")
            out[axis] = float(value)
    elif op in {"click", "download"}:
        out["target"] = parse_target(args.get("target"))
    elif op == "fill":
        out["target"] = parse_target(args.get("target"))
        value = args.get("value")
        if not isinstance(value, str) or len(value) > 65_536:
            raise BadRequest("value must be a string of at most 65536 characters")
        out["value"] = value
    elif op == "type":
        if "target" in args:
            out["target"] = parse_target(args["target"])
        out["text"] = _str(args, "text", limit=65_536)
    elif op == "press":
        if "target" in args:
            out["target"] = parse_target(args["target"])
        key = _str(args, "key", limit=64)
        if not _KEY_RE.fullmatch(key):
            raise BadRequest("key must be a key name such as Enter or Control+A")
        out["key"] = key
    elif op == "wait":
        given = [k for k in ("text", "url", "target", "ms") if k in args]
        if len(given) != 1:
            raise BadRequest("wait needs exactly one of text, url, target or ms")
        kind = given[0]
        if kind == "target":
            out["target"] = parse_target(args["target"])
        elif kind == "ms":
            ms = args["ms"]
            if isinstance(ms, bool) or not isinstance(ms, int) or not 0 < ms <= MAX_TIMEOUT_MS:
                raise BadRequest(f"ms must be an integer in 1..{MAX_TIMEOUT_MS}")
            out["ms"] = ms
        else:
            out[kind] = _str(args, kind, limit=2048)
    elif op == "text" and "target" in args:
        out["target"] = parse_target(args["target"])
    elif op == "fetch":
        # Kept for existing callers: a GET of one URL through the browser, as
        # request {url}.
        url = _str(args, "url", limit=16384)
        if urlparse(url).scheme not in ("http", "https"):
            raise BadRequest("fetch takes an http or https URL")
        out["url"] = url
    elif op == "permission":
        action = args.get("action")
        if action not in ("grant", "reset", "get"):
            raise BadRequest('permission action must be "grant", "reset" or "get"')
        out["action"] = action
        if "origin" in args:
            origin = args["origin"]
            if not isinstance(origin, str) or observe.any_origin(origin) != origin.rstrip("/"):
                raise BadRequest("origin must be an http(s) origin, scheme://host[:port]")
            out["origin"] = origin.rstrip("/")
        names = args.get("permissions")
        if action == "grant" or names is not None:
            if not isinstance(names, list) or not 1 <= len(names) <= 20 or not all(
                    isinstance(n, str) and _PERMISSION_RE.fullmatch(n) for n in names):
                raise BadRequest("permissions must be a list of permission names, e.g. "
                                 '["notifications"]')
            out["permissions"] = sorted(set(names))
    elif op == "notifications":
        since = args.get("since", 0)
        if isinstance(since, bool) or not isinstance(since, int) or since < 0:
            raise BadRequest("since must be a non-negative integer")
        out["since"] = since
    elif op in ("capture", "request", "inventory"):
        try:
            out.update(observe.parse_capture_args(args) if op == "capture"
                       else observe.parse_inventory_args(args) if op == "inventory"
                       else observe.parse_request_args(args, quotas or observe.Quotas()))
        except observe.ObserveError as exc:
            raise BadRequest(str(exc)) from None
    elif op == "evaluate":
        # Runs in the page's own context: the agent sees the page as the
        # signed-in operator does (operator, 2026-10-28). What stays
        # protected is the credential itself, and every command, this one
        # included, is refused while the lease is locked for sign-in.
        out["expression"] = _str(args, "expression", limit=1 << 20)
        # Shorter than a sign-in, which reloads the page anyway (a fresh
        # document ends whatever a script left running).
        if out["timeout_ms"] > EVALUATE_MAX_MS:
            raise BadRequest(f"evaluate's timeout_ms is at most {EVALUATE_MAX_MS}")
        if "frame" in args:
            frame = args["frame"]
            if not isinstance(frame, dict) or len(frame) != 1 or not (set(frame) <= {"url", "name"}) \
                    or not isinstance(next(iter(frame.values())), str):
                raise BadRequest('frame must be {"url": ...} or {"name": ...}, from frames')
            out["frame"] = next(iter(frame.items()))
    elif op == "tab_new":
        if "url" in args:
            url = _str(args, "url")
            if urlparse(url).scheme not in {"http", "https"}:
                raise BadRequest("tab_new only opens http(s) URLs")
            out["url"] = url
    elif op == "tab_close" and not {"index", "target_id"} & set(args):
        pass                                     # no tab named: close the selected one
    elif op in ("tab", "tab_close"):
        given = [k for k in ("index", "target_id") if k in args]
        if len(given) != 1:
            raise BadRequest("tab needs exactly one of index or target_id")
        if given[0] == "index":
            index = args["index"]
            if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < MAX_TABS:
                raise BadRequest(f"index must be an integer in 0..{MAX_TABS - 1}")
            out["index"] = index
        else:
            target_id = args["target_id"]
            if not isinstance(target_id, str) or not _TARGET_ID_RE.fullmatch(target_id):
                raise BadRequest("target_id must be a CDP target id from tabs")
            out["target_id"] = target_id
    return op, out


# ── sign-in helpers (pure; unit-tested) ────────────────────────────────


def exact_origin(value: str) -> Optional[tuple[str, str, int]]:
    """``(scheme, host, port)`` of an origin or URL, or None. A bare hostname
    (how a credential's origin is stored) means ``https://<host>:443``."""
    if not isinstance(value, str) or not value or "\\" in value:
        # A backslash is a path separator to browsers (WHATWG) but not to
        # urlparse: https://evil.example\@good.example/ is evil.example to
        # Chrome and good.example here. Refuse rather than disagree.
        return None
    parsed = urlparse(value if "://" in value else f"https://{value}")
    if parsed.username is not None or parsed.password is not None:
        return None  # userinfo: never part of an origin we act on
    if not parsed.hostname or parsed.scheme not in ("http", "https"):
        return None
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None
    return parsed.scheme, parsed.hostname.lower(), port


def same_https_origin(url: str, credential_origin: tuple[str, str, int]) -> bool:
    """HTTPS, and scheme, host and port equal to the credential's origin."""
    return credential_origin[0] == "https" and exact_origin(url) == credential_origin


#: Seconds the password field must stay gone, with no refusal or verification
#: text, before a sign-in counts as successful: long enough that a form the
#: site briefly hides while it checks the password is not mistaken for success.
SIGNED_IN_SETTLE_S = 3.0
VERIFICATION_TERMS = ("verification code", "security code", "one-time code", "two-factor",
                      "multi-factor", "2-step", "enter the code",
                      # Chase after a good password (observed 2026-10-04):
                      # "Confirm Your Identity / Let's make sure it's you".
                      "confirm your identity", "make sure it's you", "make sure it’s you")
REFUSAL_TERMS = ("incorrect", "invalid", "didn't match", "did not match", "try again",
                 "not recognized", "wrong password")


#: The login functions the deterministic routine ships with (operator design
#: 2026-10-04, graph://5817b8f4-9bd). A site's sealed login setting names one
#: and supplies its arguments; nothing else is ever executed.
LOGIN_FUNCTIONS = ("form-fill-submit", "form-fill-submit-steps", "passkey-steps")
#: The virtual authenticator a passkey sign-in or enrollment uses: a CTAP2
#: platform-style authenticator holding discoverable credentials, which
#: verifies the user and confirms presence on its own (the broker is the
#: user's hands here; the operator approved the login).
VIRTUAL_AUTHENTICATOR = {"protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
                         "hasUserVerification": True, "isUserVerified": True,
                         "automaticPresenceSimulation": True}
#: Seconds a whole sign-in may take: up to four pages typed at a person's
#: pace, 20 s for each next page, 30 s for the outcome.
LOGIN_SUBMIT_S = 170
#: Seconds an enrollment's authenticator stays attached while the caller
#: drives the page; after that it is removed and finish reports expired.
ENROLL_WINDOW_S = 180
#: The secrets a login can reference, each its own audited vault row for the
#: origin: the password (required) and, when the operator vaults it too, the
#: username.
LOGIN_SECRETS = ("password", "username")
_IDENTIFIER_KINDS = ("label", "role", "placeholder", "name")
#: A form field's name attribute, matched exactly; restricted so it can never
#: carry selector syntax (CSS is not accepted).
_FIELD_NAME_RE = re.compile(r"[A-Za-z0-9_.:\[\]-]{1,128}")
_MAX_STEPS, _MAX_FIELDS, _MAX_CHECKS = 4, 6, 4


def _parse_identifier(spec: Any) -> dict:
    """``{kind: label|role|placeholder|name, name, role?}``; CSS is refused."""
    if not isinstance(spec, dict) or spec.get("kind") not in _IDENTIFIER_KINDS:
        raise BadRequest("identifiers are {kind: label|role|placeholder|name, name, role?}; CSS is not accepted")
    name = spec.get("name")
    if not isinstance(name, str) or not name or len(name) > 200:
        raise BadRequest("an identifier needs a name")
    if spec["kind"] == "role":
        if not isinstance(spec.get("role"), str) or not spec["role"]:
            raise BadRequest("a role identifier needs a role")
        return {"kind": "role", "role": spec["role"], "name": name}
    if spec["kind"] == "name" and not _FIELD_NAME_RE.fullmatch(name):
        raise BadRequest("a field name identifier is letters, digits and _.:[]- only")
    return {"kind": spec["kind"], "name": name}


def _parse_step(step: Any, *, min_fields: int = 1) -> dict:
    if not isinstance(step, dict) or set(step) - {"fields", "check", "submit"}:
        raise BadRequest("a step is {fields, check?, submit}")
    fields = step.get("fields", [] if min_fields == 0 else None)
    if not isinstance(fields, list) or not min_fields <= len(fields) <= _MAX_FIELDS:
        raise BadRequest(f"fields is a list of {min_fields}-{_MAX_FIELDS} {{target, value}}")
    parsed_fields = []
    for field in fields:
        if not isinstance(field, dict) or set(field) != {"target", "value"}:
            raise BadRequest("a field is {target, value}")
        value = field["value"]
        if isinstance(value, dict) and set(value) == {"text"} and isinstance(value["text"], str):
            parsed_value = {"text": value["text"][:500]}
        elif isinstance(value, dict) and set(value) == {"secret"} and value["secret"] in LOGIN_SECRETS:
            parsed_value = {"secret": value["secret"]}
        else:
            raise BadRequest('a value is {"text": "..."} or {"secret": "password"|"username"}')
        parsed_fields.append({"target": _parse_identifier(field["target"]), "value": parsed_value})
    check = step.get("check") or []
    if not isinstance(check, list) or len(check) > _MAX_CHECKS:
        raise BadRequest(f"check is a list of up to {_MAX_CHECKS} checkbox identifiers")
    return {"fields": parsed_fields, "check": [_parse_identifier(c) for c in check],
            "submit": _parse_identifier(step.get("submit"))}


def _login_frame(page, req: dict):
    """The frame the login runs in. The page itself must be on the login's
    origin, the origin its record is stored under; when the record names a
    ``frame`` origin (a form embedded from the site's login host), the login
    runs in the one frame on that origin. None when the page is elsewhere or
    no frame, or more than one, is on the frame origin."""
    if not same_https_origin(page.url, req["origin"]):
        return None
    if req.get("frame") is None:
        return page.main_frame
    matches = [f for f in page.frames if f is not page.main_frame
               and not f.is_detached() and same_https_origin(f.url, req["frame"])]
    return matches[0] if len(matches) == 1 else None


class _Tainted(Exception):
    """A secret's field lost focus mid-typing: some of it may be elsewhere."""


def parse_login_request(body: Any) -> dict:
    """A sign-in's page work: the origin the page is on, the login function and
    its arguments. Returns ``{origin, function, steps, success_text}``.

    ``form-fill-submit``: ``{fields: [{target, value}], check?: [target],
    submit: target, success_text?}`` — fill, tick, click, on one page.
    ``form-fill-submit-steps``: ``{steps: [{fields, check?, submit}],
    success_text?}`` — the same, page after page (email, Next, password, Sign
    in). Either may name ``frame``: the https origin of the frame that holds
    the form, when the site embeds it from its login host; the page itself
    must still be on ``origin``. A value is ``{"text": ...}`` or ``{"secret": "password"}``; the
    password must be used at least once."""
    if not isinstance(body, dict):
        raise BadRequest("body must be an object")
    origin = exact_origin(body.get("origin", ""))
    if origin is None or origin[0] != "https":
        raise BadRequest("origin must be an https origin")
    function, args = body.get("function"), body.get("args")
    if function not in LOGIN_FUNCTIONS:
        raise BadRequest(f"function is one of {list(LOGIN_FUNCTIONS)}")
    if not isinstance(args, dict):
        raise BadRequest("args must be an object")
    if function == "form-fill-submit":
        if set(args) - {"fields", "check", "submit", "success_text", "frame"}:
            raise BadRequest("form-fill-submit args are {fields, check?, submit, success_text?, frame?}")
        steps = [_parse_step({k: v for k, v in args.items() if k not in ("success_text", "frame")})]
    else:
        if set(args) - {"steps", "success_text", "frame"}:
            raise BadRequest(f"{function} args are {{steps, success_text?, frame?}}")
        raw = args.get("steps")
        if not isinstance(raw, list) or not 1 <= len(raw) <= _MAX_STEPS:
            raise BadRequest(f"steps is a list of 1-{_MAX_STEPS} steps")
        # passkey-steps: the last submit starts the site's passkey sign-in;
        # steps may click without filling, and no password is typed.
        minimum = 0 if function == "passkey-steps" else 1
        steps = [_parse_step(step, min_fields=minimum) for step in raw]
    if function == "passkey-steps":
        if any(f["value"].get("secret") == "password" for step in steps for f in step["fields"]):
            raise BadRequest("a passkey login types no password")
    elif not any(f["value"].get("secret") == "password" for step in steps for f in step["fields"]):
        raise BadRequest("a login must type the password somewhere")
    success = args.get("success_text") or []
    if not isinstance(success, list) or not all(isinstance(t, str) and t for t in success):
        raise BadRequest("success_text must be a list of strings")
    frame = None
    if "frame" in args:
        raw = args["frame"]
        bare = isinstance(raw, str) and re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?", raw)
        frame = exact_origin(raw) if bare else None
        if frame is None or frame[0] != "https":
            raise BadRequest("frame must be a bare https origin (no path, query or spaces)")
    return {"origin": origin, "function": function, "steps": steps, "success_text": success[:5],
            "frame": frame}


# ── raw CDP, for the HTTP threads ──────────────────────────────────────


class Cdp:
    """Minimal CDP over the loopback debugging port, usable from any thread."""

    def __init__(self, port: int):
        self.port = port

    def _json(self, path: str) -> Any:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=2) as resp:
            return json.load(resp)

    def version(self) -> dict:
        return self._json("/json/version")

    def targets(self) -> list:
        return self._json("/json/list")

    def call(self, target_id: str, method: str, params: Optional[dict] = None,
             timeout: float = 2.0) -> dict:
        from websockets.sync.client import connect

        url = f"ws://127.0.0.1:{self.port}/devtools/page/{target_id}"
        with connect(url, open_timeout=timeout, close_timeout=0.5, max_size=None) as ws:
            ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            deadline = time.monotonic() + timeout
            while True:
                reply = json.loads(ws.recv(timeout=max(0.01, deadline - time.monotonic())))
                if reply.get("id") == 1:
                    return reply


def window_args(screen: str) -> list[str]:
    """Fill the Xvfb screen: there is no window manager to maximize the window."""
    match = re.fullmatch(r"([0-9]{3,5})x([0-9]{3,5})(x[0-9]+)?", screen)
    if not match:
        return []
    return ["--window-position=0,0", f"--window-size={match[1]},{match[2]}"]


def launch_options(cdp_port: int, screen: str) -> dict:
    """Chrome's launch options. Certificate errors are never ignored: lease pages
    can reach the dashboard on the lease network, and only its TLS certificate,
    which no lease hostname matches, keeps them out (see TOOL.md)."""
    return dict(
        channel="chrome", headless=False, no_viewport=True, chromium_sandbox=True,
        accept_downloads=True, ignore_https_errors=False,
        ignore_default_args=list(CHROME_IGNORED_DEFAULTS),
        args=[*chrome_args(), *window_args(screen), f"--remote-debugging-port={cdp_port}"],
    )


def _free_loopback_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ── human-paced input ──────────────────────────────────────────────────
#
# The operator drives this browser through an agent for accessibility; the
# input should arrive the way a person's does. Playwright's defaults do not:
# a click teleports the pointer to the element's centre with zero hold time,
# fill() inserts text with no key events at all, and type() sends keys with no
# gap. Sites' bot scoring reads exactly those timings.

#: Seconds between key presses, and the pointer's button hold.
KEY_GAP_S = (0.045, 0.16)
BUTTON_HOLD_S = (0.05, 0.12)
#: Seconds between pointer movement steps.
MOVE_STEP_S = (0.006, 0.016)

_HOLDS_FOCUS = "el => el === document.activeElement || el.contains(document.activeElement)"
#: A point at fractions (fx, fy) of the element's box, and whether the element
#: itself (or a descendant) is what receives a click there. The same fractions
#: of bounding_box() give the point in page coordinates, inside frames too.
_HIT_TEST = """(el, [fx, fy]) => {
  const r = el.getBoundingClientRect();
  const hit = document.elementFromPoint(r.left + r.width * fx, r.top + r.height * fy);
  return !!hit && (hit === el || el.contains(hit));
}"""


def _pause(low: float, high: float) -> None:
    time.sleep(random.uniform(low, high))


def pointer_path(start: tuple, end: tuple, rng=random) -> list:
    """Points from start to end along a gently curved path, eased at both ends."""
    (x0, y0), (x1, y1) = start, end
    dx, dy = x1 - x0, y1 - y0
    distance = math.hypot(dx, dy)
    steps = max(8, min(40, int(distance / 25)))
    bend = rng.uniform(-0.2, 0.2) * distance
    # control point: the midpoint pushed sideways, perpendicular to the line
    norm = distance or 1.0
    cx, cy = x0 + dx / 2 - dy / norm * bend, y0 + dy / 2 + dx / norm * bend
    points = []
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)
        u = 1 - t
        points.append((u * u * x0 + 2 * u * t * cx + t * t * x1,
                       u * u * y0 + 2 * u * t * cy + t * t * y1))
    return points


# ── the agent ──────────────────────────────────────────────────────────


class LeaseAgent(BrowserController):
    def __init__(self, profile_dir: Path = PROFILE_DIR, download_dir: Path = DOWNLOAD_DIR):
        super().__init__("lease", profile_dir, download_dir, start_url=None)
        self.cdp: Optional[Cdp] = None
        #: Last pointer position per page, so each move starts where the last ended.
        self._pointer: dict = {}
        #: Fields a sign-in typed a secret into, to clear when it ends.
        self._secret_fields: list = []
        #: (CDP session, authenticator id) while a passkey enrollment is open.
        self._enrolling = None
        self._enroll_deadline = 0.0
        self.page_target_id: Optional[str] = None
        self._playwright = None
        self._context = None
        self._jobs: "queue.Queue[tuple[str, dict, queue.Queue]]" = queue.Queue(maxsize=1)
        self._abort = threading.Event()
        #: Set while the operator (or a privileged operation) holds the lease:
        #: every command is refused, so none can start after take-control.
        self._locked = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._shutdown = threading.Event()
        self._downloads: list = []
        #: Set when the operator hands control back: the next command follows
        #: the tab the operator left in front, not the one the agent last used.
        self._follow_visible = threading.Event()
        #: Response captures (observe.py), owned by the command thread. The
        #: response handler only queues matches; bodies are read in _drain.
        self._captures: dict = {}
        self._capture_seq = 0
        self._captured_bytes = 0
        self._pending: list = []
        #: URLs request commands fetched (url -> when), so their own
        #: responses, which may finish after the command returns, are not
        #: recorded as something the app loaded.
        self._own_requests: dict = {}
        #: The request inventory (observe.Inventory) while one exists, and the
        #: finished requests waiting to be described in _drain.
        self._inventory = None
        self._inventory_pending: list = []
        #: The operator's response rules, origin -> [rule]; the dashboard
        #: sends the current set with every capture and request command.
        self._rules: dict = {}
        #: Memory and disk quotas, set at launch (observe.Quotas).
        self._quotas = observe.Quotas.from_env(os.environ)
        #: The newest app headers per https host, learned from what the page
        #: sends; never returned (credentials).
        self._headers: dict = {}
        #: When the lease was locked: [start, end or None]. No request body is
        #: recorded from a request started inside one (credentials).
        self._lock_spans: list = []
        #: Lease files kept by capture and request, id -> size (disk quota).
        self._files: dict = {}
        #: Website notifications Chrome showed (notifications.py).
        self._notifications = notifications.Ring()
        #: Permissions the permission command granted, origin -> names.
        self._granted: dict = {}

    # browser lifecycle

    def start(self) -> None:
        from patchright.sync_api import sync_playwright

        self.profile_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.download_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        # A Chrome killed outright (OOM, host crash, docker kill) leaves its
        # profile lock naming the old container's hostname, and the next start
        # stops at "profile in use by another computer". Only this lease holds
        # the profile (one container name per profile), so the lock is stale.
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            (self.profile_dir / name).unlink(missing_ok=True)
        self._serve_notifications()
        port = _free_loopback_port()
        self._playwright = sync_playwright().start()
        self._context = self._playwright.chromium.launch_persistent_context(
            str(self.profile_dir), **launch_options(port, os.environ.get("BROWSER_SCREEN", "")))
        # Downloads are caught on every tab, including tabs the operator opens.
        for page in self._context.pages:
            self._watch(page)
        self._context.on("page", self._watch)
        # Captures read the requests Playwright already reports for every
        # page (its Network domain is on regardless); nothing is intercepted.
        # Only finished requests: a long-poll or a stream never stalls a read.
        self._context.on("requestfinished", self._on_finished)
        pages = self._context.pages
        self._select(pages[0] if pages else self._context.new_page())
        self.cdp = Cdp(port)

    def _serve_notifications(self) -> None:
        """Be the desktop's notification service before Chrome starts, so Chrome
        hands its notifications here. Without a session bus Chrome draws its own
        pop-ups and the ring stays empty."""
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            return
        ready = threading.Event()

        def serve() -> None:
            try:
                notifications.serve(self._notifications, ready, self._shutdown)
            except Exception as exc:                 # noqa: BLE001
                print(f"lease agent: notification service stopped: {exc}", file=sys.stderr)
            finally:
                ready.set()

        threading.Thread(target=serve, name="notifications", daemon=True).start()
        ready.wait(5.0)

    # page selection (command thread)

    def _watch(self, page) -> None:
        page.on("download", lambda download: self._downloads.append(download))

    def _target_id(self, page) -> str:
        session = self._context.new_cdp_session(page)
        try:
            return session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
        finally:
            session.detach()

    def _select(self, page) -> None:
        """Make *page* the command channel's page; health and abort follow it."""
        self.page = page
        self.page_target_id = self._target_id(page)

    def _live_pages(self) -> list:
        return [p for p in self._context.pages if not p.is_closed()]

    @staticmethod
    def _usable(page) -> bool:
        try:
            return not page.is_closed() and not page.main_frame.is_detached()
        except Exception:
            return False

    def _visible_page(self, pages: list):
        """The tab in front of the window (what the operator sees), if any.
        Asked over CDP with a 0.3 s bound per tab, as health() does: a tab
        stuck in a script loop must not block the command thread, and
        abort() cannot free a Playwright evaluate (review of d168cd064)."""
        for page in pages:
            try:
                reply = self.cdp.call(self._target_id(page), "Runtime.evaluate",
                                      {"expression": "document.visibilityState",
                                       "returnByValue": True}, timeout=0.3)
                if reply.get("result", {}).get("result", {}).get("value") == "visible":
                    return page
            except Exception:
                continue
        return None

    def _titles(self) -> dict:
        """target id -> title from Chrome's target list: no script runs in
        the page, so a hung tab cannot stall tabs or tab."""
        try:
            return {t.get("id"): t.get("title", "") for t in self.cdp.targets()}
        except Exception:
            return {}

    def _need_page(self):
        """The page to run a command on, retargeted when the current one is
        gone (closed, or its frame detached, as a transient Google runner page
        does) or when the operator has just handed control back. Retargets to
        the visible tab, else the newest live tab, else a new tab."""
        current = self.page
        follow = self._follow_visible.is_set()
        if current is not None and not follow and current in self._context.pages \
                and self._usable(current):
            return current
        self._follow_visible.clear()
        pages = [p for p in self._live_pages() if self._usable(p)]
        chosen = self._visible_page(pages) or (pages[-1] if pages else None)
        if chosen is None:
            chosen = self._context.new_page()
        if chosen is not current:
            self._select(chosen)
        return self.page

    def tabs(self) -> list:
        current = self._need_page()
        titles = self._titles()
        out = []
        for index, page in enumerate(self._live_pages()[:MAX_TABS]):
            target_id = self._target_id(page)
            out.append({"index": index, "target_id": target_id, "url": page.url,
                        "title": titles.get(target_id, ""), "current": page is current})
        return out

    def _permission(self, page, args: dict) -> dict:
        """Grant, reset or read site permissions, as a person does in Chrome's
        site settings. Grants are Chrome's permission overrides
        (Browser.grantPermissions): they hold for this browser, so a new lease
        grants again. ``reset`` removes this lease's grants for the origin and
        the profile's own setting applies again."""
        origin = args.get("origin") or observe.any_origin(page.url)
        if origin is None:
            raise CommandError("no origin: give origin, or select an http(s) tab")
        action = args["action"]
        try:
            if action == "grant":
                names = self._granted.get(origin, set()) | set(args["permissions"])
                self._context.grant_permissions(sorted(names), origin=origin)
                self._granted[origin] = names
            elif action == "reset":
                remove = set(args.get("permissions") or self._granted.get(origin, set()))
                left = self._granted.get(origin, set()) - remove
                self._granted = {o: n for o, n in self._granted.items() if o != origin}
                if left:
                    self._granted[origin] = left
                # Chrome resets every override at once; grant back the rest.
                self._context.clear_permissions()
                for other, names in self._granted.items():
                    self._context.grant_permissions(sorted(names), origin=other)
        except Exception as exc:                     # an unknown permission name
            # Playwright keeps a refused name in its own record and sends it
            # with every later grant; start that record over from ours.
            try:
                self._context.clear_permissions()
                for other, kept in self._granted.items():
                    self._context.grant_permissions(sorted(kept), origin=other)
            except Exception:
                pass
            raise CommandError(f"permission {action} failed: {exc}") from None
        out = {"origin": origin, "granted": sorted(self._granted.get(origin, set()))}
        if observe.any_origin(page.url) == origin:
            names = args.get("permissions") or out["granted"] or ["notifications"]
            out["state"] = page.evaluate(
                "names => Promise.all(names.map(n => navigator.permissions.query({name: n})"
                ".then(s => [n, s.state], () => [n, 'unknown']))).then(Object.fromEntries)",
                names, isolated_context=False)
        return out

    def new_tab(self, args: dict) -> dict:
        """Open a new tab (a new page and, for a page it then loads, a fresh
        renderer), select it, and load *url* when given."""
        page = self._context.new_page()
        page.bring_to_front()
        self._select(page)
        if "url" in args:
            page.goto(args["url"], wait_until="domcontentloaded", timeout=args["timeout_ms"])
        pages = self._live_pages()
        return {"index": pages.index(page) if page in pages else len(pages) - 1,
                "target_id": self.page_target_id, "url": page.url}

    def close_tab(self, args: dict) -> dict:
        """Close a tab (the selected one by default). The lease always keeps a
        page: closing the last tab opens a blank one first. The next command
        runs on the visible tab, or the newest."""
        pages = self._live_pages()
        if "index" in args:
            if args["index"] >= len(pages):
                raise CommandError(f"no tab {args['index']}: {len(pages)} open (see tabs)")
            page = pages[args["index"]]
        elif "target_id" in args:
            page = next((p for p in pages if self._target_id(p) == args["target_id"]), None)
            if page is None:
                raise CommandError("no open tab has that target_id (see tabs)")
        else:
            page = self._need_page()
        if len(pages) <= 1:
            self._context.new_page()
        page.close()
        self._follow_visible.set()          # select what's in front now
        current = self._need_page()
        return {"closed": True, "open": len(self._live_pages()), "current_url": current.url}

    def select_tab(self, args: dict) -> dict:
        pages = self._live_pages()
        if "index" in args:
            if args["index"] >= len(pages):
                raise CommandError(f"no tab {args['index']}: {len(pages)} open (see tabs)")
            page = pages[args["index"]]
        else:
            page = next((p for p in pages if self._target_id(p) == args["target_id"]), None)
            if page is None:
                raise CommandError("no open tab has that target_id (see tabs)")
        if not self._usable(page):
            raise CommandError("that tab's page is detached; choose another (see tabs)")
        page.bring_to_front()
        self._select(page)
        return {"index": pages.index(page), "target_id": self.page_target_id,
                "url": page.url, "title": self._titles().get(self.page_target_id, "")}

    def close(self) -> None:
        try:
            if self._context:
                self._context.close()
        finally:
            if self._playwright:
                self._playwright.stop()

    # health and abort (HTTP threads)

    def health(self) -> dict:
        report = {"browser": False, "context": False, "page": False}
        try:
            self.cdp.version()
            report["browser"] = True
            pages = [t for t in self.cdp.targets() if t.get("type") == "page"]
            report["context"] = bool(pages)
            if any(t.get("id") == self.page_target_id for t in pages):
                reply = self.cdp.call(self.page_target_id, "Runtime.evaluate",
                                      {"expression": "1", "returnByValue": True})
                report["page"] = reply.get("result", {}).get("result", {}).get("value") == 1
        except Exception:
            pass
        report["healthy"] = all(report.values())
        # Not part of health: the newest notification's number, so the broker
        # reads the ring only when something new arrived.
        report["notifications"] = self._notifications.latest()
        return report

    def abort(self) -> dict:
        if self._idle.is_set():
            return {"stopped": True, "running": False}
        self._abort.set()
        for method in ("Runtime.terminateExecution", "Page.stopLoading"):
            try:
                self.cdp.call(self.page_target_id, method, timeout=0.3)
            except Exception:
                pass
        return {"stopped": self._idle.wait(ABORT_WAIT_S), "running": True}

    # command thread

    def set_locked(self, locked: bool) -> dict:
        """Lock refuses every new command; locking also stops the running one."""
        if locked:
            if not self._locked.is_set():
                self._lock_spans.append([time.time(), None])
                del self._lock_spans[:-1000]
            self._locked.set()
            stopped = self.abort()
        else:
            if self._lock_spans and self._lock_spans[-1][1] is None:
                self._lock_spans[-1][1] = time.time()
            # Handing control back: the next command follows the operator's
            # visible tab (resolved on the command thread, Playwright's own).
            self._follow_visible.set()
            self._locked.clear()
            stopped = {"stopped": True, "running": not self._idle.is_set()}
        return {"locked": self._locked.is_set(), **stopped}

    def submit(self, op: str, args: dict, timeout_s: float) -> dict:
        if self._locked.is_set():
            raise Locked()
        reply: queue.Queue = queue.Queue(maxsize=1)
        try:
            self._jobs.put_nowait((op, args, reply))
        except queue.Full:
            raise CommandError("busy") from None
        return reply.get(timeout=timeout_s)

    def serve_commands(self) -> None:
        """Run on the thread that started the browser until shutdown."""
        while not self._shutdown.is_set():
            try:
                op, args, reply = self._jobs.get(timeout=0.2 if self._observing() else 0.5)
            except queue.Empty:
                self._pump()
                continue
            self._abort.clear()
            self._idle.clear()
            try:
                if op == "__internal__":
                    reply.put({"ok": True, "result": self.run_internal(args["op"], args["payload"])})
                    continue
                if self._locked.is_set():  # locked while this command waited in the queue
                    raise Aborted()
                reply.put({"ok": True, "result": self.run(op, args)})
            except Aborted:
                reply.put({"ok": False, "error": "aborted"})
            except Exception as exc:
                reply.put({"ok": False, "error": _error_text(exc)})
            finally:
                self._idle.set()

    def _check_abort(self) -> None:
        if self._abort.is_set():
            raise Aborted()

    def _human_click(self, page, locator, timeout_ms: int) -> None:
        """Move the pointer along a path to a point inside the element, then
        press and release. An element that is disabled, or a point it would
        not receive (covered, zero-sized), falls back to Playwright's click,
        which waits for it or reports why.

        Not ``click(trial=True)``: measured on patchright 1.63, a trial click
        really clicks, so every click would have landed twice."""
        self._bounded(lambda t: locator.wait_for(state="visible", timeout=t), timeout_ms)
        self._bounded(lambda t: locator.scroll_into_view_if_needed(timeout=t), timeout_ms)
        fx, fy = random.uniform(0.3, 0.7), random.uniform(0.3, 0.7)
        box = locator.bounding_box()
        if not box or not locator.is_enabled() or not locator.evaluate(_HIT_TEST, [fx, fy]):
            self._bounded(lambda t: locator.click(timeout=t), timeout_ms)
            return
        target = (box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)
        start = self._pointer.get(id(page)) or (random.uniform(200, 900), random.uniform(150, 600))
        for x, y in pointer_path(start, target):
            page.mouse.move(x, y)
            _pause(*MOVE_STEP_S)
        self._pointer[id(page)] = target
        page.mouse.down()
        _pause(*BUTTON_HOLD_S)
        page.mouse.up()

    def _human_type(self, page, text: str) -> None:
        for char in text:
            self._check_abort()
            page.keyboard.type(char)
            _pause(*KEY_GAP_S)

    def _bounded(self, action: Callable[[int], Any], timeout_ms: int) -> Any:
        """Run ``action(attempt_ms)`` in attempts of at most ATTEMPT_MS until it
        succeeds, the command's timeout passes, or the command is aborted."""
        from patchright.sync_api import TimeoutError as PlaywrightTimeout

        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            self._check_abort()
            remaining = int((deadline - time.monotonic()) * 1000)
            if remaining <= 0:
                raise CommandError(f"timed out after {timeout_ms} ms")
            try:
                return action(min(ATTEMPT_MS, remaining))
            except PlaywrightTimeout:
                continue

    def _locator(self, target: tuple):
        page = self._need_page()
        kind = target[0]
        if kind == "frame":
            _, by, value = target[:3]
            frame = next((f for f in page.frames if (f.url if by == "url" else f.name) == value), None)
            if frame is None:
                raise CommandError(f"no frame with that {by} (see frames)")
            return self._locator_in(frame, target[3:])
        if kind == "ref":
            return page.locator(f"aria-ref={target[1]}")
        if kind == "css":
            return page.locator(f"css={target[1]}").first
        if kind == "role":
            return self._semantic_locator(page, "role", target[2], target[1])
        return self._semantic_locator(page, kind, target[1])

    def _locator_in(self, frame, target: tuple):
        kind = target[0]
        if kind == "css":
            return frame.locator(f"css={target[1]}").first
        if kind == "role":
            return self._semantic_locator(frame, "role", target[2], target[1])
        return self._semantic_locator(frame, kind, target[1])

    def _click_at(self, page, x: float, y: float) -> None:
        """Move the pointer along a path to (x, y) and press, as a person
        would: the same pacing as an element click."""
        start = self._pointer.get(id(page)) or (random.uniform(200, 900), random.uniform(150, 600))
        for px, py in pointer_path(start, (x, y)):
            page.mouse.move(px, py)
            _pause(*MOVE_STEP_S)
        self._pointer[id(page)] = (x, y)
        page.mouse.down()
        _pause(*BUTTON_HOLD_S)
        page.mouse.up()

    @classmethod
    def _field_key(cls, line):
        """``(indent, key)`` without the value, when *line* is a text-entry node
        header; else None. The role begins the key (Playwright createKey), quoted
        or not, with the name optional (empty / >900 chars / a regex form give no
        name). Attribute groups and a value colon never appear inside an unquoted
        key, because a name needing ``: `` forces the whole key to be quoted."""
        m = re.match(r"^(\s*)-\s+(.*)$", line)
        if m is None:
            return None
        indent, rest = m.group(1), m.group(2)
        if rest.startswith("'"):
            j = 1
            while j < len(rest):
                if rest[j] == "'":
                    if rest[j + 1:j + 2] == "'":
                        j += 2
                        continue
                    break
                j += 1
            else:
                return None  # unterminated quote: not a key we understand
            key = rest[:j + 1]
            role = key[1:-1].replace("''", "'").split(" ", 1)[0]
            return (indent, key) if role in _FIELD_ROLES else None
        role = rest.split(" ", 1)[0].split('"', 1)[0].rstrip(":")
        if role not in _FIELD_ROLES:
            return None
        idx = rest.find(": ")
        if idx != -1:
            return indent, rest[:idx]           # inline value after the key
        return indent, rest[:-1] if rest.endswith(":") else rest  # value is in child lines

    @classmethod
    def _strip_field_values(cls, snapshot):
        """Remove the entered value from every text-entry node of an aria snapshot.

        ``aria_snapshot`` serializes a field's value either inline
        (``- textbox "Label": value``) or on child lines (a placeholder puts it
        on a ``- text:`` child). The value is the field's contents and can be a
        password -- browser autofill, or a show-password toggle that makes the
        input ``type=text``. Returning it put the plaintext into the command
        response and the caller's transcript, a secret an ordinary session must
        never read, though the command API has no password op (incident
        2026-10-04). We keep only each field node's key (role, name, ref) and drop
        its value, inline or in the whole child subtree. Structural, so there is
        no value-escaping, unnamed-field, quoted-key, type-toggle, contenteditable
        or read-timing bypass (reviews of 239aa09e7 / cc9f8d62d).

        Residual (low): a password input nested inside a ``<label>`` that labels
        another control contributes its value to THAT control's accessible name
        (Playwright embeddedInLabel). Line stripping cannot reach a value folded
        into another node's name; a page with that structure is the only gap."""
        if not isinstance(snapshot, str) or not snapshot:
            return snapshot
        lines = snapshot.splitlines()
        out: list[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            i += 1
            parsed = cls._field_key(line)
            if parsed is None:
                out.append(line)
                continue
            indent, key = parsed
            out.append(f"{indent}- {key}")  # key kept; inline value (if any) dropped
            base = len(indent)
            # Drop the whole child subtree: placeholder/text/value nodes and any
            # contenteditable content, so a child-line value cannot survive.
            while i < len(lines) and lines[i].strip() and (
                    len(lines[i]) - len(lines[i].lstrip())) > base:
                i += 1
        return "\n".join(out) + ("\n" if snapshot.endswith("\n") else "")

    def run_internal(self, op: str, payload: dict) -> Any:
        """Broker-only jobs (never caller commands): sign-in page work."""
        self._expire_enrollment()
        if op == "login_check":
            return self.login_check(payload["req"])
        if op == "login_submit":
            return self.login_submit(payload["req"], payload["credentials"])
        if op == "login_cleanup":
            return self.login_cleanup()
        if op == "passkey_enroll_start":
            return self.passkey_enroll_start()
        if op == "passkey_enroll_finish":
            return self.passkey_enroll_finish()
        if op == "passkey_login":
            return self.passkey_login(payload["req"], payload["credential"], payload["credentials"])
        raise CommandError(f"unknown internal job: {op}")

    # passkeys: Chrome's virtual authenticator, driven only by the broker

    def _authenticator(self, page) -> tuple:
        session = page.context.new_cdp_session(page)
        session.send("WebAuthn.enable", {"enableUI": False})
        added = session.send("WebAuthn.addVirtualAuthenticator", {"options": VIRTUAL_AUTHENTICATOR})
        return session, added["authenticatorId"]

    def _drop_authenticator(self, held) -> None:
        if not held:
            return
        session, authenticator_id = held
        for method, params in (("WebAuthn.removeVirtualAuthenticator", {"authenticatorId": authenticator_id}),
                               ("WebAuthn.disable", {})):
            try:
                session.send(method, params)
            except Exception:
                pass
        try:
            session.detach()
        except Exception:
            pass

    def _passkey_wait(self, page, asserted: list) -> dict:
        """Success is the passkey actually used (Chrome reports the
        authenticator's assertion) and then no refusal or verification text
        for SIGNED_IN_SETTLE_S; a passkey page has no password field to watch."""
        deadline = time.monotonic() + 30
        since = None
        while time.monotonic() < deadline:
            page.wait_for_timeout(500)
            try:
                body = page.main_frame.locator("body").inner_text().lower()
            except Exception:
                continue  # navigating
            if any(term in body for term in VERIFICATION_TERMS):
                return {"authenticated": False, "human_required": True, "reason": "verification-required"}
            if not asserted:
                continue
            if any(term in body for term in REFUSAL_TERMS):
                return {"authenticated": False, "reason": "refused"}
            if since is None:
                since = time.monotonic()
            elif time.monotonic() - since >= SIGNED_IN_SETTLE_S:
                return {"authenticated": True, "reason": "passkey-asserted"}
        return {"authenticated": False, "reason": "passkey-asserted-timeout" if asserted else "passkey-not-requested"}

    def _expire_enrollment(self) -> None:
        if self._enrolling and time.monotonic() > self._enroll_deadline:
            held, self._enrolling = self._enrolling, None
            self._drop_authenticator(held)

    def passkey_enroll_start(self) -> dict:
        """Give the page an empty virtual authenticator, so the site's passkey
        enrollment (the operator or the caller clicks it) creates the key
        there instead of anywhere Chrome would keep it."""
        self._drop_authenticator(self._enrolling)
        self._enrolling = self._authenticator(self._need_page())
        self._enroll_deadline = time.monotonic() + ENROLL_WINDOW_S
        return {"ready": True, "window_s": ENROLL_WINDOW_S}

    def passkey_enroll_finish(self) -> dict:
        """The one credential the enrollment created, for the dashboard to
        seal; the authenticator is removed on every path."""
        self._expire_enrollment()
        held, self._enrolling = self._enrolling, None
        if not held:
            return {"enrolled": False, "reason": "not-started-or-expired"}
        try:
            session, authenticator_id = held
            found = session.send("WebAuthn.getCredentials", {"authenticatorId": authenticator_id})
            credentials = found.get("credentials") or []
            if len(credentials) != 1:
                return {"enrolled": False, "reason": "no-credential" if not credentials else "several"}
            c = credentials[0]
            return {"enrolled": True, "credential": {
                "credential_id": c["credentialId"], "rp_id": c.get("rpId"),
                "user_handle": c.get("userHandle"), "private_key": c["privateKey"]}}
        finally:
            self._drop_authenticator(held)

    def passkey_login(self, req: dict, credential: dict, credentials: dict) -> dict:
        """Load the passkey into a fresh virtual authenticator, run the steps
        (the last submit starts the site's passkey sign-in), wait for the
        outcome; remove the authenticator on every path."""
        page = self._need_page()
        if _login_frame(page, req) is None:
            credentials.clear(); credential.clear()
            return {"authenticated": False, "reason": "origin"}
        frame = self._fresh_login_document(page, req)
        if frame is None:
            credentials.clear(); credential.clear()
            return {"authenticated": False, "reason": "fresh-document"}
        origin = req["frame"] or req["origin"]
        held = None
        handover = False
        self._secret_fields = []
        try:
            held = self._authenticator(page)
            session, authenticator_id = held
            asserted = []
            session.on("WebAuthn.credentialAsserted", lambda event: asserted.append(True))
            session.send("WebAuthn.addCredential", {"authenticatorId": authenticator_id, "credential": {
                "credentialId": credential["credential_id"], "isResidentCredential": True,
                "rpId": credential["rp_id"], "privateKey": credential["private_key"],
                "userHandle": credential.get("user_handle"), "signCount": 0}})
            credential.clear()
            for index, step in enumerate(req["steps"]):
                if index:
                    waiting = self._await_step(page, frame, req, step)
                    if waiting is not None:
                        handover = waiting.get("human_required", False)
                        return waiting
                for field in step["fields"]:
                    if "secret" in field["value"] and field["value"]["secret"] not in credentials:
                        return {"authenticated": False, "reason": "field-not-provisioned"}
                    refused = self._fill_field(page, frame, origin, field, credentials)
                    if refused is not None:
                        return refused
                for spec in step["check"]:
                    refused = self._tick(page, frame, origin, spec)
                    if refused is not None:
                        return refused
                submit = self._login_target(frame, step["submit"])
                if submit.count() != 1:
                    return {"authenticated": False, "reason": "locator"}
                self._human_click(page, submit, 5000)
            outcome = self._passkey_wait(page, asserted)
            handover = outcome.get("human_required", False)
            return outcome
        except _Tainted:
            return {"authenticated": False, "reason": "focus"}
        except Exception:
            return {"authenticated": False, "reason": "error"}  # no CDP text echoed
        finally:
            credential.clear()
            credentials.clear()
            self._drop_authenticator(held)
            if not handover:
                for handle in self._secret_fields:
                    try:
                        handle.fill("", timeout=2000)
                    except Exception:
                        pass
            self._secret_fields = []

    def submit_internal(self, op: str, payload: dict, timeout_s: float) -> dict:
        """Queue a broker job. Runs even while the lease is locked (the lock is
        against the caller, and sign-in runs under it)."""
        reply: queue.Queue = queue.Queue(maxsize=1)
        try:
            self._jobs.put_nowait(("__internal__", {"op": op, "payload": payload}, reply))
        except queue.Full:
            raise CommandError("busy") from None
        return reply.get(timeout=timeout_s)

    def run(self, op: str, args: dict) -> Any:
        self._expire_enrollment()
        if "_rules" in args:
            self._rules = args["_rules"]
        if op == "tabs":
            return self.tabs()
        if op == "tab_new":
            return self.new_tab(args)
        if op == "tab_close":
            return self.close_tab(args)
        if op == "tab":
            return self.select_tab(args)
        if op == "notifications":
            return self._notifications.since(args["since"])
        page = self._need_page()
        if op == "permission":
            return self._permission(page, args)
        timeout = args["timeout_ms"]
        if op == "url":
            return page.url
        if op == "title":
            return page.title()
        if op == "goto":
            page.goto(args["url"], wait_until="domcontentloaded", timeout=timeout)
            self._check_abort()
            return {"url": page.url, "title": page.title()}
        if op == "snapshot":
            return self._strip_field_values(page.locator(":root").aria_snapshot(mode="ai"))
        if op == "screenshot":
            png = page.screenshot(full_page=args["full_page"])
            return {"png_base64": base64.b64encode(png).decode(), "bytes": len(png)}
        if op == "text":
            if "target" in args:
                locator = self._locator(args["target"])
                text = self._bounded(lambda t: locator.inner_text(timeout=t), timeout)
            else:
                text = page.locator("body").inner_text()
            return text[:MAX_TEXT_CHARS]
        if op == "click":
            if "x" in args:
                self._click_at(page, args["x"], args["y"])
                return {"clicked": True, "x": args["x"], "y": args["y"]}
            locator = self._locator(args["target"])
            self._human_click(page, locator, timeout)
            return {"clicked": True}
        if op == "fill":
            locator = self._locator(args["target"])
            self._human_click(page, locator, timeout)
            if not locator.evaluate(_HOLDS_FOCUS):
                self._bounded(lambda t: locator.focus(timeout=t), timeout)
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            self._human_type(page, args["value"])
            return {"filled": True, "characters": len(args["value"])}
        if op == "type":
            if "target" in args:
                locator = self._locator(args["target"])
                self._bounded(lambda t: locator.focus(timeout=t), timeout)
            text = args["text"]
            self._human_type(page, text)
            return {"typed": True, "characters": len(text)}
        if op == "press":
            if "target" in args:
                locator = self._locator(args["target"])
                self._bounded(lambda t: locator.press(args["key"], timeout=t), timeout)
            else:
                page.keyboard.press(args["key"])
            return {"pressed": args["key"]}
        if op == "wait":
            return self._wait(page, args, timeout)
        if op == "download":
            return self._download(page, args, timeout)
        if op == "frames":
            # The page's frames, so a caller can find an embedded document
            # (an inline PDF viewer) and fetch it. URLs only; nothing runs.
            main = page.main_frame
            return [{"name": f.name, "url": f.url} for f in page.frames
                    if f is not main and f.url and f.url != "about:blank"][:50]
        if op == "fetch":
            return self._request(page, {"url": args["url"], "method": "GET"}, timeout)
        if op == "capture":
            return self._capture(page, args)
        if op == "inventory":
            return self._inventory_op(args)
        if op == "evaluate":
            return self._evaluate(page, args, timeout)
        if op == "request":
            return self._request(page, args, timeout)
        raise CommandError(f"unknown operation: {op}")  # unreachable after validation

    # sign-in (auto-8q7oe.9) — run as jobs on the Playwright thread

    def _login_target(self, page, spec: dict):
        """The FULL locator for a login identifier, so a uniqueness check
        counts every match (``_semantic_locator`` returns ``.first``, which
        makes ``count() == 1`` pass whenever anything matches)."""
        kind, name = spec["kind"], spec["name"]
        if kind == "label":
            return page.get_by_label(name, exact=True)
        if kind == "role":
            return page.get_by_role(spec["role"], name=name, exact=True)
        if kind == "placeholder":
            return page.get_by_placeholder(name, exact=True)
        return page.locator(f'[name="{name}"]')  # name is [A-Za-z0-9_.:\[\]-] only

    def _step_targets(self, step: dict) -> list:
        return [f["target"] for f in step["fields"]] + step["check"] + [step["submit"]]

    def _fresh_login_document(self, page, req: dict):
        """Reload the sign-in page before any secret is typed, and wait until
        the login's frame and every first-step target are back. A fresh
        document ends whatever an earlier page script left running (a key
        listener, a field poll, a fetch wrapper), so nothing the agent
        planted with ``evaluate`` sees the credential (coordinator review,
        2026-10-28). The frame, or None when the form doesn't come back."""
        page.reload(wait_until="domcontentloaded", timeout=30_000)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            frame = _login_frame(page, req)
            if frame is not None and all(self._login_target(frame, spec).count() == 1
                                         for spec in self._step_targets(req["steps"][0])):
                return frame
            page.wait_for_timeout(250)
        return None

    def login_check(self, req: dict) -> dict:
        """The page is on the login's exact HTTPS origin and every target of
        the FIRST step resolves to exactly one element. No secret exists yet."""
        page = self._need_page()
        frame = _login_frame(page, req)
        if frame is None:
            return {"ok": False, "reason": "origin"}
        for spec in self._step_targets(req["steps"][0]):
            if self._login_target(frame, spec).count() != 1:
                return {"ok": False, "reason": "locator"}
        return {"ok": True}

    def _await_step(self, page, frame, req: dict, step: dict) -> Optional[dict]:
        """Between steps: wait up to 20 s for the next step's first field,
        watching for another origin, a verification request or a refusal."""
        first = self._login_target(
            frame, step["fields"][0]["target"] if step["fields"] else step["submit"])
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if not same_https_origin(page.url, req["origin"]) \
                    or not same_https_origin(frame.url, req["frame"] or req["origin"]):
                return {"authenticated": False, "reason": "redirect-to-other-origin"}
            if first.count() == 1 and first.is_visible():
                return None
            body = frame.locator("body").inner_text().lower()
            if any(term in body for term in VERIFICATION_TERMS):
                return {"authenticated": False, "human_required": True,
                        "reason": "verification-required"}
            if any(term in body for term in REFUSAL_TERMS):
                return {"authenticated": False, "reason": "refused"}
            frame.wait_for_timeout(500)
        return {"authenticated": False, "reason": "next-step-timeout"}

    def _fill_field(self, page, frame, origin: str, field: dict, credentials: dict) -> Optional[dict]:
        """One field: origin, uniqueness, form action, input type and focus
        checks, then typing at a person's pace into THIS element. Returns a
        refusal, or None on success. Raises _Tainted if a secret may have
        gone elsewhere."""
        locator = self._login_target(frame, field["target"])
        if locator.count() != 1:
            return {"authenticated": False, "reason": "locator"}
        action = locator.evaluate(
            "el => el.form ? (el.form.getAttribute('action') === null ? location.href"
            " : el.form.action) : location.href")
        if not same_https_origin(action, origin):
            return {"authenticated": False, "reason": "form-action"}
        secret = "secret" in field["value"]
        input_type = (locator.get_attribute("type") or "text").lower()
        allowed = {"password"} if field["value"].get("secret") == "password" else {"text", "email", "tel"}
        if input_type not in allowed:
            return {"authenticated": False, "reason": "field-type"}
        value = credentials[field["value"]["secret"]] if secret else field["value"]["text"]
        if secret:
            # A handle to THIS element, not the locator: a locator is re-resolved
            # when used and could empty a matching field on the next page.
            self._secret_fields.append(locator.element_handle(timeout=5000))
        self._human_click(page, locator, 5000)
        locator.focus(timeout=5000)
        if not locator.evaluate("el => el === document.activeElement"):
            return {"authenticated": False, "reason": "focus"}
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        for char in value:
            # press_sequentially focuses THIS element first: a page script
            # that moves focus must not receive the secret.
            locator.press_sequentially(char, timeout=5000)
            _pause(*KEY_GAP_S)
        if not locator.evaluate("el => el === document.activeElement"):
            if secret:
                raise _Tainted()
            return {"authenticated": False, "reason": "focus"}
        return None

    def _tick(self, page, frame, origin: str, spec: dict) -> Optional[dict]:
        locator = self._login_target(frame, spec)
        if locator.count() != 1:
            return {"authenticated": False, "reason": "locator"}
        if (locator.get_attribute("type") or "").lower() != "checkbox" \
                and locator.get_attribute("role") != "checkbox":
            return {"authenticated": False, "reason": "not-a-checkbox"}
        if not same_https_origin(frame.url, origin):
            return {"authenticated": False, "reason": "origin"}
        if not locator.is_checked():
            self._human_click(page, locator, 5000)
        return None if locator.is_checked() else {"authenticated": False, "reason": "check"}

    def login_submit(self, req: dict, credentials: dict) -> dict:
        """Run the login function's steps: per step, fill each field and tick
        each box with every check, then submit; between steps wait for the
        next page; finally wait for the outcome and clean up (unless the page
        asks for a verification code, which passes to the operator)."""
        page = self._need_page()
        origin = req["origin"]
        handover = False
        if _login_frame(page, req) is None:
            credentials.clear()
            return {"authenticated": False, "reason": "origin"}
        frame = self._fresh_login_document(page, req)
        if frame is None:
            credentials.clear()
            return {"authenticated": False, "reason": "fresh-document"}
        # Field, form-action and frame checks run against the frame's origin;
        # the page itself must stay on the record's origin throughout.
        origin = req["frame"] or req["origin"]

        tainted = False
        self._secret_fields = []
        try:
            for index, step in enumerate(req["steps"]):
                if index:
                    waiting = self._await_step(page, frame, req, step)
                    if waiting is not None:
                        handover = waiting.get("human_required", False)
                        return waiting
                for field in step["fields"]:
                    if not same_https_origin(frame.url, origin):
                        return {"authenticated": False, "reason": "origin"}
                    if "secret" in field["value"] and field["value"]["secret"] not in credentials:
                        return {"authenticated": False, "reason": "field-not-provisioned"}
                    refused = self._fill_field(page, frame, origin, field, credentials)
                    if refused is not None:
                        return refused
                for spec in step["check"]:
                    refused = self._tick(page, frame, origin, spec)
                    if refused is not None:
                        return refused
                if not same_https_origin(frame.url, origin):
                    return {"authenticated": False, "reason": "origin"}
                submit = self._login_target(frame, step["submit"])
                if submit.count() != 1:
                    return {"authenticated": False, "reason": "locator"}
                # A submit button's formaction overrides its form's action.
                submit_action = submit.evaluate(
                    "el => el.hasAttribute('formaction') ? el.formAction"
                    " : (el.form ? (el.form.getAttribute('action') === null ? location.href"
                    " : el.form.action) : location.href)")
                if not same_https_origin(submit_action, origin):
                    return {"authenticated": False, "reason": "form-action"}
                self._human_click(page, submit, 5000)
            outcome = self._login_wait(page, frame, req)
            handover = outcome.get("human_required", False)
            return outcome
        except _Tainted:
            # Part of the secret may have gone elsewhere: the reload in
            # `finally` discards every typed value, wherever it landed.
            tainted = True
            return {"authenticated": False, "reason": "focus"}
        except Exception as exc:
            return {"authenticated": False, "reason": "error", "detail": _error_text(exc)[:120]}
        finally:
            credentials.clear()
            if not handover:
                # Every field that received a secret (a vaulted username too,
                # not only password inputs), wherever the sign-in stopped.
                for handle in self._secret_fields:
                    try:
                        handle.fill("", timeout=2000)
                    except Exception:
                        pass  # the element is gone with its page: nothing to clear
                self.login_cleanup()
            self._secret_fields = []
            if tainted:
                try:
                    page.reload(wait_until="domcontentloaded", timeout=30_000)
                except Exception:
                    pass

    def _login_wait(self, page, frame, req: dict) -> dict:
        """The outcome of a submitted sign-in, within 30 s.

        Success is the site no longer asking for the password: the password
        field is gone and stays gone for SIGNED_IN_SETTLE_S, with no refusal
        or verification text — whatever page the site shows next, at whatever
        URL (a same-URL interstitial or offer counts). A configured
        success_text that appears is success at once. A password field still
        (or again) on screen with refusal text is a refusal; verification
        text passes the lease to the operator. A move to another origin after
        submitting is not a failure: the next page is judged the same way."""
        origin, deadline = req["origin"], time.monotonic() + 30
        gone_since = None
        while time.monotonic() < deadline:
            page.wait_for_timeout(500)
            # An embedded login frame is often removed once the sign-in
            # succeeds (the page moves on); from then on read the page itself.
            # Once the form is submitted, the password has gone to the site's
            # own origin (form action and submitter checked before the click).
            # Where the site sends the browser next — its secure host, an SSO
            # hop, the account page — is judged like any page: Chase moves
            # www.chase.com to secure.chase.com after a good password.
            if frame.is_detached() or (frame is not page.main_frame
                                       and not same_https_origin(frame.url, req["frame"] or req["origin"])):
                view = page.main_frame
            elif frame is page.main_frame:
                view = page.main_frame
            else:
                view = frame
            try:
                found = [t for t in req["success_text"]
                         if view.get_by_text(t, exact=False).first.count()
                         and view.get_by_text(t, exact=False).first.is_visible()]
                body = view.locator("body").inner_text().lower()
                password_visible = view.locator("input[type=password]:visible").count() > 0
            except Exception:
                if view is frame and frame.is_detached():
                    continue  # the login frame went away mid-read; read the page next tick
                raise
            if found:
                return {"authenticated": True, "reason": "success-text"}
            if any(term in body for term in VERIFICATION_TERMS):
                return {"authenticated": False, "human_required": True, "reason": "verification-required"}
            if password_visible:
                gone_since = None
                if any(term in body for term in REFUSAL_TERMS):
                    return {"authenticated": False, "reason": "refused"}
                continue
            if any(term in body for term in REFUSAL_TERMS):
                gone_since = None  # an error page without a form is not a sign-in
                continue
            if gone_since is None:
                gone_since = time.monotonic()
            elif time.monotonic() - gone_since >= SIGNED_IN_SETTLE_S:
                return {"authenticated": True, "reason": "password-field-gone"}
        return {"authenticated": False, "reason": "timeout"}

    def login_cleanup(self) -> dict:
        """Step 6: clear every password input in every frame and confirm it;
        reload the page when that cannot be confirmed."""
        page = self._need_page()
        clear = ("() => { for (const el of document.querySelectorAll('input[type=password]'))"
                 " { el.value = ''; } return [...document.querySelectorAll('input[type=password]')]"
                 ".every(el => el.value === ''); }")
        confirmed = True
        for frame in page.frames:
            try:
                confirmed = frame.evaluate(clear) and confirmed
            except Exception:
                confirmed = False
        if not confirmed:
            page.reload(wait_until="domcontentloaded", timeout=30_000)
        return {"cleaned": True, "reloaded": not confirmed}

    def _wait(self, page, args: dict, timeout: int) -> dict:
        if "ms" in args:
            end = time.monotonic() + args["ms"] / 1000
            while (left := end - time.monotonic()) > 0:
                self._check_abort()
                page.wait_for_timeout(min(ATTEMPT_MS, left * 1000))
            return {"waited_ms": args["ms"]}
        if "url" in args:
            self._bounded(lambda t: page.wait_for_url(args["url"], timeout=t), timeout)
            return {"url": page.url}
        if "text" in args:
            locator = page.get_by_text(args["text"], exact=False).first
        else:
            locator = self._locator(args["target"])
        self._bounded(lambda t: locator.wait_for(state="visible", timeout=t), timeout)
        return {"visible": True}

    def _download(self, page, args: dict, timeout: int) -> dict:
        seen = len(self._downloads)
        locator = self._locator(args["target"])
        self._human_click(page, locator, timeout)
        deadline = time.monotonic() + timeout / 1000
        while len(self._downloads) == seen:
            self._check_abort()
            if time.monotonic() >= deadline:
                raise CommandError("no download started")
            page.wait_for_timeout(250)
        download = self._downloads[seen]
        file_id = secrets.token_hex(8)
        destination = self.download_dir / file_id
        download.save_as(str(destination))
        digest = hashlib.sha256()
        with destination.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return {"file": file_id, "suggested_name": download.suggested_filename,
                "size": destination.stat().st_size, "sha256": digest.hexdigest()}


    # capture, request and inventory (observe.py)

    def _observing(self) -> bool:
        return (any(c.active for c in self._captures.values()) or bool(self._pending)
                or bool(self._inventory and self._inventory.active) or bool(self._inventory_pending))

    def _locked_at(self, at: float) -> bool:
        """Whether the lease was locked (secure sign-in, or the operator in
        control) at *at*: a password is typed only then."""
        if self._locked.is_set():
            return True
        return any(start <= at <= (end if end is not None else at) for start, end in self._lock_spans)

    def _on_finished(self, request) -> None:
        """Playwright's requestfinished event (dispatched on the command
        thread). Learns the app's headers for the request's host, and queues
        the request for captures and the inventory; bodies are read in
        _drain. Nothing here calls back into the browser."""
        try:
            url, method = request.url, request.method
        except Exception:
            return
        if self._own_requests.pop(url, None) is not None:
            return                  # the agent's own request: neither learned from nor recorded
        origin = observe.https_origin(url)
        if origin is not None:
            self._learn_headers(request, origin, url)
        try:
            raw = float((request.timing or {}).get("startTime") or 0)
            started = raw / 1000 if raw > 0 else time.time()
        except Exception:
            started = time.time()
        locked = self._locked_at(started)
        inventory = self._inventory if self._inventory and self._inventory.active else None
        if inventory is not None and observe.any_origin(url) is not None:
            if len(self._inventory_pending) >= observe.MAX_PENDING:     # memory quota
                inventory.dropped += 1
            else:
                self._inventory_pending.append((request, time.time()))
        if origin is None or not self._captures:
            return
        path = urlparse(url).path or "/"
        for capture in self._captures.values():
            if capture.matches(origin, path, method, url):
                if len(self._pending) >= observe.MAX_PENDING:           # memory quota
                    capture.dropped += 1
                    continue
                self._pending.append((capture, request, time.time(), locked))

    def _learn_headers(self, request, origin: str, url: str) -> None:
        """The newest app headers sent to *origin*, kept here only; no reply
        carries them (credentials)."""
        try:
            sent = request.headers or {}
            referrer = sent.get("referer")
            page_origin = observe.https_origin(sent.get("origin") or "") or \
                observe.https_origin(referrer or "")
            headers = observe.request_headers(sent)
        except Exception:
            return
        if origin not in self._headers and len(self._headers) >= MAX_HEADER_ORIGINS:  # memory quota
            return
        self._headers[origin] = observe.HeaderSource(
            headers=headers, url=url, at=time.time(), page_origin=page_origin,
            referrer=referrer if referrer and observe.https_origin(referrer) == page_origin else None)

    def _pump(self) -> None:
        """While a capture or inventory is active and no command runs, let
        Playwright deliver the browser's events (a response the operator's
        click caused) and read the matching bodies. A client-side wait: no
        page script, no request to the page."""
        if not self._observing():
            return
        page = self.page
        if page is not None and self._usable(page):
            try:
                page.wait_for_timeout(100)
            except Exception:
                pass
        self._drain()

    def _drain(self) -> None:
        described, self._inventory_pending = self._inventory_pending, []
        for request, at in described:
            if self._inventory is None:
                break
            try:
                response = request.response()
                content_type = (response.headers or {}).get("content-type", "") if response else ""
                status = response.status if response else None
                url = request.url
                self._inventory.add(method=request.method, origin=observe.any_origin(url),
                                    path=urlparse(url).path or "/", content_type=content_type,
                                    status=status, resource_type=getattr(request, "resource_type", ""),
                                    at=at, query=urlparse(url).query)
            except Exception:
                continue
        pending, self._pending = self._pending, []
        for capture, request, at, locked in pending:
            if len(capture.entries) >= self._quotas.entries:                 # memory quota
                capture.active = False
                capture.dropped += 1
                continue
            entry = self._record(capture, request, at, locked)
            if entry is not None:
                capture.entries.append(entry)

    def _record(self, capture, request, at: float, locked: bool = False) -> Optional[dict]:
        """One finished request as a capture entry, or None when its response
        is not a kind the capture records."""
        try:
            response = request.response()
        except Exception:
            return None
        if response is None:
            return None
        content_type = (response.headers or {}).get("content-type", "")
        if not capture.wants(content_type, getattr(request, "resource_type", "")):
            return None
        url, method = request.url, request.method
        path = urlparse(url).path or "/"
        entry: dict = {"entry": len(capture.entries), "method": method, "url": url,
                       "status": response.status, "content_type": content_type[:200],
                       "at": round(at, 3)}
        entry["request_body"] = self._request_body(request, capture.origin, path, locked)
        # A range-served response (206, or any Content-Range) is one piece of
        # the file, not the original: say so rather than keep a fragment.
        if response.status == 206 or "content-range" in {k.lower() for k in (response.headers or {})}:
            return {**entry, "complete": False, "reason": "partial-content"}
        try:
            body = response.body()
        except Exception:
            return {**entry, "complete": False, "reason": "body-unavailable"}
        return {**entry, **self._keep(body, origin=capture.origin, path=path)}

    def _request_body(self, request, origin: str, path: str, locked: bool) -> Optional[dict]:
        """The body the page sent, as a lease file under the operator's rules;
        None when it sent none. Never while the lease was locked (credentials:
        secure sign-in or the operator typing a password)."""
        if locked:
            return {"complete": False, "reason": "locked"}
        try:
            body = request.post_data_buffer
        except Exception:
            return {"complete": False, "reason": "body-unavailable"}
        if not body:
            return None
        kept = self._keep(body, origin=origin, path=path)
        kept.pop("removed", None) if not kept.get("removed") else None
        return kept

    def _keep(self, body: bytes, *, origin: str, path: str) -> dict:
        """Save *body* as a lease file, or say why not: withheld by the
        operator's rule for this route, or a memory/disk quota. A remove rule
        deletes exactly its fields first and says which."""
        applied: dict = {}
        rule = observe.rule_for(self._rules.get(origin, []), path)
        if rule is not None:
            body, removed = observe.apply_rule(rule, body)
            applied = {"rule": {"path": rule["path"], "match": rule["match"], "action": rule["action"]}}
            if body is None:
                return {"complete": False, "reason": "withheld-by-rule", **applied}
            applied["removed"] = removed
        if len(body) > self._quotas.body_bytes:                             # disk quota
            return {"size": len(body), "complete": False, "reason": "too-large"}
        if self._captured_bytes + len(body) > self._quotas.total_bytes:     # disk quota
            return {"size": len(body), "complete": False, "reason": "storage-full"}
        file_id = secrets.token_hex(8)
        (self.download_dir / file_id).write_bytes(body)
        self._files[file_id] = len(body)
        self._captured_bytes += len(body)
        return {"file": file_id, "size": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                "complete": True, **applied}

    def delete_file(self, file_id: str) -> bool:
        """Delete a lease file and free its share of the disk quota."""
        path = self.download_dir / file_id
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        self._captured_bytes = max(0, self._captured_bytes - self._files.pop(file_id, 0))
        return True

    def _evaluate(self, page, args: dict, timeout: int) -> dict:
        """Run the agent's expression in the page's own context (or a named
        frame's), await it, and return its JSON value; a value larger than
        the body quota comes back as a lease file."""
        target = page
        if "frame" in args:
            by, value = args["frame"]
            target = next((f for f in page.frames if (f.url if by == "url" else f.name) == value), None)
            if target is None:
                raise CommandError(f"no frame with that {by} (see frames)")
        try:
            value = target.evaluate(_PAGE_EVALUATE, [args["expression"], max(1000, timeout - 1000)],
                                    isolated_context=False)
        except Exception as exc:
            self._check_abort()
            raise CommandError(f"evaluate failed: {_error_text(exc)[:500]}") from None
        self._check_abort()
        if isinstance(value, dict) and value.get("__timed_out__"):
            raise CommandError(f"evaluate timed out after {timeout - 1000} ms")
        text = json.dumps(value, ensure_ascii=False)
        if len(text.encode()) <= 256 << 10:
            return {"value": value}
        kept = self._keep(text.encode(), origin="", path="")
        return {"file": kept.get("file"), "size": kept.get("size"), "sha256": kept.get("sha256"),
                "complete": kept.get("complete"), **({"reason": kept["reason"]} if "reason" in kept else {})}

    def _inventory_op(self, args: dict) -> dict:
        """Start (or restart) the lease's one request inventory, list it, or
        stop it. Lists stay readable after stop until the next start."""
        self._drain()
        if args["action"] == "start":
            self._inventory = observe.Inventory(started_at=time.time())
            return {"started": True}
        if self._inventory is None:
            raise CommandError("no inventory (see inventory start)")
        if args["action"] == "stop":
            self._inventory.active = False
            return {"stopped": True, "total": len(self._inventory.entries)}
        return self._inventory.describe(args["since"])

    def _capture(self, page, args: dict) -> dict:
        self._drain()
        if args["action"] == "start":
            origin = args.get("origin") or observe.https_origin(page.url)
            if origin is None:
                raise CommandError("capture needs an origin, or the selected tab on an https page")
            self._capture_seq += 1
            capture = observe.Capture(id=f"c{self._capture_seq}", origin=origin,
                                      prefix=args["prefix"],
                                      methods=tuple(args.get("methods", observe.METHODS)),
                                      started_at=time.time(), kinds=tuple(args.get("kinds", ["json"])))
            self._captures[capture.id] = capture
            return {"capture": capture.id, "origin": origin, "prefix": capture.prefix,
                    "methods": list(capture.methods), "kinds": list(capture.kinds)}
        capture = self._captures.get(args["capture"])
        if capture is None:
            raise CommandError("no such capture (see capture start)")
        if args["action"] == "stop":
            capture.active = False
            return {"capture": capture.id, "stopped": True, "total": len(capture.entries)}
        return capture.describe(args["since"])

    def _request(self, page, args: dict, timeout: int) -> dict:
        """Send one request from inside the selected page, the way its app
        does: the page's own fetch, so the browser adds its cookies and its
        own headers. The app's headers learned for that host ride along only
        when the selected page is the one that sent them (credentials), and
        then a redirect is not followed (it could carry them to another
        host); without them, redirects are followed as the browser does."""
        self._drain()
        if "url" in args:
            url = args["url"]
        else:
            origin = args.get("origin") or observe.https_origin(page.url)
            if origin is None:
                raise CommandError("request needs an origin or url, or the selected tab on an https page")
            url = observe.build_url(origin, args["path"], args.get("query"))
        origin = observe.https_origin(url)
        method, body_text = args.get("method", "GET"), args.get("body")
        source = self._headers.get(origin) if origin else None
        app_headers = bool(source and source.page_origin
                           and observe.https_origin(page.url) == source.page_origin)
        headers = dict(source.headers) if app_headers else {}
        if body_text is not None:
            headers["content-type"] = args.get("content_type", "application/json")
        referrer = (source.referrer if app_headers else None) or page.url
        now = time.time()
        self._own_requests = {u: t for u, t in self._own_requests.items() if now - t < 120}
        self._own_requests[url] = now

        def started_from(response) -> bool:
            req = response.request
            while req is not None:
                if req.url == url and req.method == method:
                    return True
                req = req.redirected_from
            return False

        page_ms = max(1000, timeout - 1000)
        try:
            # The page's fetch carries its own deadline (AbortSignal.timeout),
            # a second short of the command's: Playwright's timeout bounds only
            # the wait for the response, not the evaluate, so a stream or a
            # long-poll would otherwise hold the command thread for good.
            with page.expect_response(
                    lambda r: started_from(r) and not (300 <= r.status < 400 and not app_headers),
                    timeout=timeout) as waited:
                outcome = page.evaluate(_PAGE_FETCH, [url, method, headers, body_text, referrer,
                                                      page_ms, "manual" if app_headers else "follow"])
                if outcome.get("timed_out"):
                    raise CommandError(f"request timed out after {page_ms} ms; the response "
                                       "did not finish (a stream or long-poll is not supported)")
            response = waited.value
            if outcome.get("redirected"):
                raise CommandError("the site answered with a redirect, which isn't followed while "
                                   "the app's headers are attached (they could go to another host)")
            body = response.body()
        except CommandError:
            raise
        except Exception as exc:
            self._check_abort()  # stopped by the operator taking control, not a failure
            raise CommandError(f"request failed: {_error_text(exc)[:200]}") from None
        self._check_abort()
        final = response.url
        final_origin = observe.https_origin(final) or observe.any_origin(final) or ""
        reply = {"url": final, "method": method, "status": response.status,
                 "content_type": (response.headers or {}).get("content-type", "")[:200],
                 "app_headers": app_headers}
        if app_headers:
            reply["headers_age_s"] = round(time.time() - source.at, 1)
        if final != url:
            reply["requested_url"] = url
        return {**reply, **self._keep(body, origin=final_origin, path=urlparse(final).path or "/")}


#: The page-side request: the page's own fetch with the app's headers (when
#: attached) and the agent's body, reading the body so the response
#: completes; Playwright reads the bytes. One deadline covers the headers and
#: the whole body: a response that never ends is cut off and reported, never
#: waited on. Runs in patchright's isolated world (no page globals touched).
_PAGE_FETCH = """async ([url, method, headers, body, referrer, ms, redirect]) => {
  const signal = AbortSignal.timeout(ms);
  try {
    const init = {method, headers, credentials: "include", referrer, redirect, signal};
    if (body !== null) init.body = body;
    const response = await fetch(url, init);
    if (response.type === "opaqueredirect") return {redirected: true};
    const buffer = await response.arrayBuffer();
    return {redirected: false, status: response.status, size: buffer.byteLength};
  } catch (error) {
    if (signal.aborted) return {timed_out: true};
    throw error;
  }
}"""


#: The page-side evaluation: the agent's expression as an async function
#: body when it holds a `return`, else as an expression, awaited, against a
#: deadline so a promise that never settles can't hold the command thread.
_PAGE_EVALUATE = """async ([source, ms]) => {
  const run = /\\breturn\\b/.test(source)
    ? new Function("return (async () => {" + source + "\\n})()")
    : new Function("return (async () => (" + source + "\\n))()");
  let timer;
  const deadline = new Promise(resolve => { timer = setTimeout(() => resolve({__timed_out__: true}), ms); });
  try {
    return await Promise.race([run(), deadline]);
  } finally {
    clearTimeout(timer);
  }
}"""


def _error_text(exc: BaseException) -> str:
    # Playwright errors carry a multi-line call log; the first line is the
    # error, the rest can quote page content.
    return (str(exc).splitlines() or [type(exc).__name__])[0][:500]


def write_expiry(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0 \
            or value != value or value == float("inf"):
        raise BadRequest("expires_at must be a positive Unix time")
    EXPIRY_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = EXPIRY_FILE.with_suffix(".tmp")
    temporary.write_text(repr(float(value)))
    temporary.replace(EXPIRY_FILE)
    return float(value)


# ── HTTP ───────────────────────────────────────────────────────────────


class LeaseHandler(BaseHTTPRequestHandler):
    agent: LeaseAgent
    secret: str
    server_version = "LeaseAgent/1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _send_file(self, path: Path) -> None:
        """A downloaded or fetched file's bytes, to the dashboard only (this
        port needs the lease secret)."""
        try:
            handle = path.open("rb")
        except OSError:
            return self._json(404, {"error": "no such file"})
        with handle:
            size = os.fstat(handle.fileno()).st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            try:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    self.wfile.write(chunk)
            except BrokenPipeError:
                pass

    def _authorized(self) -> bool:
        if secret_ok(self.headers.get("X-Lease-Secret"), self.secret):
            return True
        self._json(401, {"error": "unauthorized"})
        return False

    def _body(self) -> Any:
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= MAX_BODY_BYTES:
            raise BadRequest("request body too large")
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise BadRequest("request body is not JSON") from None

    def do_GET(self) -> None:
        if not self._authorized():
            return
        match = _FILE_PATH_RE.fullmatch(self.path)
        if match:
            return self._send_file(self.agent.download_dir / match.group(1))
        note = _NOTIFICATIONS_PATH_RE.fullmatch(self.path)
        if note:
            # The broker's read for delivery: answered here, not queued
            # behind a command, so a long command never delays delivery.
            return self._json(200, self.agent._notifications.since(int(note.group(1) or 0)))
        if self.path != "/health":
            return self._json(404, {"error": "not found"})
        report = self.agent.health()
        self._json(200 if report["healthy"] else 503, report)

    def do_DELETE(self) -> None:
        """Delete a lease file the caller has fetched, freeing its share of
        the lease's disk quota."""
        if not self._authorized():
            return
        match = _FILE_PATH_RE.fullmatch(self.path)
        if not match:
            return self._json(404, {"error": "not found"})
        if not self.agent.delete_file(match.group(1)):
            return self._json(404, {"error": "no such file"})
        return self._json(200, {"deleted": True})

    def do_POST(self) -> None:
        if not self._authorized():
            return
        try:
            body = self._body()
            if self.path == "/command":
                rules = body.pop("rules", None) if isinstance(body, dict) else None
                op, args = validate_command(body, getattr(self.agent, "_quotas", None))
                if op in ("capture", "request", "fetch") and rules is None:
                    # The operator's rules are the only protection on bodies:
                    # a dashboard that sends none is out of step with this image.
                    raise BadRequest("capture and request need the operator's rules from the "
                                     "dashboard; the dashboard and the lease image are out of step")
                if rules is not None:
                    if not isinstance(rules, dict):
                        raise BadRequest("rules must be an object of origin -> rules")
                    try:
                        args["_rules"] = {o: observe.parse_response_rules(r) for o, r in rules.items()}
                    except observe.ObserveError as exc:
                        raise BadRequest(str(exc)) from None
                try:
                    result = self.agent.submit(op, args, args["timeout_ms"] / 1000 + 30)
                except Locked:
                    return self._json(409, {"error": "locked"})
                except CommandError:
                    return self._json(409, {"error": "busy"})
                return self._json(200, result)
            if self.path in ("/login/check", "/login/submit"):
                req = parse_login_request(body)
                if self.path == "/login/check":
                    return self._json(200, self.agent.submit_internal(
                        "login_check", {"req": req}, 30)["result"])
                credentials = body.get("credentials")
                if not isinstance(credentials, dict) or "password" not in credentials \
                        or set(credentials) - set(LOGIN_SECRETS) \
                        or not all(isinstance(v, str) and v for v in credentials.values()):
                    raise BadRequest('credentials must be {"password": "...", "username"?: "..."}')
                try:
                    reply = self.agent.submit_internal(
                        "login_submit", {"req": req, "credentials": credentials}, LOGIN_SUBMIT_S)
                finally:
                    credentials.clear()
                    body.clear()
                return self._json(200, reply["result"] if reply.get("ok") else
                                  {"authenticated": False, "reason": "error"})
            if self.path in ("/passkey/enroll/start", "/passkey/enroll/finish"):
                job = "passkey_enroll_start" if self.path.endswith("start") else "passkey_enroll_finish"
                reply = self.agent.submit_internal(job, {}, 30)
                return self._json(200, reply["result"] if reply.get("ok") else {"enrolled": False, "reason": "error"})
            if self.path == "/login/passkey":
                req = parse_login_request(body)
                credential = body.get("credential")
                credentials = body.get("credentials") or {}
                if not isinstance(credential, dict) or not {"credential_id", "rp_id", "private_key"} <= set(credential) \
                        or not isinstance(credentials, dict) or set(credentials) - set(LOGIN_SECRETS):
                    raise BadRequest("passkey login needs {credential, credentials?}")
                try:
                    reply = self.agent.submit_internal(
                        "passkey_login", {"req": req, "credential": credential, "credentials": credentials},
                        LOGIN_SUBMIT_S)
                finally:
                    credential.clear(); credentials.clear(); body.clear()
                return self._json(200, reply["result"] if reply.get("ok") else
                                  {"authenticated": False, "reason": "error"})
            if self.path == "/login/cleanup":
                return self._json(200, self.agent.submit_internal("login_cleanup", {}, 60)["result"])
            if self.path == "/lock":
                if not isinstance(body, dict) or not isinstance(body.get("locked"), bool):
                    raise BadRequest('body must be {"locked": true|false}')
                return self._json(200, self.agent.set_locked(body["locked"]))
            if self.path == "/abort":
                return self._json(200, self.agent.abort())
            if self.path == "/expiry":
                if not isinstance(body, dict):
                    raise BadRequest("body must be an object")
                return self._json(200, {"expires_at": write_expiry(body.get("expires_at"))})
            self._json(404, {"error": "not found"})
        except BadRequest as exc:
            self._json(400, {"error": str(exc)})
        except queue.Empty:
            self._json(504, {"error": "command did not finish"})


def _watch_browser(agent: LeaseAgent) -> None:
    """Exit the process (and so the container) when the browser is gone."""
    failures = 0
    while True:
        time.sleep(1)
        try:
            agent.cdp.version()
            failures = 0
        except Exception:
            failures += 1
            if failures >= 2:
                print("lease agent: browser exited", file=sys.stderr)
                os._exit(0)


def main() -> int:
    secret = os.environ.pop(SECRET_ENV, "")
    if len(secret) < 32:
        print(f"lease agent: {SECRET_ENV} is missing or too short", file=sys.stderr)
        return 2
    AGENT_PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    AGENT_PID_FILE.write_text(str(os.getpid()))

    agent = LeaseAgent()
    agent.start()

    def stop(signum, frame):
        agent._shutdown.set()
        agent._abort.set()
        # A clean close flushes the profile; never let it hold the container.
        threading.Timer(6.0, lambda: os._exit(0)).start()

    signal.signal(signal.SIGTERM, stop)
    handler = type("Handler", (LeaseHandler,), {"agent": agent, "secret": secret})
    server = ThreadingHTTPServer(("0.0.0.0", PORT), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=_watch_browser, args=(agent,), daemon=True).start()
    agent.serve_commands()
    agent.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
