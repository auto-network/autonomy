"""Passive response capture and same-origin GET requests for a lease (pure parts).

The browser is the owner's own user agent, operated with an accessibility
agent (see SKILL.md, "Whose browser this is"). These operations therefore
watch what the site's own app already loads, and issue reads the way the app
does, without changing the page: no request interception, no response
mocking, no script installed in the page, no header the app did not send.

- ``capture`` records the JSON responses the page itself loads under one path
  prefix of the page's origin (including loads the operator causes), and
  learns the request headers the app sends there (an ``Authorization`` it
  adds, its own ``x-``/vendor headers). Headers never leave the lease agent.
- ``request`` GETs any path under a capture's prefix from inside the page,
  with the headers the app most recently sent under that prefix. GET only.

Bodies come back byte-identical or not at all: a body that looks like it
carries a credential is withheld whole, with the JSON paths and the reason,
never edited (an edit could corrupt an id or a cursor). The checks here are
heuristics; they lower the chance a page-readable secret reaches the agent and
do not guarantee it.

This module has no Playwright dependency so it is unit-tested directly; the
lease agent (lease_agent.py) wires it to the browser.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

#: Captures one lease may hold, entries one capture keeps, entries per list.
MAX_CAPTURES = 4
MAX_ENTRIES = 500
LIST_PAGE = 200
#: Largest response body a capture keeps, and all captured bodies together.
MAX_BODY_BYTES = 10 << 20
MAX_TOTAL_BYTES = 256 << 20
#: Responses waiting to be read before the oldest are dropped.
MAX_PENDING = 1000
CAPTURE_METHODS = ("GET", "POST")

_CAPTURE_ID_RE = re.compile(r"^c[0-9]{1,4}$")

#: Path segments (split on - _ .) that mark sign-in, session and credential
#: endpoints. Neither captured nor requested: their responses are where a
#: site hands its page an access token.
EXCLUDED_SEGMENTS = frozenset({
    "auth", "oauth", "oauth2", "authorize", "login", "logout", "signin", "signout",
    "signup", "token", "tokens", "session", "sessions", "password", "passwords",
    "credential", "credentials", "sso", "saml", "webauthn", "passkey", "passkeys",
    "mfa", "otp", "2fa", "csrf", "callback",
})

#: Normalized (lowercase, no - _ .) JSON keys or query keys whose string value
#: is treated as a credential.
_SECRET_KEYS = frozenset({"token", "jwt", "bearer", "authorization", "cookie", "cookies",
                          "setcookie", "password", "passwd", "secret", "sig", "signature",
                          "code", "xamzsignature", "xamzcredential", "xamzsecuritytoken",
                          "xgoogsignature", "xgoogcredential"})
_SECRET_SUFFIXES = ("accesstoken", "refreshtoken", "idtoken", "sessiontoken", "authtoken",
                    "bearertoken", "csrftoken", "xsrftoken", "apikey", "apisecret",
                    "clientsecret", "privatekey", "sessionkey", "password", "secret")
#: A JSON Web Token anywhere in a string (header and payload both JSON objects).
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
MAX_REPORTED_PATHS = 20

#: Request headers the browser sets itself (the Fetch standard's forbidden
#: names, plus sec-/proxy- prefixes and HTTP/2 pseudo-headers). A request
#: from the page cannot set them, and must not try: the browser's own values
#: are the normal ones.
_BROWSER_HEADERS = frozenset({
    "accept-charset", "accept-encoding", "access-control-request-headers",
    "access-control-request-method", "connection", "content-length", "cookie", "cookie2",
    "date", "dnt", "expect", "host", "keep-alive", "origin", "referer", "te", "trailer",
    "transfer-encoding", "upgrade", "via", "user-agent", "priority",
})
#: App headers that belong to one request, not to the app's session: cache
#: validators and ranges (a replayed If-None-Match turns a read into an empty
#: 304), a GET's content type, and per-request trace ids.
_PER_REQUEST_HEADERS = frozenset({
    "if-none-match", "if-modified-since", "if-match", "if-unmodified-since", "if-range",
    "range", "content-type", "traceparent", "tracestate", "baggage", "sentry-trace",
})
#: Characters a path may hold: RFC 3986 unreserved and sub-delims, ':', '@'
#: and '/'. No '%': the server would decode an escape the checks here did not
#: see (``%2e%2e``, ``to%6Ben``). Chrome sends such a path unchanged.
_PATH_RE = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@/-]*$")


class ObserveError(ValueError):
    """A capture or request argument the agent must change."""


def https_origin(url: str) -> Optional[str]:
    """``https://host[:port]`` as the browser writes it (no default port), or
    None for anything but a plain https URL."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or "@" in parts.netloc or "\\" in url:
        return None
    return f"https://{parts.hostname}" + ("" if port in (None, 443) else f":{port}")


def _segments(path: str) -> list[str]:
    out = []
    for segment in path.lower().split("/"):
        out.extend(p for p in re.split(r"[-_.]", segment) if p)
    return out


def excluded_path(path: str) -> bool:
    """Whether *path* is a sign-in, session or credential endpoint, judged on
    the path as written and as a server would decode it."""
    from urllib.parse import unquote

    return any(s in EXCLUDED_SEGMENTS for form in {path, unquote(path), unquote(unquote(path))}
               for s in _segments(form))


def under(path: str, prefix: str) -> bool:
    """Whether *path* is *prefix* or below it, on a segment boundary
    (``/api/conv`` does not cover ``/api/conversation_export``)."""
    base = prefix.rstrip("/")
    return path == base or path.startswith(base + "/")


def _normal_key(key: str) -> str:
    return re.sub(r"[-_.\s]", "", key.lower())


def secret_key(key: str) -> bool:
    normal = _normal_key(key)
    return normal in _SECRET_KEYS or normal.endswith(_SECRET_SUFFIXES) \
        or "authorization" in normal or "cookie" in normal


def secret_query(url: str) -> bool:
    """Whether a URL's query names a credential (``?access_token=...``)."""
    return any(secret_key(k) for k, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True))


def _credential_string(key: Optional[str], value: str) -> bool:
    if _JWT_RE.search(value):
        return True
    return key is not None and secret_key(key) and len(value) >= 16 and not re.search(r"\s", value)


def withheld_paths(body: bytes, content_type: str = "") -> list[str]:
    """JSON paths (``$.a.b[3]``) of values that look like credentials; ``["$"]``
    for a non-JSON body that contains a JSON Web Token. Empty: nothing found."""
    text = body.decode("utf-8", errors="replace")
    try:
        document = json.loads(text)
    except ValueError:
        return ["$"] if _JWT_RE.search(text) else []
    found: list[str] = []

    def walk(node: Any, path: str, key: Optional[str]) -> None:
        if len(found) >= MAX_REPORTED_PATHS:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(k))
                     else f"{path}[{json.dumps(str(k))}]", str(k))
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]", key)
        elif isinstance(node, str) and _credential_string(key, node):
            found.append(path)

    walk(document, "$", None)
    return found


def request_headers(headers: dict) -> dict:
    """The app's request headers a page fetch may send: everything except the
    names the browser sets itself. Values are kept exactly."""
    out = {}
    for name, value in (headers or {}).items():
        lower = str(name).lower()
        if lower.startswith((":", "sec-", "proxy-")) or lower in _BROWSER_HEADERS \
                or lower in _PER_REQUEST_HEADERS:
            continue
        if isinstance(value, str):
            out[lower] = value
    return out


def build_url(origin: str, path: str, query: Optional[dict]) -> str:
    """``origin`` + ``path`` + the query, in the caller's key order; ``None``
    values are left out and booleans are ``true``/``false``."""
    pairs = []
    for key, value in (query or {}).items():
        if value is None:
            continue
        pairs.append((key, "true" if value is True else "false" if value is False else str(value)))
    return origin + path + ("?" + urlencode(pairs, quote_via=quote) if pairs else "")


def _check_path(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.startswith("/") or len(value) > 2048:
        raise ObserveError(f"{what} must be a path starting with / (at most 2048 characters)")
    if not _PATH_RE.fullmatch(value) or re.search(r"(^|/)\.{1,2}(/|$)", value) or "//" in value:
        raise ObserveError(f"{what} may hold only letters, digits, / and -._~!$&'()*+,;=:@ "
                           "(no %-escapes, ?, #, whitespace, // or . / .. segments)")
    if excluded_path(value):
        raise ObserveError(f"{what} is a sign-in, session or credential endpoint; "
                           "those are never captured or requested")
    return value


def parse_capture_args(args: dict) -> dict:
    """``capture`` arguments: start {prefix, methods?}, list {capture, since?},
    stop {capture}."""
    action = args.get("action")
    allowed = {"start": {"action", "prefix", "methods"},
               "list": {"action", "capture", "since"},
               "stop": {"action", "capture"}}.get(action)
    if allowed is None:
        raise ObserveError('capture action must be "start", "list" or "stop"')
    extra = set(args) - allowed - {"timeout_ms"}
    if extra:
        raise ObserveError(f"capture {action} does not take {sorted(extra)}")
    out: dict = {"action": action}
    if action == "start":
        out["prefix"] = _check_path(args.get("prefix"), "prefix")
        if out["prefix"].rstrip("/") == "":
            raise ObserveError("prefix must name a path below the origin, not /")
        methods = args.get("methods", ["GET"])
        if not isinstance(methods, list) or not methods or \
                not all(m in CAPTURE_METHODS for m in methods):
            raise ObserveError(f"methods must be a non-empty list drawn from {list(CAPTURE_METHODS)}")
        out["methods"] = sorted(set(methods))
        return out
    capture = args.get("capture")
    if not isinstance(capture, str) or not _CAPTURE_ID_RE.fullmatch(capture):
        raise ObserveError("capture must be an id that capture start returned")
    out["capture"] = capture
    if action == "list":
        since = args.get("since", 0)
        if isinstance(since, bool) or not isinstance(since, int) or since < 0:
            raise ObserveError("since must be a non-negative integer")
        out["since"] = since
    return out


def parse_request_args(args: dict) -> dict:
    """``request`` arguments: {capture, path, query?}. GET only."""
    extra = set(args) - {"capture", "path", "query", "timeout_ms"}
    if extra:
        raise ObserveError(f"request does not take {sorted(extra)}")
    capture = args.get("capture")
    if not isinstance(capture, str) or not _CAPTURE_ID_RE.fullmatch(capture):
        raise ObserveError("capture must be an id that capture start returned")
    path = _check_path(args.get("path"), "path")
    query = args.get("query", {})
    if not isinstance(query, dict) or len(query) > 64:
        raise ObserveError("query must be an object of at most 64 keys")
    for key, value in query.items():
        if not isinstance(key, str) or not 0 < len(key) <= 128:
            raise ObserveError("query keys must be strings of 1-128 characters")
        if secret_key(key):
            raise ObserveError(f"query key {key!r} names a credential; it is never sent")
        if (value is not None and not isinstance(value, (str, int, bool))) \
                or (isinstance(value, str) and len(value) > 2048):
            raise ObserveError("query values must be strings (at most 2048), integers, "
                               "booleans or null")
    return {"capture": capture, "path": path, "query": dict(query)}


# ── capture state (owned by the lease agent's command thread) ──────────


@dataclass
class HeaderSource:
    headers: dict
    referrer: Optional[str]
    url: str
    at: float


@dataclass
class Capture:
    id: str
    origin: str
    prefix: str
    methods: tuple
    started_at: float
    active: bool = True
    entries: list = field(default_factory=list)
    dropped: int = 0
    #: The newest GET the app sent under the prefix: its headers and referrer.
    source: Optional[HeaderSource] = None

    def matches(self, origin: str, path: str, method: str, url: str) -> bool:
        return (self.active and origin == self.origin and under(path, self.prefix)
                and method in self.methods and not excluded_path(path) and not secret_query(url))

    def describe(self, since: int = 0) -> dict:
        page = self.entries[since:since + LIST_PAGE]
        return {"capture": self.id, "origin": self.origin, "prefix": self.prefix,
                "methods": list(self.methods), "active": self.active,
                "entries": page, "next": since + len(page), "total": len(self.entries),
                "dropped": self.dropped,
                "headers_learned": self.source is not None}


# ── request inventory ────────────────────────────────────────────────────
#
# Where a page's data comes from, without any of the data: for each request
# the page made while an inventory runs, the method, origin, path (with
# identifier-like segments generalized) and response content type, with a
# count. No bodies, headers, cookies or query strings, and nothing is
# recorded unless an inventory is running. Operator ruling 2026-10-28
# (auto-g42vx): metadata only, to find a site's data endpoints before
# choosing capture prefixes.

MAX_INVENTORY = 2000

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]{16,}$")
_DIGITS_RE = re.compile(r"^[0-9]+$")
_TOKENISH_RE = re.compile(r"^[A-Za-z0-9_\-.~=+]{16,}$")
#: Short opaque ids: at least 8 characters mixing letters and digits.
_MIXED_RE = re.compile(r"^(?=.*[0-9])(?=.*[A-Za-z])[A-Za-z0-9_\-]{8,}$")


def any_origin(url: str) -> Optional[str]:
    """``scheme://host[:port]`` for an http(s) URL, else None."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return None
    default = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{parts.hostname}" + ("" if port in (None, default) else f":{port}")


def general_path(path: str) -> str:
    """The path with identifier-like segments replaced by ``{id}``: numbers,
    UUIDs, long hex, token-like strings of 16+ characters, opaque ids of 8+
    characters mixing letters and digits, and any segment holding ``@`` (an
    email or handle) or ``%`` (an encoded value). An id or a token in a path
    is a value, and values stay out of the inventory; it also groups
    ``/messages/123`` and ``/messages/456`` as one endpoint. Short ids and
    plain words (a username, a slug) are kept as written."""
    out = []
    for segment in (path or "/").split("/"):
        if segment and ("@" in segment or "%" in segment
                        or _DIGITS_RE.fullmatch(segment) or _UUID_RE.fullmatch(segment)
                        or _HEX_RE.fullmatch(segment) or _TOKENISH_RE.fullmatch(segment)
                        or _MIXED_RE.fullmatch(segment)):
            out.append("{id}")
        else:
            out.append(segment[:80])
    return "/".join(out) or "/"


def parse_inventory_args(args: dict) -> dict:
    """``inventory`` arguments: start {}, list {since?}, stop {}."""
    action = args.get("action")
    allowed = {"start": {"action"}, "list": {"action", "since"}, "stop": {"action"}}.get(action)
    if allowed is None:
        raise ObserveError('inventory action must be "start", "list" or "stop"')
    extra = set(args) - allowed - {"timeout_ms"}
    if extra:
        raise ObserveError(f"inventory {action} does not take {sorted(extra)}")
    out: dict = {"action": action}
    if action == "list":
        since = args.get("since", 0)
        if isinstance(since, bool) or not isinstance(since, int) or since < 0:
            raise ObserveError("since must be a non-negative integer")
        out["since"] = since
    return out


@dataclass
class Inventory:
    started_at: float
    active: bool = True
    entries: dict = field(default_factory=dict)   # key -> entry, insertion-ordered
    dropped: int = 0

    def add(self, *, method: str, origin: str, path: str, content_type: str,
            status: Optional[int], resource_type: str, at: float) -> None:
        kind = (content_type or "").split(";", 1)[0].strip().lower()[:100]
        key = (method, origin, general_path(path), kind)
        entry = self.entries.get(key)
        if entry is None:
            if len(self.entries) >= MAX_INVENTORY:
                self.dropped += 1
                return
            entry = {"method": method, "origin": origin, "path": key[2], "content_type": kind,
                     "resource_type": resource_type, "count": 0, "first_at": round(at, 3)}
            self.entries[key] = entry
        entry["count"] += 1
        entry["status"] = status
        entry["last_at"] = round(at, 3)

    def describe(self, since: int = 0) -> dict:
        rows = list(self.entries.values())
        page = rows[since:since + LIST_PAGE]
        return {"active": self.active, "entries": page, "next": since + len(page),
                "total": len(rows), "dropped": self.dropped}
