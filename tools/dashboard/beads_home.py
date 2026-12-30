"""Where an organization's bead tracker lives, and getting bead calls there.

An organization's beads are one Dolt database on one machine. That machine is
recorded in ``autonomy.beads.tracker-home`` (personal home, keyed by
organization slug), and every other machine of the operator's fleet forwards
its bead routes there, limited to the caller's organization (scoped forward,
graph://ed11c7dc-c52). No database credential leaves the holding machine.

The record is a placement fact, written by the machine that holds the tracker:
when it provisions an organization's database (beads_provision), or at
startup for a tracker that predates the record (:func:`claim_existing`). A
machine never provisions a tracker for an organization recorded elsewhere
(:func:`elsewhere`), so two diverging bead databases cannot arise.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)


def _local_pub() -> str | None:
    from tools.dashboard import session_presence

    local = session_presence.local_machine()
    return local.machine_pub if local else None


def holder(org: str | None) -> str | None:
    """The machine_pub recorded as holding *org*'s tracker, or None."""
    if not org:
        return None
    from tools.graph import settings_ops
    from tools.graph.schemas.beads_tracker_home import TRACKER_HOME_SET_ID

    try:
        members = settings_ops.read_set(TRACKER_HOME_SET_ID, org="personal",
                                        key_equals=str(org)).members
    except Exception:
        logger.debug("beads home: placement for %s unreadable", org, exc_info=True)
        return None
    payload = members[0].payload if members else None
    pub = payload.get("machine_pub") if isinstance(payload, dict) else None
    return pub if isinstance(pub, str) and pub else None


def elsewhere(org: str | None) -> str | None:
    """The other machine holding *org*'s tracker, or None when it is this
    one or unrecorded (then the tracker here answers, as before)."""
    pub = holder(org)
    return pub if pub and pub != _local_pub() else None


def record(org: str, recorded_by: str) -> bool:
    """Record THIS machine as holding *org*'s tracker, unless any machine
    already is. True when this call wrote the row."""
    local = _local_pub()
    if not org or not local or holder(org):
        return False
    from tools.graph import ops as graph_ops
    from tools.graph.schemas.beads_tracker_home import (
        TRACKER_HOME_REVISION,
        TRACKER_HOME_SET_ID,
    )

    graph_ops.add_setting(TRACKER_HOME_SET_ID, TRACKER_HOME_REVISION, str(org),
                          {"machine_pub": local, "recorded_by": recorded_by},
                          org="personal", state="raw")
    logger.info("beads home: %s's tracker recorded on this machine (%s)", org, recorded_by)
    return True


def _has_tracker_service() -> bool:
    """Whether this node runs a Dolt tracker at all (the `beads` profile)."""
    from tools import beads_provision

    try:
        beads_provision._dolt_container()
        return True
    except Exception:
        return False


def claim_existing() -> list[str]:
    """At startup: record this machine for every organization whose tracker
    it already holds and nobody has recorded. A machine without a tracker
    service claims nothing. Returns the organizations recorded."""
    if not _has_tracker_service():
        return []
    from tools import data_paths
    from tools.graph import org_ops

    # Only what this machine really holds: an organization with its own
    # tracker dir here, and the shared tracker's own organization. Another
    # organization merely falling back to the shared tracker is not claimed,
    # or the first machine to start would claim them all (review of 0017).
    shared = (data_paths.DATA_ROOT / ".beads" / "metadata.json").is_file()
    claimed = []
    for ref in org_ops.list_orgs():
        slug = ref.slug
        if slug in ("personal", "machine"):
            continue
        if data_paths.org_beads_dir(slug) is None and not (shared and slug == _default_org()):
            continue
        try:
            if record(slug, "existing tracker"):
                claimed.append(slug)
        except Exception:
            logger.warning("beads home: could not record %s", slug, exc_info=True)
    return claimed


#: What a computer says that keeps no tracker for the organization, and what
#: another member hears of one that does.
NO_TRACKER = "no bead tracker for this organization"


async def forward_if_elsewhere(request):
    """For a bead route: the response of running *request* on the machine
    holding the caller organization's tracker, or None to run it here. A
    request that already arrived from another machine is never sent on. A
    session that runs here for another member finds no tracker."""
    from starlette.responses import JSONResponse

    from tools.dashboard import api_auth, remote_api, session_visibility

    if (getattr(request, "scope", None) or {}).get(remote_api.SCOPE_KEY) is not None:
        return None
    principal = api_auth.principal_from_request(request)
    if principal.org_bound and await asyncio.to_thread(
            session_visibility.caller_person, principal) is not session_visibility.OPERATOR:
        return JSONResponse({"error": NO_TRACKER}, status_code=404)
    org = api_auth.organization_scope_from_request(request) or _default_org()
    pub = await asyncio.to_thread(elsewhere, org)
    if pub is None:
        return None
    target = (remote_api.FLEET, pub)
    rule = remote_api.rule_of(request.scope.get("endpoint")) or remote_api.RemoteRule(
        (remote_api.FLEET, remote_api.ORG), org_scoped=True)
    refused = remote_api.authorize_forward(request, target, rule=rule)
    if refused is not None:
        return refused
    return await remote_api.forward(request, target,
                                    acting_org=remote_api.acting_org_for(request, target))


def _default_org() -> str:
    """The organization an unscoped caller's beads belong to (the operator's
    own work: the shared tracker's organization)."""
    import os

    return os.environ.get("AUTONOMY_DEFAULT_ORG", "autonomy")


def uses_the_shared_one(org: str | None) -> bool:
    """Whether the shared tracker is *org*'s: the default organization's and
    an unscoped caller's. Any other has its own or none."""
    return not org or org == _default_org()
