"""The operator's other machines as the Sessions page sees them (bead
auto-mje3g, design 64906530 revision f984e30b).

* :func:`launch_targets` answers the chooser's first question -- which
  machines can this dashboard launch on -- and, for each, what it has free:
  live sessions, RAM, disk, load. This machine is always first and is
  sampled locally; every other ACTIVE roster machine is asked through
  session-control's ``status`` op, all at once, so the answers are ready by
  the time a workspace is picked. A machine that does not answer in time is
  listed unreachable, with the last time it was pulled from.
* :func:`remote_sessions` gives the Active list its remote cards: the live
  rows each reachable machine builds for its own session:registry, addressed
  ``<name>@<machine>``; for a machine that cannot be reached, its presence
  rows, marked unreachable, so the operator still sees what runs there.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)

#: How long the chooser waits for one machine before calling it unreachable.
STATUS_TIMEOUT_S = 4.0
#: One answer per machine and op is shared by every caller for this long,
#: and concurrent callers share one in-flight request, so N open pages cost
#: one relay pair per machine per window, not N.
CACHE_TTL_S = 10.0

_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_inflight: dict[tuple[str, str], asyncio.Future] = {}


async def remote_status(pub: str, *, timeout: float = STATUS_TIMEOUT_S) -> dict:
    """Machine *pub*'s ``GET /api/machine/status`` through the remote API
    (graph://9642ab99-bae T5a), as a reply record: ``{ok: true, result}`` or
    a typed refusal."""
    from tools.dashboard import remote_api, session_control_client as scc

    status, data, record = await remote_api.call_json(
        (remote_api.FLEET, pub), "GET", "/api/machine/status", timeout=timeout)
    if status is None:
        return record
    if status != 200 or not isinstance(data, dict):
        return scc.refusal("status-failed", str((data or {}).get("error")
                                                if isinstance(data, dict) else status),
                           at="peer")
    return scc.ok(data)


async def _ask(pub: str, *, now=None) -> dict:
    """Machine *pub*'s status, cached for CACHE_TTL_S, single-flight."""
    import time

    key = (pub, "status")
    current = time.monotonic() if now is None else now
    hit = _cache.get(key)
    if hit is not None and current - hit[0] < CACHE_TTL_S:
        return hit[1]
    pending = _inflight.get(key)
    if pending is not None:
        return await asyncio.shield(pending)
    future = asyncio.get_running_loop().create_future()
    _inflight[key] = future
    try:
        reply = await remote_status(pub)
        _cache[key] = (time.monotonic(), reply)
        future.set_result(reply)
        return reply
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        _inflight.pop(key, None)
        if future.done() and not future.cancelled():
            future.exception()  # mark retrieved


def forget(pub: str) -> None:
    """Drop *pub*'s cached status: it just refused, and the next read must
    ask it again rather than repeat what it said before."""
    _cache.pop((pub, "status"), None)


def machine_state(reply: dict) -> dict:
    """How a machine that did not answer reads: unreachable, or reachable but
    without remote sessions enabled (a missing capability or grant)."""
    from tools.dashboard import remote_view

    refusal = reply.get("refusal")
    # The code names the failed check; detail and ``at`` (this machine or
    # the target) say what and where, so the chooser never has to guess.
    facts = {"reason": refusal, "detail": reply.get("detail"), "at": reply.get("at")}
    if remote_view.refusal_state(refusal, reply.get("detail")) == "not_enabled":
        return {"reachable": False, "state": "not_enabled", **facts}
    return {"reachable": False, "state": "unreachable", **facts}


def _context():
    from tools.dashboard import session_presence

    local = session_presence.local_machine()
    roster = session_presence._active_roster() or {}
    names = session_presence._machine_names()
    last = session_presence._peer_last_success_s()
    return local, roster, names, last


def _label(pub: str, roster: dict, names: dict) -> str:
    return names.get(roster.get(pub, "")) or pub[:12]


async def launch_targets() -> list[dict]:
    """This machine, then every other active roster machine, with figures."""
    from tools.dashboard import machine_resources
    from tools.dashboard.dao import dashboard_db

    local, roster, names, last = await asyncio.to_thread(_context)
    if local is None:
        return []
    live = await asyncio.to_thread(dashboard_db.get_live_sessions)
    here = await asyncio.to_thread(machine_resources.sample)
    targets = [{
        "machine_pub": local.machine_pub,
        "label": _label(local.machine_pub, roster, names),
        "local": True, "reachable": True, "state": "reachable",
        "live_sessions": len(live), **here, "unreachable_since": None,
    }]
    others = sorted(pub for pub in roster if pub != local.machine_pub)

    async def ask(pub: str) -> dict:
        label = _label(pub, roster, names)
        reply = await _ask(pub)
        base = {"machine_pub": pub, "label": label, "local": False}
        if not reply.get("ok"):
            return {**base, **machine_state(reply), "refusal": reply.get("refusal"),
                    "unreachable_since": last.get(pub)}
        result = reply.get("result") or {}
        target = {**base, "reachable": True, "state": "reachable",
                  "unreachable_since": None,
                  "live_sessions": result.get("live_sessions", result.get("active")),
                  **(result.get("resources") or {})}
        if isinstance(result.get("firecracker"), dict):
            # A Firecracker host: its machine types and what it admits now
            # (graph://11b8d0f1-4b0 §10.2), for placement (microvm_placement).
            target["firecracker"] = result["firecracker"]
        return target

    targets.extend(await asyncio.gather(*(ask(pub) for pub in others)))
    return targets


def label_for(pub: str) -> str:
    """The display name of roster machine *pub* (its key is *pub*)."""
    _local, roster, names, _last = _context()
    return _label(pub, roster, names)


def presence_rows() -> list[dict]:
    """The other machines' sessions from the synced presence Settings, as
    session-store rows keyed ``name@machine_pub``. Which sessions exist is
    presence's to say; live detail arrives as forwarded events."""
    from tools.dashboard import session_presence

    return [{
        "session_id": f"{r['tmux_name']}@{r['machine_pub']}",
        "project": r.get("project") or "", "type": r.get("type") or "container",
        "label": r.get("label") or "", "role": r.get("role") or "",
        "harness": r.get("harness"), "model": r.get("model"), "org": r.get("org"),
        "state": r.get("state"), "is_live": True, "started_at": r.get("since"),
        "machine": r["machine"], "machine_pub": r["machine_pub"],
        "machine_reachable": bool(r.get("reachable")),
    } for r in session_presence.read_presence() if not r.get("local")]
