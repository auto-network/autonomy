"""What ``graph attention`` needs from the dashboard (tools/graph/attention.py):
what the operator wrote on their front page, who they are in an organization,
and which sessions somebody else started or owns.

An organization's session gets its own organization's words and no others; the
scope comes from the request's identity. Whoever has no organization, the
operator themselves, gets all of theirs.
"""
from __future__ import annotations

import logging

from tools.graph import attention, ops, org_ops

logger = logging.getLogger(__name__)


def _me(org: str) -> set[str]:
    """Every name under which this computer's operator writes in *org*."""
    from tools.dashboard import server
    personas = {server._org_operator_persona(org), org_ops.local_persona_pub()} - {None, ""}
    return personas | {"operator"} if personas else set()


def _sessions() -> tuple[set[str], set[str]]:
    """The sessions another session started, and those of other members."""
    from tools.dashboard.dao import dashboard_db
    rows = dashboard_db.get_conn().execute(
        "SELECT tmux_name, COALESCE(launched_by, ''), COALESCE(owner_persona, '') FROM tmux_sessions "
        "WHERE launched_by LIKE 'session:%' OR COALESCE(owner_persona, '') != ''").fetchall()
    return {r[0] for r in rows if r[1].startswith("session:")}, {r[0] for r in rows if r[2]}


def _machine() -> str:
    from tools.dashboard.plugins.summary import runtime
    name = runtime.machine_label()
    return "" if name == "local" else name


def known(org: str) -> attention.Known:
    def rows(set_id: str) -> list[tuple[str, dict]]:
        return [(m.key, m.payload) for m in ops.read_set(set_id, org=org, peers=[]).members if isinstance(m.payload, dict)]

    briefed, others = _sessions()
    return attention.Known(messages=rows(attention.MESSAGES), answers=rows(attention.ANSWERS), me=_me(org),
                           briefed=briefed, others=others, machine=_machine())


def _each(org: str | None):
    """Each organization's name and open store, closed when it is done with."""
    if org:
        db = ops._open(org)
        try:
            yield org, db
        finally:
            db.close()
    else:
        yield from ops._iter_org_dbs()


def listing(org: str | None, **how) -> dict:
    found = [(slug, attention.listing(db, known(slug), **how)) for slug, db in _each(org)]
    if org:
        return found[0][1]
    lines = sorted(({**line, "org": slug} for slug, got in found for line in got["lines"]),
                   key=lambda line: (attention.epoch(line["at"]), line["id"]))
    last = how.get("last") or (None if how.get("since") else attention.DEFAULT_LAST)
    cut = lines[-last:] if last else lines
    return {"lines": cut, "more": len(cut) < len(lines) or any(got["more"] for _slug, got in found),
            "until": min((got["until"] for _slug, got in found), default="")}


def show(org: str | None, ref: str, **how) -> list[dict]:
    return [line if org else {**line, "org": slug} for slug, db in _each(org) for line in attention.show(db, known(slug), ref, **how)]
