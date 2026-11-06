"""Where a microvm session runs: placement among the Firecracker hosts
(graph://11b8d0f1-4b0 §6.3, §7 row 1, §10.2; auto-4htph, D2 server half).

The member picks a machine type, never a host. This dashboard asks every
reachable Firecracker host live (``fleet_machines.launch_targets``, the
chooser's own read), keeps those whose status admits the type, and tries
them round-robin, one attempt each (``microvm_launch.launch_on_host``, lane
2), the next on a refusal. When none takes it, the launch is refused with
one entry per host and the check that refused it, so the selection window
refreshes its availability from them, and a session row the attempts wrote
is FAILED with the reason (P7). Whether the window names hosts is the UI's
decision; the refusals always carry them.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time

logger = logging.getLogger(__name__)

NO_HOST_HAS_ROOM = "no-host-has-room"
NO_FIRECRACKER_HOST = "no-firecracker-host"
UNKNOWN_MACHINE_TYPE = "unknown-machine-type"
#: Refusals made by launch_on_host before anything reached a host: every
#: host would give the same, so placement stops (lane 2 also marks these
#: ``at: local``).
LOCAL_REFUSALS = ("unknown-project", "org-not-serving", "launch-refused",
                  "repo-bundle-refused")

#: Round-robin position, per machine type: the next launch starts one host on.
_next: dict[tuple, int] = {}


def _type(size: dict) -> tuple:
    return int(size["vcpu"]), int(size["mem_mib"])


def _admit(target: dict, size: dict) -> dict | None:
    """*target*'s admit entry for *size*, or None when it lists none."""
    for entry in (target.get("firecracker") or {}).get("admits") or []:
        try:
            if _type(entry) == _type(size):
                return entry
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _offers(target: dict, size: dict) -> bool:
    return any(_type(t) == _type(size)
               for t in (target.get("firecracker") or {}).get("machine_types") or []
               if isinstance(t, dict) and "vcpu" in t and "mem_mib" in t)


def _session_name() -> str:
    """A new session name, as api_session_create mints one."""
    import random

    from tools.dashboard.dao import dashboard_db

    name = f"auto-{time.strftime('%m%d-%H%M%S')}"
    if dashboard_db.session_exists(name):
        name = f"{name}-{random.randint(10, 99)}"
    return name


def _refusal_entry(target: dict, data, record) -> dict:
    data = data if isinstance(data, dict) else {}
    entry = {"machine_pub": target["machine_pub"], "label": target.get("label"),
             "refusal": data.get("refusal") or record.get("refusal") or "refused",
             "check": data.get("check"),
             "detail": data.get("error") or data.get("detail") or record.get("detail")}
    measured = {k: v for k, v in data.items()
                if k not in ("refusal", "check", "error", "detail", "at")}
    if measured:
        entry["measured"] = measured
    return entry


def _local(data, record) -> bool:
    data = data if isinstance(data, dict) else {}
    return data.get("at") == "local" or (record.get("ok") and data.get("refusal") in LOCAL_REFUSALS)


def _fail(name: str, reason: str) -> None:
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

    if dashboard_db.get_session(name) is None:
        return
    STATE_AUTHORITY.transition(name, "FAILED", cause="placement", reason=reason,
                               failed_phase="requesting", retryable=True)


def _type_text(size: dict) -> str:
    return f"{int(size['vcpu'])} vCPU / {int(size['mem_mib']) // 1024} GB"


async def place(request, launch: dict, size: dict) -> tuple[int, dict]:
    """Launch *launch* (``{project, harness?, model?, account?, primer?,
    primer_text?}``) at machine type *size* on a Firecracker host:
    ``(http status, body)``."""
    from tools.dashboard import fleet_machines

    targets = [t for t in await fleet_machines.launch_targets()
               if not t.get("local") and t.get("reachable") and t.get("firecracker")]
    if not targets:
        return 409, {"error": "no Firecracker host is reachable",
                     "refusal": NO_FIRECRACKER_HOST, "size": size, "refusals": []}
    if not any(_offers(t, size) for t in targets):
        return 400, {"error": f"no Firecracker host offers {_type_text(size)}",
                     "refusal": UNKNOWN_MACHINE_TYPE, "size": size, "refusals": []}

    refusals: list[dict] = []
    admitting = []
    for t in targets:
        admit = _admit(t, size)
        if admit is not None and admit.get("ok"):
            admitting.append(t)
        else:
            # Its live status already says no: refused without an attempt.
            refusals.append({"machine_pub": t["machine_pub"], "label": t.get("label"),
                             "refusal": "host-at-capacity",
                             "check": (admit or {}).get("check"),
                             "detail": "its status does not admit this machine type"})
    start = _next.get(_type(size), 0) % len(admitting) if admitting else 0
    order = admitting[start:] + admitting[:start]
    _next[_type(size)] = start + 1

    name = launch.get("session") or await asyncio.to_thread(_session_name)
    if order:
        from tools.dashboard import microvm_launch     # lane 2, auto-is2mz
    for target in order:
        attempt = {**launch, "session": name, "operation_id": secrets.token_hex(16)}
        status, data, record = await microvm_launch.launch_on_host(
            request, attempt, target["machine_pub"], size)
        if status is not None and 200 <= status < 300:
            data = data if isinstance(data, dict) else {}
            from tools.dashboard import microvm_lifecycle
            microvm_lifecycle.remember_launch(name, launch)
            return 202, {"tmux_name": name, "label": "", "type": "container",
                         "backend": "microvm", "pending": True, "size": size,
                         "machine_pub": target["machine_pub"],
                         "operation_id": attempt["operation_id"],
                         **({"repeated": True} if data.get("repeated") else {})}
        if _local(data, record):
            # Not the host's answer: every host would get the same.
            microvm_launch.discard_launch_secrets(name)
            await asyncio.to_thread(_fail, name, (data or {}).get("error") or "launch refused")
            body = dict(data) if isinstance(data, dict) else {}
            return (status or 409), {**body, "tmux_name": name, "size": size}
        refusals.append(_refusal_entry(target, data, record))
        fleet_machines.forget(target["machine_pub"])
        logger.info("microvm placement %s: %s refused %s (%s)", name,
                    target.get("label") or target["machine_pub"][:12],
                    _type_text(size), refusals[-1]["refusal"])

    reason = f"no Firecracker host has room for {_type_text(size)}"
    if order:
        microvm_launch.discard_launch_secrets(name)
    await asyncio.to_thread(_fail, name, reason)
    return 409, {"error": reason, "refusal": NO_HOST_HAS_ROOM, "size": size,
                 "tmux_name": name if order else None, "refusals": refusals}
