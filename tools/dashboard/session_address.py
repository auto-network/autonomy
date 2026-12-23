"""Where a session, a design or a deck named in a link is, across the
operator's machines. The one rule (auto-m5prt): the session pages, the bare
output link and the app's router (``GET /api/session-address/{address}``) all
ask here, so a click and a full page load open the same thing.

A name is looked for on this machine and in the synced presence rows, which
list every machine's live sessions. Only a name neither knows (it ended
elsewhere) is asked of the other machines. A live session wins over an ended
one of the same name; two that tie are both returned, and the operator picks.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from urllib.parse import quote

logger = logging.getLogger(__name__)

#: How long one other machine may take to say whether it has the name.
PEER_TIMEOUT_S = 6.0


@dataclass(frozen=True)
class Place:
    """One session that has the name."""

    name: str
    project: str
    live: bool
    machine: str = ""          # display name
    machine_pub: str = ""      # its machine; "" when this machine has no fleet identity
    here: bool = False
    label: str = ""

    @property
    def address(self) -> str:
        """The key the viewer's data is stored under: a session on this
        machine by its bare name, one elsewhere as ``name@machine_pub``."""
        return self.name if self.here else f"{self.name}@{self.machine_pub}"

    def href(self, *, pin: bool = False) -> str:
        """Its viewer page. *pin* says this machine is meant even though
        another has the same name, so opening it does not ask again."""
        url = f"/session/{quote(self.project or 'session', safe='')}/{quote(self.address, safe='@')}"
        return url + (f"?machine={self.machine_pub}" if pin and self.here and self.machine_pub else "")


@dataclass(frozen=True)
class Found:
    name: str
    places: list[Place] = field(default_factory=list)
    #: Display names of the machines that did not answer. With no places, the
    #: thing may be there: say so, never "not found".
    unanswered: list[str] = field(default_factory=list)


def peers() -> dict[str, str]:
    """machine_pub -> display name of every OTHER active roster machine."""
    from tools.dashboard import session_presence

    roster = session_presence._active_roster() or {}
    local = session_presence.local_machine()
    names = session_presence._machine_names()
    return {pub: names.get(machine_id) or pub[:12] for pub, machine_id in roster.items()
            if not local or pub != local.machine_pub}


def _here(name: str) -> Place | None:
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    row = dashboard_db.get_session(name)
    if not row:
        return None
    local = session_presence.local_machine()
    return Place(
        name=name, project=row.get("project") or "", live=dashboard_db.is_session_live(name),
        machine=(session_presence._machine_names().get(local.machine_id) or "") if local else "",
        machine_pub=local.machine_pub if local else "", here=True, label=row.get("label") or "")


def _live_elsewhere(name: str) -> list[Place]:
    from tools.dashboard import session_presence

    try:
        rows = session_presence.read_presence()
    except Exception:
        logger.debug("presence lookup for %s failed", name, exc_info=True)
        return []
    return [Place(name=name, project=r["project"], live=True, machine=r.get("machine") or "",
                  machine_pub=r["machine_pub"], label=r.get("label") or "")
            for r in rows if r.get("tmux_name") == name and not r.get("local") and r.get("project")]


async def _ask(pub: str, path: str) -> tuple[bool, dict | None]:
    """``(answered, body)`` of a GET on machine *pub*; body None on its 404."""
    from tools.dashboard import remote_api

    try:
        status, data, record = await asyncio.wait_for(
            remote_api.call_json((remote_api.FLEET, pub), "GET", path, timeout=PEER_TIMEOUT_S),
            PEER_TIMEOUT_S)
    except Exception:
        logger.debug("asking %s for %s failed", pub[:12], path, exc_info=True)
        return False, None
    if status == 200 and isinstance(data, dict):
        return True, data
    return status == 404 or record.get("refusal") == remote_api.NO_SUCH_SESSION, None


async def _ask_all(path: str, only: str | None = None) -> tuple[list[tuple[str, str, dict]], list[str]]:
    """Every other machine that has *path*, as ``(pub, display name, body)``,
    and the display names of those that did not answer."""
    others = await asyncio.to_thread(peers)
    if only is not None:
        others = {pub: name for pub, name in others.items() if pub == only}
    answers = await asyncio.gather(*(_ask(pub, path) for pub in others))
    found, silent = [], []
    for (pub, name), (answered, body) in zip(others.items(), answers):
        if body is not None:
            found.append((pub, name, body))
        elif not answered:
            silent.append(name)
    return found, sorted(silent)


async def _ended_elsewhere(name: str, only: str | None = None) -> tuple[list[Place], list[str]]:
    found, silent = await _ask_all(f"/api/session/{quote(name, safe='')}", only)
    return [Place(name=name, project=str(body.get("project") or ""), live=bool(body.get("is_live")),
                  machine=machine, machine_pub=pub)
            for pub, machine, body in found], silent


async def locate(address: str, *, machine: str = "", ask: bool = True) -> Found:
    """Every place *address* (``name`` or ``name@machine``) can mean: one when
    it is settled, several when the operator has to pick, none when no machine
    has it. *machine* names the machine separately (``?machine=``). *ask*
    False keeps to what this machine knows, for a caller who may not read the
    operator's other machines."""
    from tools.dashboard import session_control_client, session_presence

    name, _, typed = address.rpartition("@") if "@" in address else (address, "", "")
    typed = typed or machine
    if not name:
        return Found(name)
    silent: list[str] = []
    if typed:
        pub = await asyncio.to_thread(session_control_client.resolve_machine, typed)
        local = await asyncio.to_thread(session_presence.local_machine)
        if pub is not None and local is not None and pub == local.machine_pub:
            here = await asyncio.to_thread(_here, name)
            if here is not None:
                return Found(name, [here])
        elif pub is not None:
            there = [p for p in await asyncio.to_thread(_live_elsewhere, name)
                     if p.machine_pub == pub]
            if not there and ask:
                there, silent = await _ended_elsewhere(name, pub)
            # Unasked, it is not known to be gone from there: no other
            # session of the name may stand in for it.
            if there or silent or not ask:
                return Found(name, there, silent)
        # Not on the machine it names: the name alone may still find it.
    here = await asyncio.to_thread(_here, name)
    places = ([here] if here else []) + await asyncio.to_thread(_live_elsewhere, name)
    if not places and ask:
        places, silent = await _ended_elsewhere(name)
    return Found(name, [p for p in places if p.live] or places, silent)


async def locate_design(design_id: str) -> Found:
    """The other machines that hold *design_id* (a design's or a revision's
    id; a deck is a design). The caller has already looked on this one."""
    found, silent = await _ask_all(f"/api/design-studio/designs/{quote(design_id, safe='')}")
    return Found(design_id, [
        Place(name=design_id, project=str(body.get("org") or ""), live=False, machine=machine,
              machine_pub=pub, label=str(body.get("title") or ""))
        for pub, machine, body in found], silent)
