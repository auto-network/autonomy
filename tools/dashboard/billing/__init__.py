"""Accounts that are paid in dollars, whoever the company is (auto-e9te9).

A company is one module in :data:`PROVIDERS` with two functions:

* ``describe()`` -> ``{name, icon, key}``: its name, its mark as inline SVG that
  ships with the module, and what kind of key it needs, in plain words.
* ``read(key, *, account, now)`` -> a reading. It asks its own company and nobody
  else, and raises :class:`Refused` or :class:`Failed`, never with the key.

and, where they apply, ``implied()``, the name of a key that is in use without
an account of its own, ``before()``, the figures from before its first reading,
and ``after(reading, ...)`` for what else hangs on one.

A reading has ``as_of`` and the figures of :data:`FIGURES`, each
``{"usd", "from"}``: reported by the company, or estimated by us. What a company
doesn't tell is None, never 0. Everything that shows an account goes by these
figures and by ``describe()``; no page and no route knows a company.
"""
from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any

PROVIDERS = {"openrouter": "tools.dashboard.billing.openrouter"}
FIGURES = ("today", "month", "limit", "left_of_limit", "balance")
REPORTED, ESTIMATED = "reported", "estimated"


class Failed(RuntimeError):
    """The figures could not be read; the message carries no secret."""


class Refused(Failed):
    """The company doesn't accept the key."""


def provider(name: str) -> ModuleType:
    return importlib.import_module(PROVIDERS[name])


def figure(value: Any, by: str = REPORTED) -> dict[str, Any] | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return {"usd": round(float(value), 6), "from": by}


def usd(reading: dict[str, Any], name: str) -> float | None:
    return (reading.get(name) or {}).get("usd")
