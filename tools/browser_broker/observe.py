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

Bodies come back byte-identical. Request headers and cookies never leave the
lease agent. Nothing is guessed: what a site's responses must not hand an
agent is stated per site, explicitly (operator ruling 2026-10-28).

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
#: What a capture records, by response content type: JSON, or the original
#: bytes of images and videos the page loads (operator ruling 2026-10-28).
CAPTURE_KINDS = ("json", "image", "video")
#: Methods `request` may send, and the largest JSON body it sends.
REQUEST_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
MAX_REQUEST_BODY = 1 << 20


def content_kind(content_type: str) -> Optional[str]:
    """``json``, ``image`` or ``video`` for a response content type, else None."""
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    if "json" in kind:
        return "json"
    if kind.startswith("image/"):
        return "image"
    if kind.startswith("video/"):
        return "video"
    return None

_CAPTURE_ID_RE = re.compile(r"^c[0-9]{1,4}$")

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
_PATH_RE = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,=:@/-]*$")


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


def under(path: str, prefix: str) -> bool:
    """Whether *path* is *prefix* or below it, on a segment boundary
    (``/api/conv`` does not cover ``/api/conversation_export``)."""
    base = prefix.rstrip("/")
    return path == base or path.startswith(base + "/")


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
        raise ObserveError(f"{what} may hold only letters, digits, / and -._~!$&'()*+,=:@ "
                           "(no ;, %-escapes, ?, #, whitespace, // or . / .. segments)")
    return value


def parse_capture_args(args: dict) -> dict:
    """``capture`` arguments: start {prefix, methods?, origin?}, list {capture,
    since?}, stop {capture}. ``origin`` is the https host whose responses to
    record (the page's own when omitted): a site's app often loads its data
    from another host."""
    action = args.get("action")
    allowed = {"start": {"action", "prefix", "methods", "origin", "kinds"},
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
        kinds = args.get("kinds", ["json"])
        if not isinstance(kinds, list) or not kinds or not all(k in CAPTURE_KINDS for k in kinds):
            raise ObserveError(f"kinds must be a non-empty list drawn from {list(CAPTURE_KINDS)}")
        out["kinds"] = sorted(set(kinds))
        if "origin" in args:
            origin = https_origin(args["origin"]) if isinstance(args["origin"], str) else None
            if origin is None or origin != args["origin"].rstrip("/"):
                raise ObserveError("origin must be an https origin such as https://api.example")
            out["origin"] = origin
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
    """``request`` arguments: {capture, path, method?, query?, body?}. Any
    method; ``body`` is JSON the agent writes (not for GET)."""
    extra = set(args) - {"capture", "path", "method", "query", "body", "timeout_ms"}
    if extra:
        raise ObserveError(f"request does not take {sorted(extra)}")
    capture = args.get("capture")
    if not isinstance(capture, str) or not _CAPTURE_ID_RE.fullmatch(capture):
        raise ObserveError("capture must be an id that capture start returned")
    path = _check_path(args.get("path"), "path")
    method = args.get("method", "GET")
    if method not in REQUEST_METHODS:
        raise ObserveError(f"method must be one of {list(REQUEST_METHODS)}")
    query = args.get("query", {})
    if not isinstance(query, dict) or len(query) > 64:
        raise ObserveError("query must be an object of at most 64 keys")
    for key, value in query.items():
        if not isinstance(key, str) or not 0 < len(key) <= 128:
            raise ObserveError("query keys must be strings of 1-128 characters")
        if (value is not None and not isinstance(value, (str, int, bool))) \
                or (isinstance(value, str) and len(value) > 2048):
            raise ObserveError("query values must be strings (at most 2048), integers, "
                               "booleans or null")
    out = {"capture": capture, "path": path, "method": method, "query": dict(query)}
    if "body" in args:
        if method == "GET":
            raise ObserveError("a GET has no body")
        text = json.dumps(args["body"], ensure_ascii=False, separators=(",", ":"))
        if len(text.encode()) > MAX_REQUEST_BODY:
            raise ObserveError("body is larger than 1 MiB")
        out["body"] = text
    return out


# ── capture state (owned by the lease agent's command thread) ──────────


@dataclass
class HeaderSource:
    headers: dict
    referrer: Optional[str]
    url: str
    at: float
    #: The https origin of the page that sent these headers (from the
    #: request's Origin or Referer). A request replays them only from a tab on
    #: this same origin: the in-page fetch runs in that page's realm, where
    #: its scripts could read them.
    page_origin: Optional[str] = None


@dataclass
class Capture:
    id: str
    origin: str
    prefix: str
    methods: tuple
    started_at: float
    kinds: tuple = ("json",)
    active: bool = True
    entries: list = field(default_factory=list)
    dropped: int = 0
    #: The newest GET the app sent under the prefix: its headers and referrer.
    source: Optional[HeaderSource] = None

    def matches(self, origin: str, path: str, method: str, url: str) -> bool:
        return (self.active and origin == self.origin and under(path, self.prefix)
                and method in self.methods)

    def describe(self, since: int = 0) -> dict:
        page = self.entries[since:since + LIST_PAGE]
        return {"capture": self.id, "origin": self.origin, "prefix": self.prefix,
                "methods": list(self.methods), "active": self.active,
                "entries": page, "next": since + len(page), "total": len(self.entries),
                "dropped": self.dropped,
                "headers_learned": self.source is not None}


# ── request inventory ────────────────────────────────────────────────────
#
# Where a page's data comes from, without any of the data: for each route
# the page called while an inventory runs, the method, origin, path (numeric,
# UUID and hex segments grouped as {id}), query parameter names and the last
# query string, response content type and a
# count. Never bodies, headers or cookies, and nothing is recorded unless an
# inventory is running. Operator rulings 2026-10-28 (auto-g42vx): find a
# site's data routes; don't redact so much the routes can't be read.

MAX_INVENTORY = 2000

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]{16,}$")
_DIGITS_RE = re.compile(r"^[0-9]+$")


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
    """The path as written, with numeric, UUID and long-hex segments grouped
    as ``{id}`` so ``/messages/123`` and ``/messages/456`` read as one route.
    Everything else is kept: the inventory is for learning a site's routes."""
    out = []
    for segment in (path or "/").split("/"):
        if segment and (_DIGITS_RE.fullmatch(segment) or _UUID_RE.fullmatch(segment)
                        or _HEX_RE.fullmatch(segment)):
            out.append("{id}")
        else:
            out.append(segment[:200])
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
            status: Optional[int], resource_type: str, at: float, query: str = "") -> None:
        kind = (content_type or "").split(";", 1)[0].strip().lower()[:100]
        key = (method, origin, general_path(path), kind)
        entry = self.entries.get(key)
        if entry is None:
            if len(self.entries) >= MAX_INVENTORY:
                self.dropped += 1
                return
            entry = {"method": method, "origin": origin, "path": key[2], "content_type": kind,
                     "resource_type": resource_type, "count": 0, "query_keys": [],
                     "first_at": round(at, 3)}
            self.entries[key] = entry
        entry["count"] += 1
        names = {k for k, _ in parse_qsl(query or "", keep_blank_values=True)}
        if names:
            entry["query_keys"] = sorted(set(entry["query_keys"]) | names)[:50]
            entry["last_query"] = query[:2000]
        entry["status"] = status
        entry["last_at"] = round(at, 3)

    def describe(self, since: int = 0) -> dict:
        rows = list(self.entries.values())
        page = rows[since:since + LIST_PAGE]
        return {"active": self.active, "entries": page, "next": since + len(page),
                "total": len(rows), "dropped": self.dropped}


# ── response rules: what a site's responses must not hand an agent ──────
#
# Stated per site by the operator, never guessed (operator ruling
# 2026-10-28). Kept in the browser's sealed sign-in store beside each site's
# login (logins.response_rules_item), so no list of sites exists in the
# clear; the dashboard hands a lease the rules with each capture or request
# command. A rule matches one route by path, exactly or by prefix (on a
# segment boundary), and either withholds the body or removes named fields
# (RFC 6901 JSON Pointers). A route no rule matches comes back as sent.

RULE_ACTIONS = ("withhold", "remove")
MAX_RULES = 100


def parse_response_rules(value: Any) -> list[dict]:
    """``[{path, match: exact|prefix, action: withhold|remove, fields?}]``,
    checked, or ObserveError."""
    if not isinstance(value, list) or len(value) > MAX_RULES:
        raise ObserveError(f"rules must be a list of at most {MAX_RULES}")
    out = []
    for rule in value:
        if not isinstance(rule, dict) or set(rule) - {"path", "match", "action", "fields"}:
            raise ObserveError("a rule is {path, match?, action, fields?}")
        path, match, action = rule.get("path"), rule.get("match", "exact"), rule.get("action")
        if not isinstance(path, str) or not path.startswith("/") or len(path) > 2048 or ";" in path:
            raise ObserveError("a rule's path starts with / and has no ;")
        if match not in ("exact", "prefix"):
            raise ObserveError('match is "exact" or "prefix"')
        if action not in RULE_ACTIONS:
            raise ObserveError('action is "withhold" or "remove"')
        fields = rule.get("fields", [])
        if action == "remove":
            if not isinstance(fields, list) or not fields or not all(
                    isinstance(f, str) and f.startswith("/") and len(f) <= 512 for f in fields):
                raise ObserveError("remove needs fields: a list of JSON Pointers such as /accessToken")
        elif "fields" in rule:
            raise ObserveError(f"{action} takes no fields")
        out.append({"path": path, "match": match, "action": action,
                    **({"fields": list(fields)} if action == "remove" else {})})
    return out


def _rule_form(path: str) -> str:
    """How a path is compared with a rule: lowercase, without a trailing
    slash. Many servers route ``/ME`` and ``/me/`` to ``/me``; a rule must
    hold for every form a server treats as the same route."""
    lowered = path.lower()
    return lowered.rstrip("/") or "/"


def rule_for(rules: list[dict], path: str) -> Optional[dict]:
    """The first rule matching *path* (case-insensitive, trailing slash
    ignored; ``;`` parameters cut off), else None."""
    path = _rule_form(path.split(";", 1)[0])
    for rule in rules or ():
        target = _rule_form(rule["path"])
        if (target == path) if rule["match"] == "exact" else under(path, target):
            return rule
    return None


def _pointer_tokens(pointer: str) -> list[str]:
    return [t.replace("~1", "/").replace("~0", "~") for t in pointer.split("/")[1:]]


def apply_rule(rule: dict, body: bytes) -> tuple[Optional[bytes], list[str]]:
    """``(None, [])`` to withhold; ``(body, removed pointers)`` after removing
    the rule's fields. A body that isn't JSON can't have fields removed, so a
    remove rule withholds it rather than guessing."""
    if rule["action"] == "withhold":
        return None, []
    try:
        document = json.loads(body)
    except ValueError:
        return None, []
    removed = []
    for pointer in rule["fields"]:
        node, tokens = document, _pointer_tokens(pointer)
        for token in tokens[:-1]:
            if isinstance(node, dict):
                node = node.get(token)
            elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
                node = node[int(token)]
            else:
                node = None
                break
        last = tokens[-1] if tokens else None
        if isinstance(node, dict) and last in node:
            del node[last]
            removed.append(pointer)
        elif isinstance(node, list) and last is not None and last.isdigit() and int(last) < len(node):
            del node[int(last)]
            removed.append(pointer)
    if not removed:
        return body, []
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode(), removed
