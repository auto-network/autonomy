"""A microvm session's liveness, from the host service that runs it
(graph://11b8d0f1-4b0 §2 row 13, §5, §10.1 "Live state"; auto-43u21, D7).

A microvm session has no tmux pane or container on this machine, so no local
probe can say whether it lives. Its host's event stream says it instead,
and this module maps those events onto the lifecycle's EXISTING states and
startup_state chips (§5.2), through the one transition authority
(``STATE_AUTHORITY``). The events, read by ``remote_sessions.RemoteEvents``
on the host's ``GET /api/events`` stream:

* ``vm.state {s, state, reason, boot_id}``
* ``guest.ready {s, boot_id, guest_pub}``
* ``setup.exited {s, code, log_tail}``
* ``harness.started {s}``
* ``harness.exited {s, code}``

Whenever that stream (re)connects, each live microvm session on the host is
reconciled with ``GET /api/session/{s}/vm`` (``{vm_state, reason, boot_id,
setup: {phase, exit_code, log_tail}}``), so nothing missed while it was down
is lost. A launch chip only moves forward; the screen poll's chips
(confirming_trust onward) and ACTIVE stay the dashboard's own.
"""

from __future__ import annotations

import asyncio
import json
import logging

logger = logging.getLogger(__name__)

#: The event topics this module owns; RemoteEvents hands them here and never
#: republishes them.
TOPICS = ("vm.state", "guest.ready", "setup.exited", "harness.started", "harness.exited")

#: The launch chips in the order a launch passes them (§5.2). An event may
#: only move a LAUNCHING row forward along this list.
def _launch_order() -> tuple:
    from tools.dashboard.session_lifecycle_worker import STEP_TIMEOUTS_S

    chips = tuple(STEP_TIMEOUTS_S)
    chips = chips[:chips.index("stopping")]
    # The upload has no budget, so no table entry: it comes after requesting.
    at = chips.index("requesting") + 1
    return chips[:at] + ("uploading_workspace",) + chips[at:]


LAUNCH_ORDER = _launch_order()

#: The host's VM states (§5.1) that are launch progress, and their chip.
_VM_CHIP = {
    "ALLOCATED": "preparing_workspace",
    "PREPARING": "preparing_workspace",
    "BOOTING": "launching_container",
    "GUEST_READY": "setup_running",
    "RUNNING": "harness_starting",
}
_LIVE = ("LAUNCHING", "ACTIVE", "STOPPING")

#: ``start(name, config)``: enqueue the lifecycle worker's start job for a
#: microvm session whose harness has started (installed by server.py).
_start_hook = None
#: What each launch's start job needs that only the create request knew
#: (its primer, as ``primer_url``), from placement. Memory only, as a
#: container's queued job config is: a restart mid-launch loses it there too.
_launches: dict[str, dict] = {}
#: Sessions whose start job is enqueued: once each.
_started: set[str] = set()


def set_start_hook(hook) -> None:
    global _start_hook
    _start_hook = hook


def remember_launch(name: str, launch: dict) -> None:
    """Keep *launch*'s primer, model and harness for its start job."""
    kept = {k: launch.get(k) for k in ("project", "primer_text", "harness", "model")
            if launch.get(k) is not None}
    if launch.get("primer") is not None:
        kept["primer_url"] = launch["primer"]       # the container job's key
    _launches[name] = kept


def relaunch_begins(name: str) -> None:
    """A resume, retry or restart of *name* begins (microvm_placement.relaunch):
    the new launch's start job is enqueued again at its harness.started, as
    the first launch's was (the name is the same, the launch is new)."""
    _started.discard(name)


def _start(row: dict) -> None:
    """Enqueue *row*'s start job once: the screen poll, the trust dialog,
    the first message and ACTIVE, as for a container (§5.2; auto-wn013)."""
    name = row["tmux_name"]
    if _start_hook is None or name in _started or row.get("state") != "LAUNCHING":
        return
    config = {"project": row.get("project"), "harness": row.get("harness"),
              **_launches.pop(name, {})}
    if _start_hook(name, config):
        _started.add(name)


def stop_given_up(name: str) -> bool:
    """Home gave up on *name*'s launch (its start job failed or could not be
    enqueued, the reaper failed it): stop its VM through the forwarded kill,
    as the lifecycle worker tears down a failed container launch (parity;
    the session disk is kept, §7). Call from a worker thread, after FAILED
    is recorded. Returns whether the host accepted the kill; a refusal or an
    unreachable host is logged, and kill on the failed card still works."""
    from tools.dashboard import fleet_machines, remote_api, tmux_route
    from tools.dashboard.tmux_send import run_on_loop

    try:
        host = tmux_route.runtime_host(name)
    except Exception:
        logger.warning("microvm lifecycle: placement of %s unreadable; its VM is not stopped",
                       name, exc_info=True)
        return False
    if host is None:
        return False
    try:
        # The forwarded kill's own bound, the one Home's @remote forward of
        # this route uses (remote_api.call's default): nothing shorter, which
        # could give up inside the host's shutdown deadline and teardown.
        status, _data, record = run_on_loop(remote_api.call_json(
            fleet_machines.session_host_target(name, host), "POST", f"/api/terminal/{name}/kill", {}), None)
    except Exception as exc:
        logger.warning("microvm lifecycle: kill of %s on %s not sent: %s", name, host[:12], exc)
        return False
    if status is None or status >= 300:
        logger.warning("microvm lifecycle: kill of %s on %s refused: %s", name, host[:12],
                       record.get("refusal") if status is None else status)
        return False
    logger.info("microvm lifecycle: %s failed at launch; its VM was stopped", name)
    return True


def _authority():
    from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

    return STATE_AUTHORITY


def _row(name: str) -> dict | None:
    from tools.dashboard.dao import dashboard_db

    return dashboard_db.get_session(name)


def _owned(host: str, name) -> dict | None:
    """*name*'s row, when it is a microvm session that *host* runs: a host
    reports only on its own sessions."""
    from tools.dashboard.dao import dashboard_db

    if not isinstance(name, str) or not name:
        return None
    row = _row(name)
    if row is None or row.get("backend") != dashboard_db.BACKEND_MICROVM:
        return None
    return row if row.get("host_machine_pub") == host else None


def _rank(chip) -> int:
    return LAUNCH_ORDER.index(chip) if chip in LAUNCH_ORDER else -1


#: Every guest- or host-supplied text stored on a row is cut to this many
#: characters, as the host cuts its own failure reasons (start_sequence).
TEXT_LIMIT = 1000


def _text(value) -> str:
    return str(value)[:TEXT_LIMIT]


def _exit_code(code) -> int | None:
    """*code* when it is the integer contract S names, else None (a string
    or a float such as 0.4 is not an exit code)."""
    return code if isinstance(code, int) and not isinstance(code, bool) else None


#: The phase a launch is in while Home is still sending its create call:
#: the call IS the upload of the bundle (auto-typ0k). It has no reaper
#: budget: Home cannot see the host receive (its local connector buffers the
#: body in seconds), so the create call is the clock. It ends on the host's
#: 2xx (upload_accepted), a typed refusal, or a lost reply; the host bounds
#: its own side.
UPLOADING = "uploading_workspace"
#: The reason a launch left in the upload by a dashboard restart fails with.
UPLOAD_INTERRUPTED = "upload interrupted by a restart"


def upload_started(name: str) -> bool:
    """Home began sending *name*'s create call: its phase is the upload, and
    the host's ALLOCATED/PREPARING wait for the host's 2xx."""
    return _authority().transition(name, "LAUNCHING", phase=UPLOADING,
                                   cause="microvm:upload-started", only_from=("LAUNCHING",))


def upload_accepted(name: str) -> bool:
    """The host answered the create (2xx): the upload is over, and
    preparing_workspace's budget starts now. Home's own transition: the
    host's ALLOCATED/PREPARING, sent while it was still receiving, never
    moved the row (_advance)."""
    row = _row(name)
    if row is None or row.get("state") != "LAUNCHING" or row.get("startup_state") != UPLOADING:
        return False
    return _authority().transition(name, "LAUNCHING", phase="preparing_workspace",
                                   cause="microvm:create-accepted", only_from=("LAUNCHING",))


def fail_interrupted_uploads() -> list[str]:
    """At dashboard start: a microVM launch left in the upload has no create
    call any more (the call was the previous process's), and the upload
    phase has no budget of its own, so nothing else would ever end it. Each
    is failed, retryable, with UPLOAD_INTERRUPTED. Run once at startup,
    nothing periodic."""
    from tools.dashboard.dao import dashboard_db

    failed = []
    for listed in dashboard_db.get_live_sessions():
        row = _row(listed.get("tmux_name") or "")
        if (row and row.get("backend") == dashboard_db.BACKEND_MICROVM
                and row.get("state") == "LAUNCHING" and row.get("startup_state") == UPLOADING
                and _fail(row, "microvm:upload-interrupted", UPLOAD_INTERRUPTED, UPLOADING)):
            failed.append(row["tmux_name"])
    return failed


def _advance(row: dict, chip: str, cause: str) -> bool:
    """Move a LAUNCHING row forward to *chip*; never back, never out of
    LAUNCHING (ACTIVE is the dashboard's: the first response), and never
    into LAUNCHING from a row that has since become FAILED or ENDED. A row
    still uploading is not moved to preparing_workspace by the host's
    ALLOCATED/PREPARING: the host reports them while it is still receiving
    the bundle, which started that phase's budget minutes early
    (auto-typ0k); Home's upload_accepted moves it on the host's 202. A
    later chip (BOOTING onward) proves the host has the bundle, so it still
    advances a row whose 202 never arrived."""
    if row.get("state") != "LAUNCHING":
        return False
    if row.get("startup_state") == UPLOADING and chip == "preparing_workspace":
        return False
    if _rank(row.get("startup_state") or "requesting") >= _rank(chip):
        return False
    return _authority().transition(row["tmux_name"], "LAUNCHING", phase=chip, cause=cause,
                                   only_from=("LAUNCHING",))


def _end(row: dict, cause: str, reason: str) -> bool:
    if row.get("state") not in _LIVE:
        return False
    return _authority().transition(row["tmux_name"], "ENDED", cause=cause,
                                   reason=_text(reason), only_from=_LIVE)


def _fail(row: dict, cause: str, reason: str, phase: str | None = None) -> bool:
    if row.get("state") not in _LIVE:
        return False
    return _authority().transition(
        row["tmux_name"], "FAILED", cause=cause, reason=_text(reason),
        failed_phase=phase or row.get("startup_state") or row.get("state") or "",
        retryable=True, only_from=_LIVE)


def _stopping(row: dict, cause: str) -> bool:
    if row.get("state") not in ("LAUNCHING", "ACTIVE"):
        return False
    return _authority().transition(row["tmux_name"], "STOPPING", phase="stopping",
                                   cause=cause, only_from=("LAUNCHING", "ACTIVE"))


def _exited(row: dict, reason: str, cause: str) -> bool:
    """The harness exited, or the VM stopped without Home asking: an ACTIVE
    session ends (§5.2, as a container is removed when its harness exits);
    a launch fails with the reason (§7), it does not end."""
    if row.get("state") == "LAUNCHING":
        return _fail(row, cause, f"{reason} during launch")
    return _end(row, cause, reason)


def _responsiveness(row: dict, answer: dict) -> bool:
    """Record the host's word on whether the guest answers (``responsive``,
    ``since`` on vm.state and /vm; auto-2uxol.7): three missed heartbeats
    set ``vm_unresponsive_since`` in harness_state, recovery clears it. The
    lifecycle state is not touched. Returns whether the record changed."""
    from tools.dashboard.dao import dashboard_db

    responsive = answer.get("responsive")
    if not isinstance(responsive, bool):
        return False
    try:
        current = (json.loads(row.get("harness_state") or "{}") or {}).get(
            "vm_unresponsive_since")
    except (TypeError, ValueError):
        current = None
    if responsive:
        if current is None:
            return False
        dashboard_db.patch_harness_state(row["tmux_name"], {"vm_unresponsive_since": None})
        return True
    if current is not None:
        return False
    # The host always sends since (the ruled shape): stored as it is.
    dashboard_db.patch_harness_state(row["tmux_name"],
                                     {"vm_unresponsive_since": answer.get("since")})
    return True


def _apply_vm_state(row: dict, vm_state, reason, cause: str) -> bool:
    if vm_state == "GUEST_READY" and reason:
        # The host gives GUEST_READY a reason only once the harness has
        # exited (session_api.vm): a missed harness.exited, made up here.
        return _exited(row, _text(reason), cause)
    if vm_state in _VM_CHIP:
        changed = _advance(row, _VM_CHIP[vm_state], cause)
        if vm_state == "RUNNING":
            _start(_row(row["tmux_name"]) or row)
        return changed
    if vm_state == "STOPPING":
        return _stopping(row, cause)
    if vm_state in ("STOPPED", "DESTROYED"):
        reason = _text(reason or f"VM {vm_state.lower()}")
        # After Home's own stop the row is STOPPING and ends; any other
        # stop is the harness exiting (the host stops the VM on it).
        return (_end(row, cause, reason) if row.get("state") == "STOPPING"
                else _exited(row, reason, cause))
    if vm_state == "FAILED":
        return _fail(row, cause, reason or "the host reported the VM failed")
    return False


def _setup_exited(row: dict, code, log_tail, cause: str) -> bool:
    if code is None:
        return False
    if _exit_code(code) is None:
        return _fail(row, cause, f"setup reported an exit code that is not an integer: "
                                 f"{_text(repr(code))[:80]}", phase="setup_running")
    if code == 0:
        return _advance(row, "harness_starting", cause)
    detail = f"setup exited {code}"
    if log_tail:
        detail += f": {str(log_tail)[-TEXT_LIMIT:]}"
    return _fail(row, cause, detail, phase="setup_running")


def apply_event(host: str, topic: str, data: dict) -> bool:
    """Map one host event onto the session's lifecycle. Returns True when
    the row changed. Runs in a thread (it writes the database)."""
    if topic not in TOPICS:
        return False
    row = _owned(host, data.get("s"))
    if row is None:
        return False
    cause = f"host:{topic}"
    if topic == "vm.state":
        noticed = _responsiveness(row, data)
        return _apply_vm_state(row, data.get("state"), data.get("reason"), cause) or noticed
    if topic == "guest.ready":
        return _advance(row, "setup_running", cause)
    if topic == "setup.exited":
        return _setup_exited(row, data.get("code"), data.get("log_tail"), cause)
    if topic == "harness.started":
        changed = _advance(row, "harness_starting", cause)
        _start(_row(row["tmux_name"]) or row)
        return changed
    # harness.exited
    code = _exit_code(data.get("code"))
    return _exited(row, f"harness exited {code if code is not None else '(no valid code)'}",
                   cause)


#: The guest states (§5.1) in which its boot key is known: launch secrets
#: can be sealed to it.
_GUEST_UP = ("GUEST_READY", "RUNNING")
#: Sessions whose launch-secret delivery is in flight: one at a time each.
_delivering: set[str] = set()


async def _send_registry() -> None:
    """The card reads the VM's answering state from the registry."""
    from tools.dashboard.session_monitor import session_monitor

    await session_monitor._broadcast_registry()


async def on_event(host: str, topic: str, data: dict) -> bool:
    changed = await asyncio.to_thread(apply_event, host, topic, data)
    if changed and topic == "vm.state" and isinstance(data.get("responsive"), bool):
        await _send_registry()
    if topic == "guest.ready":
        row = await asyncio.to_thread(_owned, host, data.get("s"))
        if row is not None:
            await _deliver_held(row)
    return changed


async def _deliver_held(row: dict) -> None:
    """Deliver *row*'s held launch secrets, sealed to the key its guest
    reported (microvm_secrets, auto-81ddf), while it is LAUNCHING; a row
    that left LAUNCHING drops them. Never blocks the caller."""
    from tools.dashboard import microvm_launch

    name = row["tmux_name"]
    fresh = await asyncio.to_thread(_row, name) or row
    if fresh.get("state") != "LAUNCHING":
        microvm_launch.discard_launch_secrets(name)
        return
    if name in _delivering or microvm_launch.held_launch_secrets(name) is None:
        return
    _delivering.add(name)
    asyncio.get_running_loop().create_task(_launch_secrets(name))


async def _launch_secrets(name: str) -> None:
    from tools.dashboard import microvm_secrets

    try:
        delivered = await microvm_secrets.deliver_launch_secrets(name)
        logger.info("microvm lifecycle: %d launch secret(s) delivered into %s",
                    len(delivered), name)
    except Exception as exc:
        # Still held: the next reconcile of this session tries again. The
        # harness meanwhile waits for them, then asks to sign in, as a
        # container's does; its argv prefix reports each file not delivered.
        logger.warning("microvm lifecycle: launch secrets not delivered into %s: %s",
                       name, exc)
    finally:
        _delivering.discard(name)


def apply_vm(row: dict, status: int | None, vm) -> bool:
    """Reconcile *row* with its host's ``GET /api/session/{s}/vm`` answer.
    *status* None is no answer (the host unreachable): nothing changes, the
    card shows the host unreachable (§7). Any other answer that carries a
    refusal fails a live row with it (§5.2, "any refusal")."""
    if status is None:
        return False
    cause = "host:reconcile"
    if status != 200:
        refusal = vm.get("refusal") if isinstance(vm, dict) else None
        if not refusal:
            return False
        detail = vm.get("error") or vm.get("detail") or ""
        return _fail(row, cause, f"the host refused: {refusal}" + (f" ({detail})" if detail
                                                                   and detail != refusal
                                                                   else ""))
    noticed = _responsiveness(row, vm)
    changed = _apply_vm_state(row, vm.get("vm_state"), vm.get("reason"), cause) or noticed
    setup = vm.get("setup") if isinstance(vm.get("setup"), dict) else {}
    fresh = _row(row["tmux_name"]) or row
    return _setup_exited(fresh, setup.get("exit_code"), setup.get("log_tail"), cause) or changed


async def reconcile(name: str) -> bool:
    """Ask *name*'s host for its VM and reconcile the row with the answer."""
    from tools.dashboard import remote_api

    row = await asyncio.to_thread(_row, name)
    host = (row or {}).get("host_machine_pub")
    if row is None or row.get("backend") != "microvm" or not host \
            or row.get("state") not in _LIVE:
        return False
    status, data, _record = await remote_api.call_json(
        await remote_api.host_target(host, name), "GET", f"/api/session/{name}/vm")
    changed = await asyncio.to_thread(apply_vm, row, status, data)
    if status == 200 and isinstance(data, dict) and data.get("vm_state") in _GUEST_UP:
        # A guest.ready this stream missed is made up here (§10.1: on every
        # (re)connect Home delivers the launch secrets it still holds).
        await _deliver_held(row)
    return changed


async def on_connected(host: str) -> None:
    """*host*'s event stream (re)connected: reconcile every live microvm
    session it runs, for whatever happened while the stream was down."""
    from tools.dashboard.dao import dashboard_db

    names = await asyncio.to_thread(dashboard_db.live_microvm_sessions, host)
    for name in names:
        try:
            await reconcile(name)
        except Exception:
            logger.warning("microvm lifecycle: reconcile of %s failed", name, exc_info=True)
