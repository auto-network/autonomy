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
from contextlib import closing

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


def _only_begun(org: str) -> bool:
    """The first moments on another computer of the same person, when not even
    the founding can be read: the store is there and empty, or its first copy
    is running. Where an organization is founded something is written at once."""
    from tools.dashboard import session_presence
    from tools.graph.db import _org_db_path
    from tools.network.fleet_sync.sweep_receive import Phase, first_copy_total, read_bootstrap

    if len(session_presence._active_roster() or ()) < 2:
        return False
    with closing(sqlite3.connect(f"file:{_org_db_path(org)}?mode=ro", uri=True)) as conn:
        copy = read_bootstrap(conn)
        running = copy is not None and copy.phase is not Phase.COMPLETE or first_copy_total(conn) is not None
        return running or not any(
            conn.execute(f"SELECT EXISTS(SELECT 1 FROM {table})").fetchone()[0] for table in ("sources", "settings"))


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
        return not any(others.values()) and (comes_from_elsewhere(org, begun=bool(others)) or _only_begun(org))
    except Exception:  # noqa: BLE001 - a list that is empty for another reason is not explained by this one
        logger.debug("whether %s is complete here can't be told", org, exc_info=True)
        return False


def arriving() -> list[str]:
    """The organizations that are incomplete here, also when some of their
    workspaces have come already: a copy brings one after the other."""
    from tools.data_paths import LOCAL_STORE_KEYS
    from tools.graph import org_ops

    return [ref.slug for ref in org_ops.list_orgs()
            if ref.slug not in LOCAL_STORE_KEYS and getattr(ref, "type", None) != "followed" and incomplete(ref.slug)]


# ── how far it is ─────────────────────────────────────────────────────────
#
# The synchronization counts its bytes when a pull ends, and a first copy is
# one long pull: until then those counters stand still. What arrives is written
# into the store in small batches, though, so the store's size says how much is
# here. It is read from outside. The share is that of the rows: the sending
# computer says at the start how many there are in all (an older one doesn't,
# and then there is none), and those that are here are counted.

#: The speed is that of the last minute, and not said from a shorter look.
WINDOW_S = 60.0
SHORTEST_S = 10.0
#: How much time is left is said from a look this long, and only while its two
#: halves were about as fast as each other.
STEADY_S = 45.0
UNEVEN = 2.0
#: So long nothing new: another computer of theirs isn't sending it.
STILL_S = 300.0
#: The rows are counted at most this often: in a large store that reads much.
COUNT_S = 15.0

_lock = threading.Lock()
#: org -> {"seen": [(when, bytes)], "grew": when it last grew}
_looks: dict[str, dict] = {}
#: org -> {"seen": [(when, rows)], "total", "share": the highest one, "next": when to count again, "counting"}
_rows: dict[str, dict] = {}


def _bytes_here(org: str) -> int:
    from tools.graph.db import _org_db_path

    conn = sqlite3.connect(f"file:{_org_db_path(org)}?mode=ro", uri=True)
    try:
        page, count, free = (conn.execute(f"PRAGMA {name}").fetchone()[0]
                             for name in ("page_size", "page_count", "freelist_count"))
        return page * (count - free)
    finally:
        conn.close()


def _counts(org: str, what: str = "first_copy_counts"):
    """What the synchronization's own reader *what* says of the store, or None."""
    from tools.graph.db import _org_db_path
    from tools.network.fleet_sync import sweep_receive

    try:
        with closing(sqlite3.connect(f"file:{_org_db_path(org)}?mode=ro", uri=True)) as conn:
            return getattr(sweep_receive, what)(conn)
    except Exception:  # noqa: BLE001 - then without it
        logger.debug("%s of %s can't be told", what, org, exc_info=True)
        return None


def _count(org: str, now: float) -> None:
    """Count the rows of *org* and remember them with their time."""
    began, counts = time.monotonic(), None
    try:
        counts = _counts(org)
    finally:
        with _lock:
            rows = _rows.setdefault(org, {"seen": [], "share": None})
            rows["counting"] = False
            # A store so large that counting takes long is counted less often.
            rows["next"] = now + max(COUNT_S, 20 * (time.monotonic() - began))
            if counts:
                rows["total"] = counts["total"]
                rows["share"] = max(rows["share"] or 0, min(99, 100 * counts["here"] // counts["total"]))
                rows["seen"] = [look for look in rows["seen"] if 0 <= now - look[0] <= WINDOW_S] + [(now, counts["here"])]


def _in_background(count, *args) -> None:
    threading.Thread(target=count, args=args, name="first-copy-count", daemon=True).start()


def _share(org: str, now: float) -> dict:
    """``{share, left_s}`` from the last count. The share is in whole
    hundredths, never less than it was and never 100, since the copy isn't
    through; None where the whole isn't known (yet). A page never waits for a
    count: one is begun when the last is old enough, and shows the next time."""
    with _lock:
        rows = _rows.setdefault(org, {"seen": [], "share": None})
        due = not rows.get("counting") and not rows.get("next", now) > now
        if due:
            rows["counting"] = True
    if due:
        _in_background(_count, org, now)
    with _lock:
        fresh = rows["seen"] and now - rows["seen"][-1][0] <= WINDOW_S
        return {"share": rows["share"], "left_s": _left_s(rows["seen"], rows["total"]) if fresh else None}


def _left_s(seen: list[tuple], total: int) -> float | None:
    """The seconds until *total* rows are here, None unless the rows came
    steadily for a while."""
    (first, had), (last, here) = seen[0], seen[-1]
    if last - first < STEADY_S:
        return None
    middle = min(seen, key=lambda look: abs(look[0] - (first + last) / 2))
    if not first < middle[0] < last:
        return None
    before, after = (middle[1] - had) / (middle[0] - first), (here - middle[1]) / (last - middle[0])
    if min(before, after) <= 0 or max(before, after) > UNEVEN * min(before, after):
        return None
    return max(0, total - here) * (last - first) / (here - had)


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


def _only_computer() -> bool:
    """Whether it is known that this person has no other computer."""
    from tools.dashboard import session_presence
    from tools.network import fleet_roster

    try:
        # Without an entry it never joined others. The roster says None to that and to an error alike.
        active = session_presence._active_roster()
        return len(active) < 2 if active is not None else not fleet_roster.load_entries(org=None)
    except Exception:  # noqa: BLE001 - not known
        return False


def progress(now: float | None = None) -> list[dict]:
    """``{org, bytes, rate, quiet_s, share, left_s, one_step}`` of every
    organization that isn't complete here yet. *one_step*: nothing comes before
    the person's key is open here once more. They closed the page before their
    joining was through, or were let in while they weren't looking."""
    from tools.dashboard import org_sync_channels

    now = time.time() if now is None else now
    out = []
    locked = set(org_sync_channels.without_certificate())
    alone = bool(locked) and _only_computer()
    for org in arriving():
        try:
            row = {"org": org, **_look(org, _bytes_here(org), now), **_share(org, now)}
            # Another computer of their own can send it all the same.
            row["one_step"] = org in locked and (alone or row["quiet_s"] >= STILL_S)
            out.append(row)
        except Exception:  # noqa: BLE001 - one unreadable store says nothing, the page stands
            logger.debug("how far %s is can't be told", org, exc_info=True)
    return out


def attachments_to_come() -> list[dict]:
    """``{org, attachments}`` of every organization whose first copy is through
    and whose attachments aren't all here: their bytes come after it. Only one
    whose copy said how much there is in all, so none from before that."""
    from tools.data_paths import LOCAL_STORE_KEYS
    from tools.graph import org_ops

    out = []
    for ref in org_ops.list_orgs():
        if ref.slug in LOCAL_STORE_KEYS or getattr(ref, "type", None) == "followed":
            continue
        missing = _counts(ref.slug, "attachments_to_come")
        if missing and not incomplete(ref.slug):
            out.append({"org": ref.slug, "attachments": missing})
    return out
