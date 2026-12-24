"""What a set-up without its password hands over to the final address.

The link there carries a key for one use. What it opens lies here, sealed: in
memory only, for ten minutes, handed out once.
The browser that makes it and the one that takes it know the key; this side
knows only the name the key gives it (static/js/ceremony/setup-hold.js).
"""
from __future__ import annotations

import re
import threading
import time

OPEN_S = 600
MAX_OPEN = 8
_NAME = re.compile(r"[0-9a-f]{64}")
_SEALED = re.compile(r"[A-Za-z0-9_-]{80,120}")

_lock = threading.Lock()
_open: dict[str, tuple[str, float]] = {}


def keep(name: object, sealed: object) -> bool:
    """False when it isn't of the form; an older one makes room."""
    if not (isinstance(name, str) and _NAME.fullmatch(name) and isinstance(sealed, str) and _SEALED.fullmatch(sealed)):
        return False
    with _lock:
        now = time.monotonic()
        for gone in [key for key, (_piece, until) in _open.items() if until <= now]:
            _open.pop(gone)
        while len(_open) >= MAX_OPEN:
            _open.pop(next(iter(_open)))
        _open[name] = (sealed, now + OPEN_S)
    return True


def take(name: object) -> str | None:
    """The sealed piece, once. The same None for used, late and never there."""
    with _lock:
        sealed, until = _open.pop(name, (None, 0.0)) if isinstance(name, str) else (None, 0.0)
    return sealed if until > time.monotonic() else None


def forget() -> None:
    with _lock:
        _open.clear()
