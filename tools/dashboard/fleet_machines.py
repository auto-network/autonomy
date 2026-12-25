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
import hashlib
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


async def remote_status(pub: str, *, timeout: float = STATUS_TIMEOUT_S,
                        target: tuple | None = None) -> dict:
    """Machine *pub*'s ``GET /api/machine/status`` through the remote API
    (graph://9642ab99-bae T5a), as a reply record: ``{ok: true, result}`` or
    a typed refusal. *target* is the call target, the fleet machine *pub*
    unless given (an organization's host is called in its organization)."""
    from tools.dashboard import remote_api, session_control_client as scc

    status, data, record = await remote_api.call_json(
        target or (remote_api.FLEET, pub), "GET", "/api/machine/status", timeout=timeout)
    if status is None:
        return record
    if status != 200 or not isinstance(data, dict):
        return scc.refusal("status-failed", str((data or {}).get("error")
                                                if isinstance(data, dict) else status),
                           at="peer")
    return scc.ok(data)


async def _ask(pub: str, *, now=None, target: tuple | None = None) -> dict:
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
        reply = await remote_status(pub, target=target)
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


def other_machines() -> list[dict]:
    """The person's other active computers: ``{machine_pub, label}`` each.
    None when this one is in no fleet, as after a fresh install. LookupError
    when there is a fleet and this computer can't say which it is in it."""
    local, roster, names, _last = _context()
    if local is None:
        if roster:
            raise LookupError("this computer's place in the fleet can't be read")
        return []
    return [{"machine_pub": pub, "label": _label(pub, roster, names)}
            for pub in sorted(roster) if pub != local.machine_pub]


def _hex64(value) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value))


def org_hosts(orgs=None) -> list[dict]:
    """Every organization host this dashboard can call: for each
    organization it serves, the members holding ``host:serve`` in its fold
    (``org_authority.hosts``), each with the call target its claim's profile
    names -- ``{org, persona_pub, machine_pub, machine_id}``, *machine_pub*
    the host's serving key there (decision note graph://d8214670-eb6 §10,
    auto-yhsbs.7). A host removed from the ledger is no longer one. A host
    whose profile is not a host's is not listed; an organization whose
    ledger cannot be read lists none, and says so. *orgs* limits it to
    those organization slugs (each one's own ledger only)."""
    from tools.dashboard import org_authority, org_sync_channels
    from tools.fleet.hostsvc import join

    out = []
    for slug in sorted(org_sync_channels.provider()()):
        if orgs is not None and slug not in orgs:
            continue
        try:
            members = org_authority.hosts(slug)
        except Exception:
            logger.warning("fleet machines: the ledger of %s could not be read; its hosts "
                           "are not listed", slug, exc_info=True)
            continue
        for member in members:
            profile = member.profile or {}
            if (profile.get("kind") != join.PROFILE_KIND or not _hex64(profile.get("serving_pub"))
                    or not _hex64(profile.get("machine_id"))):
                logger.warning("fleet machines: host %s in %s has no host profile; not listed",
                               member.current_key[:12], slug)
                continue
            # Called by its current key, the one its hello proves.
            out.append({"org": slug, "persona_pub": member.current_key,
                        "machine_pub": profile["serving_pub"],
                        "machine_id": profile["machine_id"],
                        "invite_id": member.invite_id,
                        # The host's own claim: the revoke that removes it
                        # from the organization names this event (L4).
                        "claim_id": member.claim_id})
    return out


def host_labels(org: str) -> dict:
    """invite_id -> the label the organization gave that invitation (its
    org:join link's label, the word Membership's Invitations shows), for
    *org*. A failure to read them is raised, never read as "no labels"."""
    from tools.dashboard.org_membership_routes import _link_grants

    return {ref: g["label"] for ref, g in _link_grants(org).items()
            if isinstance(g, dict) and isinstance(g.get("label"), str) and g["label"].strip()}


def host_target(org: str | None, machine_pub: str) -> tuple:
    """The call target of organization *org*'s host whose serving key is
    *machine_pub*: ``("org", {org, persona_pub, machine_pub})`` while that
    organization's fold lists it (:func:`org_hosts`, its ledger only), else
    ``("unknown", machine_pub)``, which the remote API refuses. Read at each
    call: a revoked host is not called. A serving key is a host's in ONE
    organization, and a profile is self-asserted, so it is looked up only
    in the organization it is called for."""
    from tools.dashboard import remote_api

    if org:
        for host in org_hosts([org]):
            if host["machine_pub"] == machine_pub:
                return remote_api.ORG, {k: host[k] for k in ("org", "persona_pub", "machine_pub")}
    return "unknown", machine_pub


def session_host_target(session: str, machine_pub: str) -> tuple:
    """:func:`host_target` for the microvm session *session* (a tmux name or
    target) on the host *machine_pub*: in the organization whose host it
    runs on, found by the host's persona key its placement recorded at
    launch (a persona key is a host's in one organization). Never from the
    session's workspace, looked up at call time: a workspace removed or
    renamed since made its sessions unreachable, so they could not even be
    closed (SJC-3, 2026-11-29: "unknown-machine" for its own key). Read at
    each call: a revoked host is not called."""
    from tools.dashboard import remote_api, tmux_route
    from tools.dashboard.dao import dashboard_db

    placement = dashboard_db.get_session_placement(tmux_route._session_name(session)) or {}
    persona = placement.get("host_persona_pub")
    if persona:
        for host in org_hosts():
            if host["persona_pub"] == persona and host["machine_pub"] == machine_pub:
                return remote_api.ORG, {k: host[k] for k in ("org", "persona_pub", "machine_pub")}
    return "unknown", machine_pub


def host_label(org: str | None, machine_pub: str) -> str | None:
    """The label organization *org* gave the host whose serving key is
    *machine_pub* (its invitation's label, the word the launch picker and
    Membership show), or None when *org* lists no such host or its
    invitation has no label. Read at each call from the fold and the link
    rows, as the picker reads it (auto-q6upb)."""
    if not org or not machine_pub:
        return None
    for host in org_hosts([org]):
        if host["machine_pub"] == machine_pub:
            return host_labels(org).get(host.get("invite_id"))
    return None


async def launch_targets(org: str | None = None) -> list[dict]:
    """This machine, then every other active roster machine, with figures,
    then the hosts of organization *org* (:func:`org_hosts`): the only
    Firecracker hosts.

    The launch picker is for one workspace, so one organization (the
    operator's ruling, auto-q8gyj): only *org*'s hosts are listed, none
    without it, never another organization's identity of the same machine.
    Each is named by the label its invitation was given, never its key, and
    a host is listed only while it is serving: one that does not answer its
    organization's status call is not offered as a place to launch."""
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
        return target

    async def ask_host(host: dict) -> dict:
        from tools.dashboard import remote_api

        pub = host["machine_pub"]
        call = {k: host[k] for k in ("org", "persona_pub", "machine_pub")}
        reply = await _ask(pub, target=(remote_api.ORG, call))
        base = {"machine_pub": pub, "label": labels[host["invite_id"]],
                "local": False, "org": host["org"], "host": call}
        if not reply.get("ok"):
            return None                                  # not serving: not offered
        result = reply.get("result") or {}
        target = {**base, "reachable": True, "state": "reachable", "unreachable_since": None,
                  "live_sessions": result.get("live_sessions", result.get("active")),
                  **(result.get("resources") or {})}
        if isinstance(result.get("firecracker"), dict):
            # Its machine types and what it admits now (graph://11b8d0f1-4b0
            # §10.2), for placement (microvm_placement).
            target["firecracker"] = result["firecracker"]
        if isinstance(result.get("folders"), dict):
            # The organization's folder versions whose image it holds
            # (auto-ge2s4): the launch ships no bundle for a mirror it holds.
            target["folders"] = result["folders"]
        return target

    hosts = await asyncio.to_thread(org_hosts, [org]) if org else []
    labels = await asyncio.to_thread(host_labels, org) if hosts else {}
    named = []
    for host in hosts:
        if host.get("invite_id") in labels:
            named.append(host)
        else:
            # A defect to surface, never a row to invent: org_invite always
            # labels a host's invitation.
            logger.warning("fleet machines: host %s in %s has no invitation label "
                           "(invite %s); not listed", host["machine_pub"][:12], org,
                           host.get("invite_id"))
    hosts = named
    answers = await asyncio.gather(*(ask(pub) for pub in others),
                                   *(ask_host(h) for h in hosts))
    targets.extend(t for t in answers if t is not None)
    return targets


def host_state(reply: dict) -> dict:
    """The Hosts screen's one classifier (design 3ccb4b19, view state
    host-view-state-analysis.md): a host's status reply becomes one state.
    ``ready``: it answered and admits its first machine type (16 vCPU /
    16 GB); ``full``: it answered and refuses that type, *check* naming the
    refusing check; ``not_serving``: reachable but refused (machine_state's
    not_enabled), *reason* the refusal code; ``offline``: it did not
    answer."""
    if reply.get("ok"):
        fc = reply["result"]["firecracker"]
        first = fc["machine_types"][0]
        admit = next(a for a in fc["admits"]
                     if (a["vcpu"], a["mem_mib"]) == (first["vcpu"], first["mem_mib"]))
        if admit["ok"]:
            return {"state": "ready", "since": None, "check": None, "reason": None}
        return {"state": "full", "since": None, "check": admit["check"], "reason": None}
    if machine_state(reply)["state"] == "not_enabled":
        return {"state": "not_serving", "since": None, "check": None,
                "reason": reply.get("refusal")}
    return {"state": "offline", "since": None, "check": None, "reason": None}


async def org_host_rows(org: str) -> list[dict]:
    """The Hosts screen's rows for organization *org*: one per host its fold
    lists, labelled by its invitation (None without one), asked for its
    status in that organization:
    ``{label, claim_id, state, since, check, reason, resources, vms}``,
    *resources* and *vms* None when it did not answer."""
    from tools.dashboard import remote_api

    hosts = await asyncio.to_thread(org_hosts, [org])
    labels = await asyncio.to_thread(host_labels, org) if hosts else {}

    async def row(host: dict) -> dict:
        call = {k: host[k] for k in ("org", "persona_pub", "machine_pub")}
        reply = await _ask(host["machine_pub"], target=(remote_api.ORG, call))
        result = reply.get("result") if reply.get("ok") else None
        return {"label": labels.get(host["invite_id"]), "claim_id": host["claim_id"],
                **host_state(reply),
                "resources": result["resources"] if result else None,
                "vms": result["active"] if result else None}

    return list(await asyncio.gather(*(row(h) for h in hosts)))


#: A host's usage report samples CPU over a second and lists its datasets.
USAGE_TIMEOUT_S = 30.0


async def org_host_usage(org: str, machine_pub: str) -> tuple[int, dict]:
    """``(status, body)``: organization *org*'s host *machine_pub*'s
    ``GET /api/machine/usage`` (auto-6ojyn), asked in that organization, so
    it details only *org*'s sessions and folds every other organization into
    one aggregate. 404 when *org*'s fold does not list the host."""
    from tools.dashboard import remote_api

    target = await asyncio.to_thread(host_target, org, machine_pub)
    if target[0] != remote_api.ORG:
        return 404, {"error": "no such host in this organization"}
    status, data, record = await remote_api.call_json(
        target, "GET", "/api/machine/usage", timeout=USAGE_TIMEOUT_S)
    if status is None:
        return 502, {"error": f"the host did not answer: {record.get('refusal') or 'no reply'}"}
    if status != 200 or not isinstance(data, dict):
        return 502, {"error": f"the host answered {status}"}
    return 200, data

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


def member_rows() -> list[dict]:
    """The sessions other members run on their own computers, from the lists
    their computers sign into each organization: title, assistant, whose, and
    whether it runs. Nothing here opens one, so no address and no machine key
    leave with it. ``member`` is empty when their name isn't known here."""
    from tools.dashboard import member_message_client, session_presence, session_visibility

    names: dict[tuple[str, str], str] = {}
    out = []
    for org in sorted({sink.org for sink in session_presence.org_sinks()}):
        try:
            listed = session_presence.read_org_presence(org)
        except Exception:
            logger.warning("the members' sessions of %r could not be read", org, exc_info=True)
            continue
        for r in listed:
            persona = str(r["persona_pub"])
            if r["local"] or session_visibility.whose(persona, org) is session_visibility.OPERATOR:
                continue
            if (org, persona) not in names:
                name = member_message_client.member_label(org, persona)
                names[org, persona] = "" if name == persona[:12] else name
            out.append({
                "id": hashlib.sha256(f"{org}:{r['machine_pub']}:{r['tmux_name']}".encode()).hexdigest()[:16],
                "org": org, "member": names[org, persona],
                "label": r.get("label") or "", "harness": r.get("harness") or "",
                "state": r["state"], "started_at": r.get("since"),
                "reachable": bool(r["reachable"]),
            })
    return sorted(out, key=lambda r: (r["member"] == "", r["member"].lower(), -(r["started_at"] or 0)))
