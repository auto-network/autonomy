"""Whether an organization that comes from another computer is complete here yet.

Its workspaces come with the first copy, which can take long. Until they are
here a list of them is empty, and "none" would be untrue. Whether another
computer of the organization is sending right now, or none can be reached,
isn't told apart: what is said holds for both.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time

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


# ── how far it is ─────────────────────────────────────────────────────────
#
# The synchronization counts its bytes when a pull ends, and a first copy is
# one long pull: until then those counters stand still. What arrives is written
# into the store in small batches, though, so the store's size says how much is
# here. It is read from outside; the synchronization isn't touched.

#: The speed is that of the last minute, and not said from a shorter look.
WINDOW_S = 60.0
SHORTEST_S = 10.0

_lock = threading.Lock()
#: org -> {"seen": [(when, bytes)], "grew": when it last grew}
_looks: dict[str, dict] = {}


def _bytes_here(org: str) -> int:
    from tools.graph.db import _org_db_path

    conn = sqlite3.connect(f"file:{_org_db_path(org)}?mode=ro", uri=True)
    try:
        page, count, free = (conn.execute(f"PRAGMA {name}").fetchone()[0]
                             for name in ("page_size", "page_count", "freelist_count"))
        return page * (count - free)
    finally:
        conn.close()


def _look(org: str, size: int, now: float) -> dict:
    """Remember *size* and say what it means: ``{bytes, rate, quiet_s}``. The
    rate is bytes a second, None while it isn't known or nothing comes."""
    with _lock:
        past = _looks.setdefault(org, {"seen": [], "grew": now})
        seen = past["seen"]
        if seen and size > seen[-1][1]:
            past["grew"] = now
        # Smaller after a clean-up, or nobody looked for a while: a new start.
        if seen and (size < seen[-1][1] or now - seen[-1][0] > WINDOW_S):
            seen.clear()
        seen.append((now, size))
        while len(seen) > 1 and now - seen[0][0] > WINDOW_S:
            seen.pop(0)
        span, grown = now - seen[0][0], size - seen[0][1]
        # After a break the copy is sent again from its start: rows come in, and
        # the size stands still until it is past the old point. So quiet_s says
        # that nothing new is here, not that nothing comes.
        return {"bytes": size, "quiet_s": now - past["grew"],
                "rate": grown / span if span >= SHORTEST_S and grown > 0 else None}


def progress(now: float | None = None) -> list[dict]:
    """``{org, bytes, rate, quiet_s}`` of every organization that isn't
    complete here yet."""
    now = time.time() if now is None else now
    out = []
    for org in without_workspaces(set()):
        try:
            out.append({"org": org, **_look(org, _bytes_here(org), now)})
        except Exception:  # noqa: BLE001 - one unreadable store says nothing, the page stands
            logger.debug("how far %s is can't be told", org, exc_info=True)
    return out
