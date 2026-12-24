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
        # In the launch's organization when it names one (a session's launch,
        # auto-ugz4x: its own organization's workspace, never another's).
        proj = await asyncio.to_thread(lambda: workspace_settings.get_workspace(
            launch["project"], **({"org": launch["org"]} if launch.get("org") else {})))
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
        # The status's admits are the auto-placement rule's: a named host
        # decides on its own live figures (capacity's named rule, operator
        # ruling 2026-11-30), and its refusal comes back as its answer.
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
        if host is not None or (admit is not None and admit.get("ok")):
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
        attempt = {**launch, "session": name, "operation_id": secrets.token_hex(16),
                   **({"named": True} if host is not None else {})}
        status, data, record = await microvm_launch.launch_on_host(
            request, attempt, target["host"], size, host_folders=target.get("folders"))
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
# Each is the session lifecycle worker's job for a microvm row (resume: start,
# retry: retry, restart: restart), admitted by its route as a container's is.

#: The session's host could not be asked (design §9 Q4, D13).
HOST_UNREACHABLE = "host-unreachable"
#: How often a restart looks whether the stopped VM's row has ENDED.
RESTART_POLL_S = 0.5


def run_relaunch(job, writer) -> None:
    """The worker's job resuming (from ENDED) or retrying (from FAILED) the
    microvm session ``job.tmux_name``: a new VM on the SAME host, on its kept
    session disk, under a fresh grant whose ``resume_of`` is the previous grant
    (the host checks it is this session's own STOPPED record and disk), at the
    machine type the member chose; the harness continues its transcript.

    Its first act is the transition authority's conditional transition into
    LAUNCHING, legal only from ENDED or FAILED: a second relaunch of the same
    session admitted meanwhile loses it and changes nothing, so a refusal's
    restore and FAILED are only ever the winner's. A refusal fails the row
    with its reason, as a launch no host took does."""
    name = job.tmux_name
    if not writer.transition(name, "LAUNCHING", phase="requesting",
                             cause="microvm:relaunch", only_from=("ENDED", "FAILED")):
        logger.info("microvm relaunch %s: not ended or failed (already launching)", name)
        return
    from tools.dashboard.tmux_send import run_on_loop

    run_on_loop(_relaunch(name), None)


async def _relaunch(name: str) -> None:
    from agents import workspace_settings
    from tools.dashboard import microvm_launch, microvm_lifecycle, refused_signin
    from tools.dashboard.dao import dashboard_db

    row = await asyncio.to_thread(dashboard_db.get_session, name)
    kept = await asyncio.to_thread(refused_signin.kept, row)
    placement = await asyncio.to_thread(dashboard_db.get_session_placement, name)
    proj = await asyncio.to_thread(workspace_settings.get_workspace, row.get("project") or "")
    host = {"org": proj.graph_project, "persona_pub": placement["host_persona_pub"],
            "machine_pub": placement["host_machine_pub"]}
    # A resume can only run where its disk is, so it is pinned to that host
    # as a launch the operator names there is: admitted when it physically
    # fits, not by the auto rule's window and reserve (SJC-3, 2026-11-30: a
    # resume refused on readings from before the host counted its cache).
    launch = {"session": name, "project": proj.id, "harness": row.get("harness"),
              "model": row.get("model"), "operation_id": secrets.token_hex(16),
              "resume_uuid": row.get("session_uuid") or None, "named": True,
              **({"account": kept["account_id"], "account_org": kept.get("account_org")} if kept else {})}
    # Row-prep for a relaunch, as a container retry does: the previous
    # process's tail offset and screen state are not this one's; this launch
    # gets its own start job.
    await asyncio.to_thread(dashboard_db.revive_session, name, file_offset=0)
    microvm_lifecycle.relaunch_begins(name)
    status, data, record = await microvm_launch.launch_on_host(
        None, launch, host, placement["microvm_size"],
        resume={"resume_of": placement["grant_id"],
                "session_disk_id": placement["session_disk_id"]})
    if (status is not None and 200 <= status < 300) or _lost(status, record):
        # Accepted, or (as placement) the reply was lost and the VM may be
        # running there: the host's events, reconcile and the reaper settle it.
        microvm_lifecycle.remember_launch(name, launch)
        return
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
        reason = (f"{HOST_UNREACHABLE}: the session's host could not be reached "
                  f"({record.get('refusal') or 'no reply'})")
    else:
        body = data if isinstance(data, dict) else {}
        code = body.get("refusal") or "refused"
        reason = f"{code}: {body.get('error') or code}"
    await asyncio.to_thread(_fail, name, reason)


def run_restart(job, writer) -> None:
    """The worker's restart job for the microvm session ``job.tmux_name``, as
    a container's restart is one: stop its VM through its host's kill (the
    session disk is kept), wait for its row to END (the host's vm.state
    STOPPED, through microvm_lifecycle), then resume it (:func:`run_relaunch`).
    A row that does not END fails as a container's teardown that does not.

    The job is for the VM it was admitted for (``grant_id``): when the row is
    no longer ACTIVE under that grant (an earlier restart queued on the same
    row has replaced it), it does nothing, so it never stops the replacement."""
    from tools.dashboard import fleet_machines, remote_api
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import STEP_TIMEOUTS_S
    from tools.dashboard.tmux_send import run_on_loop

    name = job.tmux_name
    row = dashboard_db.get_session(name) or {}
    placement = dashboard_db.get_session_placement(name) or {}
    if row.get("state") != "ACTIVE" or placement.get("grant_id") != job.config.get("grant_id"):
        logger.info("microvm restart %s: no longer the VM it was admitted for; nothing to do",
                    name)
        return
    status, data, record = run_on_loop(remote_api.call_json(
        fleet_machines.session_host_target(name, job.config["host"]),
        "POST", f"/api/terminal/{name}/kill", {}), None)
    stopped = status is not None and 200 <= status < 300

    def ended() -> bool:
        return (dashboard_db.get_session(name) or {}).get("state") == "ENDED"

    deadline = time.monotonic() + STEP_TIMEOUTS_S["stopping"]
    while stopped and not ended() and time.monotonic() < deadline:
        time.sleep(RESTART_POLL_S)
    if not ended():
        if status is None:
            why = f" ({HOST_UNREACHABLE}: {record.get('refusal') or 'no reply'})"
        elif not stopped:
            error = data.get("error") if isinstance(data, dict) else None
            why = f" (the host refused the stop: {error or status})"
        else:
            why = ""
        writer.fail(name, phase="restart",
                    reason="session teardown did not reach the ended state" + why,
                    retryable=True, attempt=int(job.config.get("attempt", 1)))
        return
    run_relaunch(job, writer)
