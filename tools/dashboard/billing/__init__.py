"""Accounts that are paid in dollars, whoever the company is (auto-e9te9).

A company is one module in :data:`PROVIDERS` with two functions:

* ``describe()`` -> ``{name, icon, key}``: its name, its mark as inline SVG that
  ships with the module, and what kind of key it needs, in plain words.
* ``read(key, *, account, now)`` -> a reading. It asks its own company and nobody
  else, and raises :class:`Refused` or :class:`Failed`, never with the key.

and, where they apply, ``implied()``, the name of a key that is in use without
an account of its own, ``before()``, the figures from before its first reading,
and ``after(reading, ...)`` for what else hangs on one.

A reading has ``as_of``, the moment it is about, unless that is now, and the figures of :data:`FIGURES`, each
``{"usd", "from"}``: reported by the company, or estimated by us. What a company
doesn't tell is None, never 0. Everything that shows an account goes by these
figures and by ``describe()``; no page and no route knows a company.
"""
from __future__ import annotations

import http.client
import importlib
import json
import urllib.error
import urllib.request
from types import ModuleType
from typing import Any

PROVIDERS = {name: f"tools.dashboard.billing.{name}" for name in ("anthropic", "openrouter")}
FIGURES = ("today", "month", "limit", "left_of_limit", "balance")
REPORTED, ESTIMATED = "reported", "estimated"
TIMEOUT_S = 20


class Failed(RuntimeError):
    """The figures could not be read; the message carries no secret."""


class Refused(Failed):
    """The company doesn't accept the key."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def ask(url: str, headers: dict[str, str], *, what: str) -> Any:
    """The JSON a company answers; *headers* have its key. Follows no redirect:
    that would take the key to wherever it points. *what* names the question in
    an error, which never has the key or the address."""
    try:
        with _opener.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT_S) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise (Refused if exc.code in (401, 403) else Failed)(f"{what} answered HTTP {exc.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise Failed(f"{what}: {type(exc).__name__}") from None


def credential_name(company: str, account: str) -> str:
    """Where the key of an account lies in the vault. No account has another
    one, so no company is ever sent a key that isn't its own."""
    return f"billing.{company}.{account}"


def provider(name: str) -> ModuleType:
    return importlib.import_module(PROVIDERS[name])


def figure(value: Any, by: str = REPORTED) -> dict[str, Any] | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return {"usd": round(float(value), 6), "from": by}


def usd(reading: dict[str, Any], name: str) -> float | None:
    return (reading.get(name) or {}).get("usd")
