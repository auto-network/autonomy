"""Whether an organization that comes from another computer is complete here yet.

Its settings, and its workspaces among them, come at the end of the first copy,
which can take long. Until then a list of its workspaces is empty, and "none"
would be untrue. Whether another computer of the organization is sending right
now, or none can be reached, isn't told apart: what is said holds for both.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def comes_from_elsewhere(org: str, begun: bool) -> bool:
    """Whether *org*'s content has to come to this computer from another one:
    the person was invited into it; or it is theirs, they have other computers,
    and a pull has *begun*. Without that last one it would be said for good on
    the computer it was founded on, while the second one is switched off. Not
    known, of the founding or of their computers, is no."""
    from tools.dashboard import session_presence
    from tools.graph import org_ops

    ref = org_ops.get_org(org)
    founding = org_ops.founding_result(org, ref.id) if ref is not None else None
    mine = org_ops.persona_pub_for_org(founding.genesis_id) if founding is not None else None
    if not mine:
        return False
    return mine != founding.founder_persona_pub or begun and len(session_presence._active_roster() or ()) > 1


def incomplete(org: str) -> bool:
    """*org* comes from elsewhere, and no pull of it from another computer has
    ever come to its end here. A success is written only then, so one that broke
    off still counts as incomplete, and the first that finishes ends it. (The
    recorded phase of a whole copy is no help: a computer that has just joined
    has none.) Not known is no."""
    try:
        from tools.graph.db import _org_db_path
        from tools.network.fleet_sync_scheduler import SQLiteFleetSyncStore

        others = SQLiteFleetSyncStore(_org_db_path(org)).peer_last_success()       # an entry for each a pull was begun from
        return not any(others.values()) and comes_from_elsewhere(org, begun=bool(others))
    except Exception:  # noqa: BLE001 - a list that is empty for another reason is not explained by this one
        logger.debug("whether %s is complete here can't be told", org, exc_info=True)
        return False


def without_workspaces(shown: set[str]) -> list[str]:
    """The organizations that are incomplete here and have no workspace among
    the *shown* ones."""
    from tools.data_paths import LOCAL_STORE_KEYS
    from tools.graph import org_ops

    return [ref.slug for ref in org_ops.list_orgs()
            if ref.slug not in LOCAL_STORE_KEYS and ref.slug not in shown and getattr(ref, "type", None) != "followed" and incomplete(ref.slug)]
