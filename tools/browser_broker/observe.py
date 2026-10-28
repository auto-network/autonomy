"""Capture, request and inventory for a lease (the pure parts).

The browser is the owner's own user agent, controlled by an agent (see
SKILL.md, "Whose browser this is"). The governing contract (operator,
2026-10-28): the agent has normal browser authority. The only limits here
are the ones that keep credentials inside Chrome, and finite quotas on
memory and disk; every other restriction was removed. Each remaining limit
says which of the two it is.

- ``capture`` records the responses the page itself loads from a named
  host under a path prefix (``/`` for the whole host), of the kinds asked
  for, with each call's request body. A request body is never recorded from
  a request started while the lease was locked (secure sign-in, or the
  operator in control), since a password is typed then; responses and the
  inventory are recorded then as at any time, under the operator's rules.
- ``request`` sends any method to any URL from inside the page, with the
  headers the app last sent to that host, learned from what the page sends
  (credentials: those headers never leave the lease agent, and are used only
  from the page that sent them and only toward the host they came from).
- ``inventory`` lists the routes the page calls, without bodies or headers.

Bodies come back as the site sent them, except where the operator's
per-site response rules say otherwise. Nothing is guessed.

This module has no Playwright dependency so it is unit-tested directly; the
lease agent (lease_agent.py) wires it to the browser.
"""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

LIST_PAGE = 200
#: Finished requests waiting to be read (memory quota).
MAX_PENDING = 5000
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
#: What a capture can record, by response content type; "any" is everything.
CAPTURE_KINDS = ("json", "image", "video", "audio", "html", "text", "other", "any")


@dataclass(frozen=True)
class Quotas:
    """Memory and disk quotas for one lease (the only non-credential limits).
    The dashboard sets them from ``autonomy.browser.defaults`` at launch
    (``BROWSER_CAPTURE_*``); deleting a file frees its share."""
    body_bytes: int = 100 << 20          # one captured or requested body
    total_bytes: int = 4 << 30           # every kept file of the lease
    entries: int = 50_000                # entries one capture lists
    request_body_bytes: int = 16 << 20   # a body the agent sends

    @classmethod
    def from_env(cls, env: dict) -> "Quotas":
        def mb(name, default):
            try:
                value = int(env.get(name, ""))
                return value << 20 if value > 0 else default
            except ValueError:
                return default
        try:
            entries = max(1, int(env.get("BROWSER_CAPTURE_ENTRIES", "")))
        except ValueError:
            entries = cls.entries
        return cls(body_bytes=mb("BROWSER_CAPTURE_BODY_MB", cls.body_bytes),
                   total_bytes=mb("BROWSER_CAPTURE_TOTAL_MB", cls.total_bytes),
                   entries=entries,
                   request_body_bytes=mb("BROWSER_REQUEST_BODY_MB", cls.request_body_bytes))


def content_kind(content_type: str) -> str:
    """The capture kind of a response content type."""
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    if "json" in kind:
        return "json"
    if kind == "text/html" or kind == "application/xhtml+xml":
        return "html"
    for prefix, name in (("image/", "image"), ("video/", "video"), ("audio/", "audio"),
                         ("text/", "text")):
        if kind.startswith(prefix):
            return name
    return "other"


_CAPTURE_ID_RE = re.compile(r"^c[0-9]{1,6}$")

#: Request headers the browser sets itself (the Fetch standard's forbidden
#: names, plus sec-/proxy- prefixes and HTTP/2 pseudo-headers). A request
#: from the page cannot set them; the browser's own values are the normal
#: ones.
_BROWSER_HEADERS = frozenset({
    "accept-charset", "accept-encoding", "access-control-request-headers",
    "access-control-request-method", "connection", "content-length", "cookie", "cookie2",
    "date", "dnt", "expect", "host", "keep-alive", "origin", "referer", "te", "trailer",
    "transfer-encoding", "upgrade", "via", "user-agent", "priority",
})
#: App headers that belong to one request, not to the app's session: cache
#: validators and ranges (a replayed If-None-Match turns a read into an empty
#: 304), the content type (the agent's body sets its own) and trace ids.
_PER_REQUEST_HEADERS = frozenset({
    "if-none-match", "if-modified-since", "if-match", "if-unmodified-since", "if-range",
    "range", "content-type", "traceparent", "tracestate", "baggage", "sentry-trace",
})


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
    (``/api/conv`` does not cover ``/api/conversation_export``); ``/``
    covers everything."""
    base = prefix.rstrip("/")
    return path == base or path.startswith(base + "/")


def request_headers(headers: dict) -> dict:
    """The app's request headers a page fetch may send: everything except the
    names the browser sets itself and one-request headers. Values are kept
    exactly."""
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
    """A URL path as the agent writes it. Any characters a URL path can hold
    (the browser sends it as written); not a query (``?``) or fragment
    (``#``), which have their own places."""
    if not isinstance(value, str) or not value.startswith("/") or len(value) > 8192:
        raise ObserveError(f"{what} must be a path starting with /")
    if re.search(r"[\s?#]", value):
        raise ObserveError(f"{what} can't hold whitespace, ? or #: put the query in query")
    return value


def _check_origin(value: Any) -> str:
    origin = https_origin(value) if isinstance(value, str) else None
    if origin is None or origin != value.rstrip("/"):
        raise ObserveError("origin must be an https origin such as https://api.example")
    return origin


def parse_capture_args(args: dict) -> dict:
    """``capture`` arguments: start {prefix, origin?, methods?, kinds?}, list
    {capture, since?}, stop {capture}. ``origin`` is the https host whose
    responses to record (the selected page's own when omitted); ``prefix``
    ``/`` covers the whole host."""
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
        methods = args.get("methods", list(METHODS))
        if not isinstance(methods, list) or not methods or not all(m in METHODS for m in methods):
            raise ObserveError(f"methods must be a non-empty list drawn from {list(METHODS)}")
        out["methods"] = sorted(set(methods))
        kinds = args.get("kinds", ["json"])
        if not isinstance(kinds, list) or not kinds or not all(k in CAPTURE_KINDS for k in kinds):
            raise ObserveError(f"kinds must be a non-empty list drawn from {list(CAPTURE_KINDS)}")
        out["kinds"] = sorted(set(kinds))
        if "origin" in args:
            out["origin"] = _check_origin(args["origin"])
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


def parse_request_args(args: dict, quotas: Quotas = Quotas()) -> dict:
    """``request`` arguments: {url} or {origin?, path, query?}, with method?,
    and a body as JSON (``body``) or as text with its type (``body_text``,
    ``content_type``). ``url`` is an absolute http(s) URL, query included."""
    extra = set(args) - {"url", "origin", "path", "method", "query", "body", "body_text",
                         "content_type", "timeout_ms"}
    if extra:
        raise ObserveError(f"request does not take {sorted(extra)}")
    method = args.get("method", "GET")
    if method not in METHODS:
        raise ObserveError(f"method must be one of {list(METHODS)}")
    out: dict = {"method": method}
    if "url" in args:
        if {"origin", "path", "query"} & set(args):
            raise ObserveError("give url, or origin/path/query, not both")
        url = args["url"]
        try:
            parts = urlsplit(url) if isinstance(url, str) else None
        except ValueError:
            parts = None
        if parts is None or parts.scheme not in ("http", "https") or not parts.hostname \
                or len(url) > 16384:
            raise ObserveError("url must be an absolute http or https URL")
        out["url"] = url
    else:
        out["path"] = _check_path(args.get("path"), "path")
        if "origin" in args:
            out["origin"] = _check_origin(args["origin"])
        query = args.get("query", {})
        if not isinstance(query, dict):
            raise ObserveError("query must be an object")
        for key, value in query.items():
            if not isinstance(key, str) or not key:
                raise ObserveError("query keys must be non-empty strings")
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise ObserveError("query values must be strings, numbers, booleans or null")
        out["query"] = dict(query)
    if "body" in args and "body_text" in args:
        raise ObserveError("give body (JSON) or body_text, not both")
    if "body" in args:
        out["body"] = json.dumps(args["body"], ensure_ascii=False, separators=(",", ":"))
        out["content_type"] = "application/json"
    elif "body_text" in args:
        if not isinstance(args["body_text"], str):
            raise ObserveError("body_text must be a string")
        out["body"] = args["body_text"]
        content_type = args.get("content_type", "text/plain;charset=UTF-8")
        if not isinstance(content_type, str) or not content_type or "\n" in content_type:
            raise ObserveError("content_type must be a media type")
        out["content_type"] = content_type
    elif "content_type" in args:
        raise ObserveError("content_type goes with body_text")
    if "body" in out:
        if method in ("GET", "HEAD"):
            raise ObserveError(f"a {method} has no body")
        if len(out["body"].encode()) > quotas.request_body_bytes:       # memory quota
            raise ObserveError(f"body is larger than {quotas.request_body_bytes >> 20} MiB")
    return out


# ── capture state (owned by the lease agent's command thread) ──────────


@dataclass
class HeaderSource:
    """The newest app headers sent to one host, kept in the lease agent only."""
    headers: dict
    referrer: Optional[str]
    url: str
    at: float
    #: The https origin of the page that sent these headers (from the
    #: request's Origin or Referer). A request uses them only from a tab on
    #: this same origin (credentials: the in-page fetch runs in that page's
    #: realm, where another site's scripts could read them).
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

    def matches(self, origin: str, path: str, method: str, url: str) -> bool:
        return (self.active and origin == self.origin and under(path, self.prefix)
                and method in self.methods)

    def wants(self, content_type: str, resource_type: str = "") -> bool:
        """Whether this capture records a response: by the browser's own
        resource type (what the page loaded it as) first, since some servers
        send a non-standard content type (a bare ".jpg"), then by content
        type."""
        if "any" in self.kinds:
            return True
        by_resource = {"image": "image", "media": "video"}.get(resource_type or "")
        if by_resource == "video" and content_kind(content_type) == "audio":
            by_resource = "audio"
        return (by_resource in self.kinds) or content_kind(content_type) in self.kinds

    def describe(self, since: int = 0) -> dict:
        page = self.entries[since:since + LIST_PAGE]
        return {"capture": self.id, "origin": self.origin, "prefix": self.prefix,
                "methods": list(self.methods), "kinds": list(self.kinds), "active": self.active,
                "entries": page, "next": since + len(page), "total": len(self.entries),
                "dropped": self.dropped}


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
        if not isinstance(path, str) or not path.startswith("/") or len(path) > 2048:
            raise ObserveError("a rule's path starts with /")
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


def rule_form(path: str) -> str:
    """How a path is compared with a rule: the route a server would see.
    Percent-escapes decoded, ``;`` parameters cut from each segment, empty and
    ``.`` segments dropped, ``..`` resolved, lowercase, no trailing slash.
    Many servers route ``/ME``, ``/me/``, ``/me;x`` and ``/m%65`` to ``/me``;
    a rule must hold for every one of them."""
    for _ in range(3):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    segments = [segment.split(";", 1)[0] for segment in path.split("/")]
    normal = posixpath.normpath("/" + "/".join(s for s in segments if s))
    return normal.lower().rstrip("/") or "/"


def rule_for(rules: list[dict], path: str) -> Optional[dict]:
    """The first rule matching *path*, both compared in rule_form, else None."""
    path = rule_form(path)
    for rule in rules or ():
        target = rule_form(rule["path"])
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
