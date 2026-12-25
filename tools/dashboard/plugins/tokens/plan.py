"""One plan over its last seven days: how much of its week was used and when,
and what used it (auto-km73a).

The provider's own percentages are the fixed points: each change of them is
kept (harness_usage_settings.with_reading). Between two of them the line follows
the work on record, which every machine gives for its own calls in quarter
hours (:func:`local`); one joins them (:func:`build`).
"""
from __future__ import annotations

from typing import Any, Callable

from tools.dashboard.dao.dashboard_db import USAGE_SLOT_S
from tools.dashboard.harness_usage_settings import FELL_PERCENT, same_week
from tools.dashboard.plugins.tokens.week import _SUMS, SESSIONS, WEEK_S, _weight, worked

#: Sessions and kinds of work a machine names; the rest is one sum.
NAMED = 30


def begins_of(reading: dict[str, Any] | None, now: float) -> tuple[float, bool]:
    """Since when the percentage counts, and whether that is a reset in the
    middle of the week."""
    ends, fell = (reading or {}).get("weekly_resets_at"), (reading or {}).get("weekly_fell_at")
    began = float(ends) - WEEK_S if isinstance(ends, (int, float)) and ends > now else now - WEEK_S
    return (float(fell), True) if isinstance(fell, (int, float)) and fell > began else (began, False)


def local(conn: Any, account: str, *, begins: float, read_at: float, now: float) -> dict[str, Any]:
    """This machine's part: the work of each quarter hour of seven days, as
    ``[start, weight, calls, calls that can't be weighed]``, and who did what
    came after *begins*. ``worked``: what the provider's percentage, read at
    *read_at*, is about."""
    first = int((now - WEEK_S) // USAGE_SLOT_S)
    slots: dict[int, list] = {}
    who: dict[tuple[str, str], float] = {}
    since = -int(-begins // USAGE_SLOT_S)
    for slot, use, name, model, calls, *counts in conn.execute(
            f"SELECT slot, use, tmux_name, model, SUM(calls), {_SUMS} FROM token_usage_sums "
            "WHERE slot >= ? AND account = ? AND paid_by = 'plan' GROUP BY 1, 2, 3, 4", (first, account)):
        weight = _weight(model, counts)
        s = slots.setdefault(slot, [slot * USAGE_SLOT_S, 0.0, 0, 0])
        s[1], s[2], s[3] = s[1] + (weight or 0.0), s[2] + int(calls), s[3] + (int(calls) if weight is None else 0)
        if slot >= since:
            key = ("session", name) if use in SESSIONS and name else ("use", use)
            who[key] = who.get(key, 0.0) + (weight or 0.0)
    ranked = sorted(who.items(), key=lambda x: -x[1])
    names = [name for (kind, name), _ in ranked[:NAMED] if kind == "session"]
    told = {n: label for n, label in conn.execute(
        f"SELECT tmux_name, label FROM tmux_sessions WHERE tmux_name IN ({','.join('?' for _ in names)})", names)} if names else {}
    return {"slots": [slots[s] for s in sorted(slots)], "worked": worked(conn, account, begins, read_at),
            "who": [{"kind": kind, "id": name, "label": told.get(name) or "", "weight": w} for (kind, name), w in ranked[:NAMED]],
            "others": sum(w for _, w in ranked[NAMED:])}


def _between(slots: list[list], a: float, b: float) -> list[tuple[float, float]]:
    """``[(end, weight)]`` of the pieces of quarter hours from *a* to *b*."""
    out = []
    for start, weight, *_ in slots:
        since, until = max(a, start), min(b, start + USAGE_SLOT_S)
        if until > since:
            out.append((until, weight * (until - since) / USAGE_SLOT_S))
    return out


def line(points: list[dict[str, Any]], slots: list[list], *, size: float | None, now: float) -> list[list[list[float]]]:
    """The percent used, as stretches of ``[at, percent]``: a new one begins
    where the week did or where the use was reset. *size*: the work a whole week
    holds, for the end of a stretch, after its last reading."""
    out: list[list[list[float]]] = []

    def go_on(since: float, used: float, until: float, to: float | None) -> None:
        """Along the work done, up to *to* or, without it, by *size*."""
        parts = _between(slots, since, until)
        whole, done = sum(w for _, w in parts), 0.0
        for at, weight in parts:
            done += weight
            share = (to - used) * done / whole if to is not None and whole else done / size * 100 if to is None and size else 0.0
            out[-1].append([at, round(min(100.0, used + share), 1)])
        last = out[-1][-1][1] if to is None else to         # also when nothing was done until then
        if out[-1][-1] != [until, last]:
            out[-1].append([until, last])
    for i, p in enumerate(points):
        at, used, ends = p["at"], float(p["used_percent"]), p.get("resets_at")
        before = points[i - 1] if i else None
        if before is None:
            out.append([[at, used]])
            continue
        was, was_ends = float(before["used_percent"]), before.get("resets_at")
        if not same_week(was_ends, ends):               # a new week, from the moment the last one ended
            over = min(max(was_ends, before["at"]), at)
            go_on(before["at"], was, over, None)
            out.append([[over, 0.0]])
            go_on(over, 0.0, at, used)
        elif used <= was - FELL_PERCENT:                # reset in mid-week
            go_on(before["at"], was, at, None)
            out.append([[at, used]])
        else:
            go_on(before["at"], was, at, used)
    if points:                      # nothing new was said since: it is still that
        out[-1].append([now, out[-1][-1][1]])
    first = now - WEEK_S
    cut = []
    for stretch in out:
        old = [x for x in stretch if x[0] < first]
        rest = ([[first, old[-1][1]]] if old and len(old) < len(stretch) else []) + stretch[len(old):]
        if rest:
            cut.append(rest)
    return cut


def build(answers: list[dict[str, Any]], *, account: dict[str, Any], points: list[dict[str, Any]], size: float | None,
          now: float, label_of: Callable[[str], str]) -> dict[str, Any]:
    """The view state of one plan's page. Shares are in percent of its week;
    None when nobody can tell how much a week holds."""
    begins, reset = begins_of(account.get("reading"), now)
    slots: dict[int, list] = {}
    who: list[dict[str, Any]] = []
    uses: dict[str, float] = {}
    others = 0.0
    for m in answers:
        for start, *counts in m["data"]["slots"]:
            s = slots.setdefault(start, [start, 0.0, 0, 0])
            s[1:] = [a + b for a, b in zip(s[1:], counts)]
        others += m["data"]["others"]
        for w in m["data"]["who"]:
            if w["kind"] == "use":
                uses[w["id"]] = uses.get(w["id"], 0.0) + w["weight"]
            else:
                who.append({"id": f"{w['id']}@{m['label']}", "session": f"{w['id']}@{m.get('machine_pub') or m['label']}", "label": w["label"] or w["id"], "weight": w["weight"]})
    who += [{"id": f"use:{use}", "session": None, "label": label_of(use) if use else None, "weight": w} for use, w in uses.items()]
    share = lambda w: round(w / size * 100, 2) if size else None
    joined = [slots[s] for s in sorted(slots)]
    reading = account.get("reading") or {}
    return {
        "at": now, "used": reading.get("weekly_used_percent"), "ends": reading.get("weekly_resets_at"),
        "begins": begins, "reset": reset, "began_with": reading.get("weekly_fell_to") or 0 if reset else 0,
        "line": line(points, joined, size=size, now=now),
        "slot": USAGE_SLOT_S, "slots": [[start, share(weight)] for start, weight, *_ in joined], "uncounted": sum(s[3] for s in joined),
        "who": [{**{k: v for k, v in w.items() if k != "weight"}, "used": share(w["weight"])} for w in sorted(who, key=lambda w: -w["weight"]) if w["weight"] > 0],
        "others": share(others) if others else 0,
    }
