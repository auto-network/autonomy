"""What ``graph attention`` needs from the dashboard (tools/graph/attention.py):
what the operator wrote on their front page, who they are in an organization,
and which sessions somebody else started or owns.

An organization's session gets its own organization's words and no others; the
scope comes from the request's identity. Whoever has no organization, the
operator themselves, gets all of theirs.

A person's computers each keep the transcripts of the sessions that ran there.
So each is asked, over the remote API, and one that doesn't answer is named.
The asking session's organization goes along, and the computer that is asked
limits its answer to it itself (remote_api ``acting_org``); it answers the
operator's own computers only, no other member's.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from urllib.parse import urlencode

from tools.graph import attention, ops

logger = logging.getLogger(__name__)


def _me(org: str) -> set[str]:
    """Every name under which the operator writes in *org*, or has written: all
    the personas they keep for themselves. What was filed carries the one that
    was theirs then, and not always the one of its organization."""
    from tools.dashboard import server, session_visibility
    from tools.graph import settings_ops
    from tools.graph.schemas.network_identity import NETWORK_PERSONA_SET_ID
    kept = {m.payload.get("persona_pub") for m in settings_ops.read_owned_set(NETWORK_PERSONA_SET_ID, org=None).members if isinstance(m.payload, dict)}
    personas = {*kept, server._org_operator_persona(org), *session_visibility.own_personas(org)} - {None, ""}
    return personas | {"operator"} if personas else set()


def _sessions(org: str) -> tuple[set[str], set[str]]:
    """The sessions another session started, and those of other members: whose
    one is, session_visibility says. One started under a persona of the
    operator's own is theirs."""
    from tools.dashboard import session_visibility
    from tools.dashboard.dao import dashboard_db
    rows = dashboard_db.get_conn().execute(
        "SELECT tmux_name, COALESCE(launched_by, ''), COALESCE(owner_persona, '') FROM tmux_sessions "
        "WHERE launched_by LIKE 'session:%' OR COALESCE(owner_persona, '') != ''").fetchall()
    return {r[0] for r in rows if r[1].startswith("session:")}, {
        r[0] for r in rows if session_visibility.whose(r[2], org) != session_visibility.OPERATOR}


def _machine() -> str:
    from tools.dashboard.plugins.summary import runtime
    name = runtime.machine_label()
    return "" if name == "local" else name


def known(org: str, owner: bool = False) -> attention.Known:
    def rows(set_id: str) -> list[tuple[str, dict]]:
        return [(m.key, m.payload) for m in ops.read_set(set_id, org=org, peers=[]).members if isinstance(m.payload, dict)]

    briefed, others = _sessions(org)
    return attention.Known(messages=rows(attention.MESSAGES), answers=rows(attention.ANSWERS), me=_me(org),
                           briefed=briefed, others=others, machine=_machine(), owner=owner)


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


def listing(org: str | None, *, owner: bool = False, **how) -> dict:
    """*owner*: the operator asks, not one of an organization's sessions
    (the request's ``global_authority``)."""
    found = [(slug, attention.listing(db, known(slug, owner), **how)) for slug, db in _each(org)]
    if org:
        return found[0][1]
    lines = sorted(({**line, "org": slug} for slug, got in found for line in got["lines"]),
                   key=lambda line: (attention.epoch(line["at"]), line["id"]))
    last = how.get("last") or (None if how.get("since") else attention.DEFAULT_LAST)
    cut = lines[-last:] if last else lines
    return {"lines": cut, "more": len(cut) < len(lines) or any(got["more"] for _slug, got in found),
            "until": min((got["until"] for _slug, got in found), default="")}


def show(org: str | None, ref: str, *, owner: bool = False, **how) -> list[dict]:
    return [line if org else {**line, "org": slug} for slug, db in _each(org) for line in attention.show(db, known(slug, owner), ref, **how)]


# ---- all of the operator's computers ---------------------------------------

LOCAL = "/api/graph/attention/local"
#: How long another computer has. One that sleeps must not hold up a question
#: about today; reading everything takes longer.
PEER_S, PEER_ALL_S = 6.0, 20.0


def not_ours(request) -> bool:
    """Whether another member's computer asks. The route admits calls limited
    to an organization, and the rule for those admits its members, too."""
    from tools.dashboard import remote_api
    caller = request.scope.get(remote_api.SCOPE_KEY)
    return caller is not None and caller.kind != remote_api.FLEET


def _machines() -> list[dict]:
    """The operator's other computers. LookupError when nobody can say."""
    from tools.dashboard import fleet_machines, session_presence
    machines = fleet_machines.other_machines()
    if not machines and session_presence.local_machine() is not None and session_presence._active_roster() is None:
        raise LookupError("the fleet's list of computers can't be read")
    return machines


async def _ask(machine: dict, org: str | None, query: list[tuple[str, str]], seconds: float) -> dict:
    """``{machine, data}``, or ``{machine, error}`` in plain words."""
    from tools.dashboard import remote_api
    name = machine["label"]
    try:
        status, data, record = await asyncio.wait_for(remote_api.call_json(
            (remote_api.FLEET, machine["machine_pub"]), "GET", LOCAL, query=urlencode(query), timeout=seconds, acting_org=org), seconds + 1)
    except Exception as exc:  # noqa: BLE001 - whatever it is, that computer didn't answer
        if not isinstance(exc, asyncio.TimeoutError):
            logger.warning("graph attention: %s could not be asked", name, exc_info=True)
        return {"machine": name, "error": "didn't answer"}
    if status is None:
        old = (record or {}).get("refusal") == remote_api.ROUTE_NOT_REMOTE
        return {"machine": name, "error": "runs an older version" if old else "didn't answer"}
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("lines"), list):
        return {"machine": name, "error": "runs an older version" if status == 404 else "couldn't read its words"}
    return {"machine": name, "data": data}


async def _everybody(org: str | None, query: list[tuple[str, str]], seconds: float, here) -> tuple[list[dict], list[dict]]:
    """The answers, this computer's first, and who gave none."""
    async def mine():
        return await asyncio.to_thread(here)

    async def theirs():
        try:
            machines = await asyncio.to_thread(_machines)
        except Exception:  # noqa: BLE001 - this computer's own words are given all the same
            logger.warning("graph attention: the other computers could not be looked up", exc_info=True)
            return [{"machine": "your other computers", "error": "couldn't be looked up"}]
        return await asyncio.gather(*(_ask(m, org, query, seconds) for m in machines))

    local, others = await asyncio.gather(mine(), theirs())
    return [local, *(o["data"] for o in others if "data" in o)], [o for o in others if "error" in o]


def _told(line: dict) -> tuple[bool, bool]:
    """How well a line says where it was said: a transcript that came from
    another computer doesn't name it, the one it ran on does."""
    return bool(line.get("source_id")), "@" in (line.get("session") or "")


def _once(lines: list[dict]) -> list[dict]:
    """What they wrote on the front page is known to every computer; the one
    that has the transcript says the turn."""
    best: dict[tuple, dict] = {}
    for line in lines:
        key = (line.get("org"), line["id"])
        if key not in best or _told(line) > _told(best[key]):
            best[key] = line
    return sorted(best.values(), key=lambda line: (attention.epoch(line["at"]), line["session"], line["id"]))


async def everywhere(org: str | None, query: list[tuple[str, str]], **how) -> dict:
    """:func:`listing` over all of the operator's computers, and ``missing``:
    those that gave no answer. ``until`` then stays where the question began,
    so that whoever goes on from it leaves nothing out."""
    now = datetime.now(timezone.utc)
    wide = not how.get("last") and how.get("since") and (now - attention.moment(how["since"], now)).days > 3
    seconds = PEER_ALL_S if wide or how.get("words") else PEER_S
    answers, missing = await _everybody(org, query, seconds, lambda: listing(org, **how))
    lines = _once([line for got in answers for line in got["lines"]])
    last = how.get("last") or (None if how.get("since") else attention.DEFAULT_LAST)
    cut = lines[-last:] if last else lines
    until = min(str(got.get("until") or "") for got in answers)
    if missing:
        until = attention.moment(how["since"], now).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if how.get("since") else ""
    return {"lines": cut, "more": len(cut) < len(lines) or any(got.get("more") for got in answers), "until": until, "missing": missing}


async def show_everywhere(org: str | None, query: list[tuple[str, str]], ref: str, **how) -> dict:
    """:func:`show`, from the computer that has the transcript."""
    found = await asyncio.to_thread(show, org, ref, **how)
    if found and all(line["source_id"] for line in found):
        return {"lines": found, "missing": []}
    answers, missing = await _everybody(org, query, PEER_S, lambda: {"lines": found})
    return {"lines": _once([line for got in answers for line in got["lines"]]), "missing": missing}
