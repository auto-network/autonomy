"""Website notifications the lease's Chrome shows, kept for the agent to read.

Chrome on Linux hands every notification to the desktop's notification
service, ``org.freedesktop.Notifications`` on the session D-Bus: a page's
``new Notification``, a service worker's ``showNotification``, and one shown
by a service worker a Web Push woke with no tab open. The lease container has
no desktop, so this module is that service. Nothing is injected into a page
or a service worker and nothing is written to the profile; Chrome is talking
to the desktop it believes it has. Measured in a lease (Chrome 156): all three
kinds arrive with the site's origin, title and body, and a real push through
FCM reached the service worker with no tab open.

What Chrome sends: the title as ``summary``, and a body that starts with a
link to the origin when the server offers ``body-hyperlinks``
(``<a href="https://site.example/">site.example</a>\\n\\n<text>``), with the
text escaped because the server offers ``body-markup``.

Kept per notification: origin, title, body (each bounded), and when. The
icon, actions and hints Chrome also sends are not kept. The ring holds the
newest ``MAX_KEPT``; a reader that falls behind is told how many it missed.
"""

from __future__ import annotations

import html
import re
import threading
import time
from collections import deque
from typing import Optional

NAME = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
#: What this server tells Chrome it supports. body-hyperlinks makes Chrome
#: put the origin first in the body as a link; body-markup makes it escape the
#: text. Measured with exactly these.
CAPABILITIES = ["body", "body-hyperlinks", "body-markup", "actions", "persistence"]
SERVER_INFO = ("autonomy-lease", "autonomy", "1", "1.2")

#: Memory quota: notifications kept, and characters kept per field.
MAX_KEPT = 1000
TITLE_CHARS = 256
BODY_CHARS = 1024

_ORIGIN_LINK = re.compile(r'^<a href="([^"]*)">[^<]*</a>(?:\n\n|$)', re.S)
_TAG = re.compile(r"<[^>]*>")


def _bounded(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _origin(href: str) -> Optional[str]:
    match = re.match(r"^(https?://[^/?#]+)/?$", html.unescape(href))
    return match.group(1) if match else None


def parse(summary: str, body: str) -> dict:
    """``{origin, title, body}`` from one Notify call. ``origin`` is None when
    the body does not start with Chrome's origin link (a notification Chrome
    itself shows, for example)."""
    origin = None
    match = _ORIGIN_LINK.match(body)
    if match:
        origin = _origin(match.group(1))
        body = body[match.end():]
    text = html.unescape(_TAG.sub("", body))
    return {"origin": origin, "title": _bounded(html.unescape(summary), TITLE_CHARS),
            "body": _bounded(text, BODY_CHARS)}


class Ring:
    """The newest notifications, numbered from 1. Thread-safe: the D-Bus
    thread adds, the command thread reads."""

    def __init__(self, size: int = MAX_KEPT):
        self._entries: deque = deque(maxlen=size)
        self._seq = 0
        self._lock = threading.Lock()

    def add(self, summary: str, body: str, now: Optional[float] = None) -> dict:
        with self._lock:
            self._seq += 1
            entry = {"id": self._seq, **parse(summary, body),
                     "at": round(time.time() if now is None else now, 3)}
            self._entries.append(entry)
            return entry

    def latest(self) -> int:
        """The number of the newest notification, 0 before the first."""
        with self._lock:
            return self._seq

    def since(self, after: int = 0) -> dict:
        """Notifications numbered above *after*, oldest first; ``next`` is the
        value to pass next time and ``missed`` counts ones that were dropped
        from the ring before this read."""
        with self._lock:
            entries = [dict(e) for e in self._entries if e["id"] > after]
            first = self._entries[0]["id"] if self._entries else self._seq + 1
            missed = max(0, first - after - 1) if after < self._seq else 0
            return {"notifications": entries, "next": self._seq, "missed": missed}


def reply_for(member: str, interface: Optional[str], args: tuple, ring: Ring,
              ids: list) -> tuple:
    """The reply to one method call, as ``("return", signature, body)`` or
    ``("error", name, message)``. Separate from the bus so it is testable."""
    if interface not in (None, NAME):
        return ("error", "org.freedesktop.DBus.Error.UnknownInterface", f"no interface {interface}")
    if member == "GetCapabilities":
        return ("return", "as", (CAPABILITIES,))
    if member == "GetServerInformation":
        return ("return", "ssss", SERVER_INFO)
    if member == "Notify":
        if len(args) < 5 or not isinstance(args[1], int) \
                or not isinstance(args[3], str) or not isinstance(args[4], str):
            return ("error", "org.freedesktop.DBus.Error.InvalidArgs", "Notify takes (susssasa{sv}i)")
        _app, replaces_id, _icon, summary, body = args[:5]
        ring.add(summary, body)
        if replaces_id:
            return ("return", "u", (replaces_id,))
        ids[0] += 1
        return ("return", "u", (ids[0],))
    if member == "CloseNotification":
        return ("return", None, ())
    return ("error", "org.freedesktop.DBus.Error.UnknownMethod", f"no method {member}")


def serve(ring: Ring, ready: threading.Event, stop: threading.Event) -> None:
    """Own the notification service on the session bus until *stop*. Sets
    *ready* once the name is held, so Chrome is launched after it."""
    from jeepney import HeaderFields, MessageType, new_error, new_method_return
    from jeepney.bus_messages import message_bus
    from jeepney.io.blocking import open_dbus_connection

    with open_dbus_connection(bus="SESSION") as conn:
        # DO_NOT_QUEUE (4): fail rather than wait behind another owner.
        reply = conn.send_and_get_reply(message_bus.RequestName(NAME, 4), timeout=5)
        if reply.body[0] != 1:                       # 1: primary owner
            raise RuntimeError(f"{NAME} is owned by another process")
        ready.set()
        ids = [0]
        while not stop.is_set():
            try:
                msg = conn.receive(timeout=1.0)
            except TimeoutError:
                continue
            if msg.header.message_type is not MessageType.method_call:
                continue
            fields = msg.header.fields
            if fields.get(HeaderFields.path) != PATH:
                conn.send(new_error(msg, "org.freedesktop.DBus.Error.UnknownObject"))
                continue
            # One bad message is answered with an error; the service, and
            # the name Chrome found at startup, stay for the rest of the lease.
            try:
                kind, a, b = reply_for(fields.get(HeaderFields.member),
                                       fields.get(HeaderFields.interface), msg.body, ring, ids)
            except Exception as exc:                 # noqa: BLE001
                kind, a, b = "error", "org.freedesktop.DBus.Error.Failed", str(exc)[:200]
            try:
                conn.send(new_method_return(msg, a, b) if kind == "return"
                          else new_error(msg, a, "s", (b,)))
            except Exception:                        # noqa: BLE001
                pass
