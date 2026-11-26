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
#: The operator chose a host (the launch picker's host row, auto-1sbir) and
#: it cannot take this launch. No other host is tried: the choice was theirs.
HOST_NOT_SERVING = "host-not-serving"
HOST_AT_CAPACITY = "host-at-capacity"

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
    # Contract H: the host's capacity refusal carries ``measured`` itself.
    if isinstance(data.get("measured"), dict):
        entry["measured"] = data["measured"]
    return entry


def _lost(status, record) -> bool:
    """The create's reply was lost twice (launch_on_host asked once more
    with the same operation id): not a refusal, the host may have started
    the VM (L9)."""
    from tools.dashboard.microvm_launch import LOST_REPLY

    return status is None and record.get("refusal") in LOST_REPLY


def _refused_reason(size: dict, refusals: list[dict]) -> tuple[str, str]:
    """``(refusal code, card reason)`` when no host took the launch. "No host
    has room" only when every host said ``host-at-capacity``; otherwise each
    host's own refusal reaches the card (§7, register P7), and the code is
    the first that was not about room."""
    if all(r["refusal"] == "host-at-capacity" for r in refusals):
        return NO_HOST_HAS_ROOM, f"no Firecracker host has room for {_type_text(size)}"
    code = next(r["refusal"] for r in refusals if r["refusal"] != "host-at-capacity")
    parts = [f"{r.get('label') or r['machine_pub'][:12]}: {r['refusal']}"
             + (f" ({r['detail']})" if r.get("detail") else "") for r in refusals]
    return code, f"no Firecracker host took the launch of {_type_text(size)}: " + "; ".join(parts)


def _local(data, record) -> bool:
    """A refusal launch_on_host made here, before any host was asked
    (lane 2 marks it ``at: local``): every host would get the same."""
    return isinstance(data, dict) and data.get("at") == "local"


def _fail(name: str, reason: str) -> None:
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

    if dashboard_db.get_session(name) is None:
        return
    STATE_AUTHORITY.transition(name, "FAILED", cause="placement", reason=reason,
                               failed_phase="requesting", retryable=True)


def _type_text(size: dict) -> str:
    return f"{int(size['vcpu'])} vCPU / {int(size['mem_mib']) // 1024} GB"


async def place(request, launch: dict, size: dict, host: str | None = None) -> tuple[int, dict]:
    """Launch *launch* (``{project, harness?, model?, account?, primer?,
    primer_text?}``) at machine type *size* on a Firecracker host:
    ``(http status, body)``.

    *host*, a host's serving key, pins the launch to that host (the operator
    chose its row in the launch picker, auto-1sbir): only it is tried, never
    another, and a host that cannot take it is refused by name
    (HOST_NOT_SERVING, UNKNOWN_MACHINE_TYPE, HOST_AT_CAPACITY). Without one,
    placement round-robins over the organization's hosts that admit *size*."""
    from agents import workspace_settings
    from tools.dashboard import fleet_machines

    try:
        proj = await asyncio.to_thread(workspace_settings.get_workspace, launch["project"])
    except KeyError:
        return 400, {"error": f"unknown project {launch['project']!r}",
                     "refusal": "unknown-project", "size": size, "refusals": []}
    # §6.3: every Firecracker host of the workspace's organization is in one
    # pool: the members its ledger admits as hosts (auto-yhsbs.7). A grant
    # is for that organization, so a host of another would refuse it.
    targets = [t for t in await fleet_machines.launch_targets(proj.graph_project)
               if t.get("reachable") and t.get("firecracker")
               and t.get("org") == proj.graph_project]
    if host is not None:
        chosen = next((t for t in targets if t["machine_pub"] == host), None)
        if chosen is None:
            return 409, {"error": "that host is not serving this workspace's organization",
                         "refusal": HOST_NOT_SERVING, "size": size, "refusals": [],
                         "machine_pub": host}
        if not _offers(chosen, size):
            return 400, {"error": f"{chosen.get('label') or 'that host'} does not offer "
                                  f"{_type_text(size)}",
                         "refusal": UNKNOWN_MACHINE_TYPE, "size": size, "refusals": [],
                         "machine_pub": host}
        admit = _admit(chosen, size)
        if not (admit and admit.get("ok")):
            return 409, {"error": f"{chosen.get('label') or 'that host'} has no room for "
                                  f"{_type_text(size)} now",
                         "refusal": HOST_AT_CAPACITY, "check": (admit or {}).get("check"),
                         "size": size, "refusals": [], "machine_pub": host}
        targets = [chosen]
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
    if host is None:                  # a chosen host is not a turn of the rotation
        _next[_type(size)] = start + 1

    from tools.dashboard.session_monitor import session_monitor

    name = launch.get("session") or await asyncio.to_thread(_session_name)
    # The row first, before any work, as a container create writes it: the
    # next create's name check then sees this one (two in one second).
    await session_monitor.register_pending(
        name, session_type="container", project=proj.id,
        harness=launch.get("harness") or proj.harness or "claude")
    if order:
        from tools.dashboard import microvm_launch     # lane 2, auto-is2mz
    for target in order:
        attempt = {**launch, "session": name, "operation_id": secrets.token_hex(16)}
        status, data, record = await microvm_launch.launch_on_host(
            request, attempt, target["host"], size)
        if status is not None and 200 <= status < 300:
            data = data if isinstance(data, dict) else {}
            from tools.dashboard import microvm_lifecycle
            microvm_lifecycle.remember_launch(name, launch)
            return 202, {"tmux_name": name, "label": "", "type": "container",
                         "backend": "microvm", "pending": True, "size": size,
                         "machine_pub": target["machine_pub"],
                         "operation_id": attempt["operation_id"],
                         # The host marks a repeated create "repeated" (P9), the
                         # dashboard's own create's word (host lane 579feffcc).
                         **({"repeated": True} if data.get("repeated") else {})}
        if _lost(status, record):
            # Not a refusal: the VM may be running there, so no other host is
            # tried. The row stays on this host, whose events, reconcile and
            # the reaper settle it; reported as the remote create reports it.
            from tools.dashboard import microvm_lifecycle
            microvm_lifecycle.remember_launch(name, launch)
            logger.warning("microvm placement %s: the reply from %s was lost; not trying "
                           "another host", name, target.get("label") or target["machine_pub"][:12])
            return 502, {"error": record.get("detail") or record.get("refusal"),
                         "refusal": record.get("refusal"), "at": record.get("at"),
                         "tmux_name": name, "machine_pub": target["machine_pub"],
                         "size": size}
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

    code, reason = _refused_reason(size, refusals)
    if order:
        microvm_launch.discard_launch_secrets(name)
    await asyncio.to_thread(_fail, name, reason)
    return 409, {"error": reason, "refusal": code, "size": size,
                 "tmux_name": name, "refusals": refusals}


# ---- resume, retry and restart (graph://c3bb7668-cbf task 1) --------------------

#: The session's host could not be asked (design §9 Q4, D13).
HOST_UNREACHABLE = "host-unreachable"
#: A VM row without the disk and machine type a resume names again (launched
#: before they were recorded), or without its placement.
NOT_RESUMABLE = "not-resumable"
#: How often restart looks whether the stopped VM's row has ENDED.
RESTART_POLL_S = 0.5


async def relaunch(request, name: str) -> tuple[int, dict]:
    """Resume (from ENDED) or retry (from FAILED) the microvm session *name*:
    a new VM on the SAME host, on its kept session disk, under a fresh grant
    whose ``resume_of`` is the previous grant (the host checks it is this
    session's own STOPPED record and disk), at the machine type the member
    chose. The row enters LAUNCHING through the transition authority's
    conditional transition, legal only from ENDED or FAILED, before anything
    else: a second relaunch of the same session loses it and is refused 409
    without touching anything (so a refusal's rollback and FAILED are only
    ever the winner's). The harness continues its transcript when the row has
    one. ``(http status, body)``; a refusal fails the row with its reason, as
    a launch no host took does."""
    from agents import workspace_settings
    from tools.dashboard import microvm_launch, microvm_lifecycle
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

    # Synchronous, on the event loop, up to and including the transition:
    # every relaunch runs here, so two of one session cannot both take it.
    row = dashboard_db.get_session(name)
    placement = dashboard_db.get_session_placement(name)
    needed = ("host_machine_pub", "host_persona_pub", "grant_id", "session_disk_id",
              "microvm_size")
    if row is not None and row.get("state") not in ("ENDED", "FAILED"):
        # Entry into a launch only from a terminal state (graph://92ed929a-3ec).
        return 409, {"error": f"session '{name}' is not ended or failed", "tmux_name": name}
    if row is None or placement is None or not all(placement.get(k) for k in needed):
        return 409, {"error": f"{name} has no recorded host, disk and machine type to resume on",
                     "refusal": NOT_RESUMABLE, "tmux_name": name}
    try:
        proj = workspace_settings.get_workspace(row.get("project") or "")
    except KeyError:
        return 400, {"error": f"unknown project {row.get('project')!r}",
                     "refusal": "unknown-project", "tmux_name": name}
    if not STATE_AUTHORITY.transition(name, "LAUNCHING", phase="requesting",
                                      cause="microvm:relaunch", only_from=("ENDED", "FAILED")):
        return 409, {"error": f"session '{name}' is already launching", "tmux_name": name}
    host = {"org": proj.graph_project, "persona_pub": placement["host_persona_pub"],
            "machine_pub": placement["host_machine_pub"]}
    launch = {"session": name, "project": proj.id, "harness": row.get("harness"),
              "model": row.get("model"), "operation_id": secrets.token_hex(16),
              "resume_uuid": row.get("session_uuid") or None}
    # Row-prep for a relaunch, as a container retry does: the previous
    # process's tail offset and screen state are not this one's; this launch
    # gets its own start job.
    await asyncio.to_thread(dashboard_db.revive_session, name, file_offset=0)
    microvm_lifecycle.relaunch_begins(name)
    status, data, record = await microvm_launch.launch_on_host(
        request, launch, host, placement["microvm_size"],
        resume={"resume_of": placement["grant_id"],
                "session_disk_id": placement["session_disk_id"]})
    if status is not None and 200 <= status < 300:
        microvm_lifecycle.remember_launch(name, launch)
        return 202, {"tmux_name": name, "status": "resuming", "backend": "microvm",
                     "machine_pub": host["machine_pub"]}
    if _lost(status, record):
        # As placement: the VM may be running there; the host's events,
        # reconcile and the reaper settle the row.
        microvm_lifecycle.remember_launch(name, launch)
        return 502, {"error": record.get("detail") or record.get("refusal"),
                     "refusal": record.get("refusal"), "tmux_name": name,
                     "machine_pub": host["machine_pub"]}
    microvm_launch.discard_launch_secrets(name)
    # A definite refusal or a create never delivered: the host keeps the
    # session's STOPPED record under the previous grant (it puts it back), so
    # the record names that grant again for the next resume or retry.
    await asyncio.to_thread(
        dashboard_db.set_session_placement, name, backend=dashboard_db.BACKEND_MICROVM,
        host=placement.get("host"), host_machine_pub=placement["host_machine_pub"],
        grant_id=placement["grant_id"], host_persona_pub=placement["host_persona_pub"],
        session_disk_id=placement["session_disk_id"], size=placement["microvm_size"])
    if status is None:
        reason = (f"the session's host could not be reached "
                  f"({record.get('refusal') or 'no reply'})")
        await asyncio.to_thread(_fail, name, reason)
        return 503, {"error": reason, "refusal": HOST_UNREACHABLE, "tmux_name": name,
                     "machine_pub": host["machine_pub"]}
    body = dict(data) if isinstance(data, dict) else {}
    code = body.get("refusal") or "refused"
    await asyncio.to_thread(_fail, name, f"{code}: {body.get('error') or code}")
    return status, {**body, "refusal": code, "tmux_name": name}


async def restart(request, name: str) -> tuple[int, dict]:
    """Restart the microvm session *name*: stop its VM through the forwarded
    kill (the session disk is kept), wait for its row to END (the host's
    vm.state STOPPED, through microvm_lifecycle), then resume it
    (:func:`relaunch`). The kill is answered here; the rest runs on, as a
    container restart is one lifecycle job admitted by the request."""
    from tools.dashboard import fleet_machines, remote_api, tmux_route
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import STEP_TIMEOUTS_S

    host = await asyncio.to_thread(tmux_route.runtime_host, name)
    if host is None:
        return 409, {"error": f"{name} has no recorded host", "refusal": NOT_RESUMABLE,
                     "tmux_name": name}
    status, data, record = await remote_api.call_json(
        fleet_machines.session_host_target(name, host), "POST", f"/api/terminal/{name}/kill", {})
    if status is None:
        return 503, {"error": "the session's host could not be reached "
                              f"({record.get('refusal') or 'no reply'})",
                     "refusal": HOST_UNREACHABLE, "tmux_name": name}
    if not 200 <= status < 300:
        body = dict(data) if isinstance(data, dict) else {}
        return status, {**body, "tmux_name": name}

    async def resume_once_ended():
        deadline = time.monotonic() + STEP_TIMEOUTS_S["stopping"]
        while time.monotonic() < deadline:
            row = await asyncio.to_thread(dashboard_db.get_session, name)
            if row is not None and row.get("state") == "ENDED":
                await relaunch(request, name)
                return
            await asyncio.sleep(RESTART_POLL_S)
        logger.warning("microvm restart %s: the stopped VM's row did not end in %ss; "
                       "not resumed", name, STEP_TIMEOUTS_S["stopping"])

    _restarts.add(asyncio.get_running_loop().create_task(resume_once_ended()))
    for task in [t for t in _restarts if t.done()]:
        _restarts.discard(task)
    return 202, {"tmux_name": name, "status": "restarting", "backend": "microvm"}


#: Restarts waiting for their stopped VM's row to end (a reference each).
_restarts: set = set()
