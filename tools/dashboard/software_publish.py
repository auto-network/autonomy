"""Tell machines to update now, after a development build is published
(``graph software publish``, auto-fz19l; graph://2018893a-478 §3.1 step 2).

The publishing session's dashboard notifies every dashboard in the fleet
roster, this one included, through ``POST /api/software/update`` (fleet
callable, auto-0ibmn), and every host of the session's organization through
the host's ``POST /api/software/update`` (auto-6ldbb), called in that
organization's scope as the Hosts screen calls it. The notification carries
no code: each machine fetches its own branch itself (R8). ``--machine NAME``
notifies the one machine of that name. Each reply is the machine's receipt
(started, queued or refused); nobody waits for an update's phases (R14).
"""

from __future__ import annotations

import asyncio
from typing import Any

UPDATE_PATH = "/api/software/update"


class UnknownMachine(LookupError):
    """``--machine`` names no dashboard of the roster and no host of the org."""


def targets(org: str, slug: str, machine: str | None = None) -> list[dict[str, Any]]:
    """The machines to notify of a publish to *slug*: ``{machine, kind,
    target}``, *kind* ``dashboard`` or ``host``, *target* the remote-API call
    target (None for this dashboard). None unless *slug* is the repository the
    machines build from (push_signed.PUBLISH_REPO), so the fan-out never
    outruns the push. With *machine*, the one of that name, else UnknownMachine."""
    from tools.dashboard import (fleet_machines, push_signed, remote_api, session_control_client,
                                 session_presence)

    if slug != push_signed.PUBLISH_REPO:
        if machine is not None:
            raise UnknownMachine(f"nothing builds from {slug}: no machine to notify")
        return []

    roster = session_presence._active_roster() or {}
    names = session_presence._machine_names()
    local = session_presence.local_machine()
    local_pub = local.machine_pub if local is not None else None
    out = [{"machine": fleet_machines._label(local_pub, roster, names) if local_pub else "this dashboard",
            "kind": "dashboard", "target": None, "pub": local_pub}]
    out += [{"machine": fleet_machines._label(pub, roster, names), "kind": "dashboard",
             "target": (remote_api.FLEET, pub), "pub": pub}
            for pub in sorted(roster) if pub != local_pub]
    labels = fleet_machines.host_labels(org)
    out += [{"machine": labels.get(host.get("invite_id")) or host["machine_pub"][:12], "kind": "host",
             "target": (remote_api.ORG, {k: host[k] for k in ("org", "persona_pub", "machine_pub")}),
             "pub": host["machine_pub"]}
            for host in fleet_machines.org_hosts([org])]
    if machine is None:
        return out
    pub = session_control_client.resolve_machine(machine, roster=roster, names=names)
    chosen = [t for t in out
              if (pub is not None and t["kind"] == "dashboard" and t["pub"] == pub)
              or t["machine"].lower() == machine.strip().lower()]
    if len(chosen) != 1:
        raise UnknownMachine(f"{machine!r} names no single dashboard of the fleet or host of {org}")
    return chosen


async def _notify(entry: dict[str, Any]) -> dict[str, Any]:
    from tools.dashboard import remote_api, software_update

    receipt = {"machine": entry["machine"], "kind": entry["kind"]}
    if entry["target"] is None:
        try:
            result = await asyncio.to_thread(software_update.perform_update, waits=True)
        except software_update.SoftwareUpdateError as exc:
            return {**receipt, "ok": False, "detail": str(exc)}
        return {**receipt, "ok": True, "reply": result}
    status, data, record = await remote_api.call_json(entry["target"], "POST", UPDATE_PATH, body={})
    if status is None:
        return {**receipt, "ok": False, "detail": record.get("detail") or record.get("refusal")}
    if status not in (200, 202):
        detail = data.get("error") if isinstance(data, dict) else None
        return {**receipt, "ok": False, "detail": detail or f"HTTP {status}"}
    return {**receipt, "ok": True, "reply": data}


async def notify(chosen: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Notify every machine in *chosen* (from :func:`targets`) at once."""
    return list(await asyncio.gather(*(_notify(entry) for entry in chosen)))
