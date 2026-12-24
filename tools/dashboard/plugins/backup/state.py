"""How the backups of a person's computers are doing, for one line on their
front page (autonomy.backup.state).

Each computer writes one row of its own, for either kind of backup, from the
runs it recorded. The row reaches the person's other computers, so the page
says that a backup fails whichever of them serves it, also while the one in
question is off. It is judged by the last good copy, and one failed run is a
hiccup: two in a row are said.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from itertools import takewhile

from tools.dashboard.plugins.backup.entrypoints.schemas import AWAY_SET_ID, DRILL_SET_ID, RUN_SET_ID
from tools.graph.schemas.backup_state import SCHEMA_REVISION, SET_ID, WHY

logger = logging.getLogger(__name__)

STORE = "personal"
#: An unchanged row is written anew this often, to say that the computer lives.
AGAIN_S = 6 * 3600.0
#: How long the line stays away once somebody put it away: a backup that fails
#: is never silenced for good.
AWAY_S = 86400.0
#: What may be fine as it is: files that stay closed on purpose. It is said
#: again once there are more of them.
MAY_BE_FINE = "offsite-incomplete"
AWAY_KEY = "default"
_SAID = {"no-place": "isn\u2019t connected", "full": "is full", "own-disk-full": "own disk", "not-writable": "written to",
         "stopped": "it was stopped"}


def _at(iso: object) -> float:
    try:
        return datetime.fromisoformat(str(iso)).timestamp()
    except ValueError:
        return 0.0


def _why(failures: list) -> str:
    words = str(failures[0]) if failures else ""
    order = ("own-disk-full", "no-place", "full", "not-writable", "stopped")
    return next((why for why in order if _SAID[why] in words), "error")


def judge(runs: list[tuple[str, dict]], drills: list[tuple[str, dict]], now: float) -> dict | None:
    """The row for these runs, any order; None when there never was one. Of
    two tiers the more frequent one counts: it is the one that is late first."""
    if not runs:
        return None
    tier = "hourly" if any(k.startswith("hourly:") for k, _p in runs) else "daily"

    def of(which: str) -> list[tuple[dict, float]]:
        ours = sorted(((k, p) for k, p in runs if k.startswith(which + ":")), reverse=True)
        return [(p, _at(p.get("finished_at") or p.get("started_at"))) for _k, p in ours]
    ended, daily = of(tier), of("daily")
    good_at = max((t for p, t in ended if p["verdict"] == "complete"), default=0.0)

    def since(bad) -> float | None:
        """When an unbroken row of at least two bad runs, the newest among
        them, began. Hourly runs are kept for two days, daily ones for weeks:
        those say it when they were bad all the while."""
        def row(of_these: list[tuple[dict, float]]) -> list[float]:
            return [t for p, t in takewhile(lambda run: bad(run[0]), of_these)]
        these = row(ended)
        return min([these[-1], *row(daily)[-1:]]) if len(these) >= 2 else None

    state, began, why, unread = "ok", good_at or now, "", 0
    # Without a snapshot nothing was tried: the program was missing, or its place.
    drill = max((d for d in drills if d[1].get("snapshot_id") and d[1].get("verdict") != "running"), default=None)
    if (t := since(lambda p: p["verdict"] == "failed")) is not None:
        state, began, why = "failed", t, _why(ended[0][0].get("failures") or [])
    elif (t := since(lambda p: p.get("offsite") == "failed")) is not None:
        state, began = "offsite-failed", t
    elif (t := since(lambda p: p.get("offsite") in ("incomplete", "failed"))) is not None:
        state, began = "offsite-incomplete", t
        unread = int((ended[0][0].get("offsite_unread") or {}).get("files") or 0)
    elif drill and drill[1].get("verdict") != "pass":
        state, began = "drill-failed", _at(drill[1].get("finished_at") or drill[1].get("started_at"))
    return {"state": state, "since": began, "good_at": good_at, "interval_s": 3600 if tier == "hourly" else 86400,
            "reported_at": now, "why": why if why in WHY else "error", "unread": unread}


def report(now: float | None = None) -> bool:
    """Write this computer's row when it says something new, or is old."""
    from tools.dashboard.tokens_rollup import machine_identity
    from tools.graph import settings_ops
    now = time.time() if now is None else now
    machine = machine_identity()
    if not machine:
        return False

    def rows(set_id: str) -> list[tuple[str, dict]]:
        return [(m.key, m.payload) for m in settings_ops.read_set(set_id, org="machine", peers=[]).members]
    new = judge(rows(RUN_SET_ID), rows(DRILL_SET_ID), now)
    if new is None:
        return False
    old = (settings_ops.read_set_key(SET_ID, machine, org=STORE, peers=[]) or {}).get("payload")
    if old and old["state"] == new["state"]:
        new["since"] = min(old["since"], new["since"]) if new["state"] != "ok" else new["since"]    # its first runs are forgotten one day
    # A good copy an hour is no news to other computers; a day's worth is.
    if old and all(old[k] == new[k] for k in ("state", "why", "interval_s")) and new["unread"] <= old.get("unread", 0) and now - old["reported_at"] < AGAIN_S \
            and new["good_at"] - old["good_at"] < new["interval_s"] * 2:
        return False
    settings_ops.upsert_by_key(SET_ID, SCHEMA_REVISION, machine, new, org=STORE)
    return True


def _day(at: float, now: float) -> str:
    days = (datetime.fromtimestamp(now).date() - datetime.fromtimestamp(at).date()).days
    return "today" if days < 1 else "yesterday" if days == 1 else f"{days} days ago"


_FAILED = {"no-place": "the chosen place isn\u2019t connected", "full": "the chosen place is full",
           "own-disk-full": "the computer\u2019s own disk is full", "not-writable": "the chosen place can\u2019t be written to",
           "stopped": "it was stopped before it was done"}
_ORDER = ("failed", "late", "offsite-failed", "offsite-incomplete", "drill-failed")


def warning(now: float | None = None) -> dict | None:
    """What the front page says about backups: ``{text, about, unread, fine,
    elsewhere?}`` for the worst that stands on any of the person's computers and isn't put away,
    or None. *fine*: it may be left as it is. *elsewhere*:
    the other computer whose Backup page tells more."""
    from tools.dashboard import session_presence, tokens_rollup
    from tools.graph import settings_ops
    now = time.time() if now is None else now
    members = settings_ops.read_set(SET_ID, org=STORE, peers=[]).members
    if not members:
        return None
    mine = tokens_rollup.machine_identity()
    known = set((session_presence._active_roster() or {}).values()) | {mine}
    names = session_presence._machine_names()
    away = _away()
    found = []
    for m in members:
        p = m.payload
        if m.key not in known:                          # a computer they took out of their fleet
            continue
        # A copy each hour is only told every few: AGAIN_S is no lateness.
        late = p["good_at"] and now - p["good_at"] > 3 * p["interval_s"] + AGAIN_S
        state = "failed" if p["state"] == "failed" else "late" if late else p["state"]
        about = f"{m.key}:{state}"
        put = away.get(about)
        if state == "ok" or put and (now < put["until"] or put.get("fine") and p.get("unread", 0) <= put["unread"]):
            continue
        of = "" if len(known) < 2 else f" of {names.get(m.key) or 'one of your computers'}"
        last, since = _day(p["good_at"], now), _day(p["since"], now)
        began = "today" if since == "today" else f"since {since}" if since == "yesterday" else f"for {since.removesuffix(' ago')}"
        files = {0: "some files", 1: "1 file"}.get(p.get("unread", 0), f"{p.get('unread', 0)} files")
        found.append((_ORDER.index(state), p["good_at"], about, p.get("unread", 0), {
            "failed": f"The last backup{of} failed" + (f": {_FAILED[p['why']]}" if p["why"] in _FAILED else "") + ".",
            "late": f"The last backup{of} is from {last}.",
            "offsite-failed": f"The offsite copy{of} has failed {began}. The local backup is fine.",
            "offsite-incomplete": f"The last offsite copy{of} is missing {files}." if since == "today"
            else f"The offsite copy{of} has been missing {files} {began}.",
            "drill-failed": f"The last test restore{of} failed {since}.",
        }[state]))
    if not found:
        return None
    worst, _good, about, unread, text = min(found)
    return {"text": text, "about": about, "unread": unread, "fine": _ORDER[worst] == MAY_BE_FINE,
            **({} if about.startswith(f"{mine}:") else {"elsewhere": names.get(about.partition(":")[0]) or "that computer"})}


def _away() -> dict:
    from tools.graph import settings_ops
    row = settings_ops.read_set_key(AWAY_SET_ID, AWAY_KEY, org="machine", peers=[]) or {}
    return (row.get("payload") or {}).get("away") or {}


def put_away(about: str, now: float | None = None, *, fine: bool = False, unread: int = 0) -> None:
    """For a day; *fine*: until more files are missing than *unread*."""
    from tools.graph import settings_ops
    now = time.time() if now is None else now
    if fine and not about.endswith(f":{MAY_BE_FINE}"):
        raise ValueError("only files missing elsewhere may be fine as they are")
    away = {k: v for k, v in _away().items() if v.get("fine") or v["until"] > now}
    away[about] = {"until": now + AWAY_S, "fine": fine, "unread": unread}
    settings_ops.upsert_by_key(AWAY_SET_ID, SCHEMA_REVISION, AWAY_KEY,
                               {"away": away}, org="machine")
