"""From the registry's hourly totals to what the page says.

``tools/network/registry/totals.py`` says what each number means. Here the
hours become days (UTC), and nothing is shown for a day before the counting
began or when the registry didn't answer: that would read as nobody.
"""
from __future__ import annotations

from datetime import datetime, timezone

HOUR_S = 3600
DAY_S = 86_400
#: The registry's own bound on one question (totals.MAX_HOURS).
MAX_HOURS = 24 * 92
DAYS_SHOWN = 30
#: totals.SHARED_BUNDLES_LOW is three quarters of this.
MAILBOX_BYTES = 4 * 1024 ** 3
#: Let's Encrypt's limit for one registered domain in seven days, as read on
#: 2026-12-23. It can be raised on request; this is then the number to change.
CERTIFICATES_A_WEEK = 50
#: Said only from here on; below it nobody needs to act.
ROOM_LOW_PCT = 67


def since(now: int) -> int:
    """The first day asked for: 1 January, or as far back as the page needs,
    or as far as the registry answers."""
    today = now // DAY_S * DAY_S
    year = datetime.fromtimestamp(now, timezone.utc).year
    january = int(datetime(year, 1, 1, tzinfo=timezone.utc).timestamp())
    return max(min(january, today - (DAYS_SHOWN - 1) * DAY_S), today - 91 * DAY_S)


def hours_to_ask(now: int) -> int:
    return min(MAX_HOURS, (now // HOUR_S * HOUR_S - since(now)) // HOUR_S + 1)


def by_day(rows: list[dict], today: int, joined: list[dict] = ()) -> list[dict]:
    """One entry a day from the first counted one to *today*."""
    days: dict[int, dict] = {}
    connected: dict[tuple[int, str], dict] = {}
    for row in rows:
        day = row["hour"] // DAY_S * DAY_S
        entry = days.setdefault(day, {"day": day, "people": 0, "new": 0, "orgs": 0,
                                      "joined": 0, "links": 0, "pages": 0, "bytes": 0, "turned_away": 0})
        entry["links"] += row["links_opened"]
        entry["pages"] += row["pages_opened"]
        entry["bytes"] += row["bytes_link"] + row["bytes_page"] + row["bytes_machine"]
        entry["turned_away"] += row["refused_full"] + row["refused_mailbox"]
        most = connected.setdefault((day, row["relay"]), {"people": 0, "new": 0, "orgs": 0})
        most["people"] = max(most["people"], row["people_today"])
        most["new"] = max(most["new"], row["people_new_today"])
        # Everybody has an area of their own; that one isn't an organization here.
        most["orgs"] = max(most["orgs"], row["orgs_today"] - row["people_today"])
    for (day, _relay), most in connected.items():
        for name, value in most.items():
            days[day][name] += value
    if not days:
        return []
    nothing = dict.fromkeys(next(iter(days.values())), 0)
    people = {row["day"]: row["people"] for row in joined}
    return [{**days.get(day, {**nothing, "day": day}), "joined": people.get(day, 0)}
            for day in range(min(days), today + 1, DAY_S)]


def summary(answer: dict) -> dict:
    now = int(answer["now"])
    today = now // DAY_S * DAY_S
    rows = answer["rows"]
    days = by_day(rows, today, answer["joined"])
    january = int(datetime(datetime.fromtimestamp(now, timezone.utc).year, 1, 1,
                           tzinfo=timezone.utc).timestamp())
    this_hour = [row for row in rows if row["hour"] == now // HOUR_S * HOUR_S]
    newest = [row for row in rows if row["hour"] == max(r["hour"] for r in rows)] if rows else []

    def joined(first: int, last: int) -> int:
        return sum(d["joined"] for d in days if first <= d["day"] <= last)

    first = days[0]["day"] if days else None
    week = 6 * DAY_S
    return {
        "today": today,
        "counted_since": first,
        "people_today": days[-1]["people"] if days else 0,
        "new_today": days[-1]["new"] if days else 0,
        "orgs_today": days[-1]["orgs"] if days else 0,
        # The start is said beside it: 1 January, or the first counted day.
        "new_since": max(january, since(now), first or 0),
        "new_since_then": joined(max(january, since(now)), today),
        "connected_now": sum(row["people_peak"] for row in this_hour) if this_hour else None,
        "new_week": joined(today - week, today),
        # Only when all of that week was counted.
        "new_week_before": joined(today - week - 7 * DAY_S, today - 7 * DAY_S)
        if first is not None and first <= today - week - 7 * DAY_S else None,
        "turned_away_week": sum(d["turned_away"] for d in days if d["day"] >= today - week),
        "days": [d for d in days if d["day"] > today - DAYS_SHOWN * DAY_S],
        "room": {
            "disk_pct": max((row["disk_used_pct"] for row in newest), default=0),
            "mailbox_pct": round(100 * max((row["mailbox_shared"] for row in newest), default=0)
                                 / MAILBOX_BYTES),
        },
    }


def certificates(issued: list[dict], now: int, *, addresses_new: int | None,
                 complete: bool) -> dict:
    """How many of the week's new certificates are left. Let's Encrypt allows
    so many for one registered domain in seven days; a certificate for the same
    names as an earlier one is a renewal and doesn't count.

    *issued*: ``{"names": [...], "at": seconds}``. Who has an address since
    this week and isn't among the new certificates may be waiting for one: at
    most so many, because some have switched their computer off."""
    limit, week_ago = CERTIFICATES_A_WEEK, now - 7 * DAY_S
    first: dict[tuple, int] = {}
    for one in issued:
        names = tuple(sorted(set(one["names"])))
        first[names] = min(first.get(names, one["at"]), one["at"])
    used = sum(1 for at in first.values() if at > week_ago)
    return {"limit": limit, "used": used, "free": max(0, limit - used), "complete": complete,
            "waiting_at_most": None if addresses_new is None or not complete
            else max(0, addresses_new - used)}
