"""What a kind of background work was busy with: the runs behind the count on
the Tokens page.

Every start is recorded where it happened (agents/use_gate.py), with what it
was for as its ``trigger``: ``note:<id>`` or ``session:<name>``. A machine
answers for its own starts (:func:`local`); the one that was asked adds them up
and names the things (:func:`build`), because titles are the same everywhere.
Starts from before triggers were kept are counted, not guessed at. The document
reviews also keep a row for each document they read, so those can be named even
then, without how often.
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

DOCUMENT_USE = "document.review"
#: Things in one answer; the rest is a number.
MOST = 200


def local(use: str, *, since: float, until: float, machine_pub: str = "") -> dict[str, Any]:
    """This machine's starts of *use*: ``things`` [{org, kind, id, n, last}] and
    ``unsaid``, how many don't say what they were for."""
    from agents import use_gate
    things: dict[tuple[str, str], dict[str, Any]] = {}
    unsaid = 0
    for org, at, trigger in use_gate.starts_of(use, since=since, until=until):
        kind, _, ref = trigger.partition(":")
        if kind not in ("note", "session") or not ref:
            unsaid += 1
            continue
        if kind == "session" and "@" not in ref and machine_pub:
            ref = f"{ref}@{machine_pub}"
        row = things.setdefault((org, f"{kind}:{ref}"), {"org": org, "kind": kind, "id": ref, "n": 0, "last": at})
        row["n"], row["last"] = row["n"] + 1, max(row["last"], at)
    return {"things": list(things.values()), "unsaid": unsaid}


def _documents_read(orgs: list[str], *, since: float, until: float) -> dict[tuple[str, str], dict[str, Any]]:
    """The documents a review looked at in that time, by their own rows."""
    from tools.dashboard.plugins.summary import runtime
    out = {}
    for org in orgs:
        try:
            rows = runtime.document_reviews().store.rows(org)
        except Exception:  # noqa: BLE001 -- the starts still show
            logger.warning("tokens: the reviewed documents of an organization could not be read", exc_info=True)
            continue
        for note, p in rows:
            seen = [t for t in (p.get("at"), *(p.get("lists") or [])) if t and since <= t < until]
            if p.get("state") == "read":
                out[(org, note)] = {"last": max(seen) if seen else None, "found": len(p.get("findings") or [])}
    return out


def _name(org: str, kind: str, ref: str) -> str:
    try:
        if kind == "note":
            from tools.graph import ops
            source = ops.get_source(ref, org=org)
            return str((source or {}).get("title") or "")
        from tools.dashboard.dao import dashboard_db
        return str((dashboard_db.get_session(ref.partition("@")[0]) or {}).get("label") or "")
    except Exception:  # noqa: BLE001 -- it shows without its name
        logger.info("tokens: a name could not be read", exc_info=True)
        return ""


def build(use: str, answers: list[dict[str, Any]], *, orgs: list[str], since: float, until: float) -> dict[str, Any]:
    """{things: [{org, kind, id, label, n, last, found}], more, unsaid}, the
    latest first. ``n`` is None for a document known only from its own row, and
    ``found``, the sentences named in it, is None for everything else."""
    things: dict[tuple[str, str], dict[str, Any]] = {}
    for answer in answers:
        for t in answer["things"]:
            row = things.setdefault((t["org"], t["id"]), {**t, "n": 0})
            row["n"], row["last"] = row["n"] + t["n"], max(row["last"], t["last"])
    read = _documents_read(orgs, since=since, until=until) if use == DOCUMENT_USE else {}
    for (org, note), r in read.items():
        if r["last"] is not None:
            things.setdefault((org, note), {"org": org, "kind": "note", "id": note, "n": None, "last": r["last"]})
    rows = sorted(things.values(), key=lambda t: -t["last"])
    return {"things": [{**t, "label": _name(t["org"], t["kind"], t["id"]), "found": (read.get((t["org"], t["id"])) or {}).get("found")}
                       for t in rows[:MOST]],
            "more": max(0, len(rows) - MOST), "unsaid": sum(a["unsaid"] for a in answers)}
