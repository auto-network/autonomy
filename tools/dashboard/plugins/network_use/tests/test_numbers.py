"""Hours become days and sentences without inventing a zero; certificates are
counted the way the authority counts them."""
from __future__ import annotations

from datetime import datetime, timezone

from tools.dashboard.plugins.network_use import numbers

DAY, HOUR = numbers.DAY_S, numbers.HOUR_S


def at(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp())


NOW = at("2027-01-09T10:20:00")


def row(when: str, relay: str = "one", **values) -> dict:
    names = ("orgs_registered people_today people_new_today people_peak orgs_today machines_today orgs_peak machines_peak links_opened "
             "pages_opened bytes_link bytes_page bytes_machine refused_full refused_mailbox "
             "orgs_new mailbox_shared disk_used_pct minutes_up").split()
    return {"hour": at(when), "relay": relay, **dict.fromkeys(names, 0), **values}


def told(*rows, now=NOW, joined=()):
    return numbers.summary({"now": now, "rows": list(rows), "joined": [
        {"day": at(day), "people": people, "orgs": 9} for day, people in joined]})


def test_a_day_takes_the_most_connected_and_adds_what_happened():
    use = told(row("2027-01-09T01:00", people_today=3, people_new_today=1, orgs_today=4, bytes_link=5, links_opened=1),
               row("2027-01-09T10:00", people_today=12, people_new_today=5, orgs_today=20,
                   bytes_page=7, people_peak=8),
               row("2027-01-09T10:00", "two", people_today=2, orgs_today=2, people_peak=1, refused_full=3))
    assert [use[k] for k in ("people_today", "new_today", "orgs_today", "connected_now")] == [14, 5, 8, 9]
    [day] = use["days"]
    assert (day["bytes"], day["links"], day["turned_away"]) == (12, 1, 3)
    assert use["turned_away_week"] == 3


def test_a_day_without_a_row_is_nothing_but_only_after_counting_began():
    use = told(row("2027-01-06T01:00", people_today=2), row("2027-01-08T01:00", people_today=1))
    assert [d["people"] for d in use["days"]] == [2, 0, 1, 0]
    assert use["people_today"] == 0 and use["counted_since"] == at("2027-01-06")
    assert use["connected_now"] is None         # this hour isn't written yet
    assert use["new_week_before"] is None       # that week wasn't counted whole


def test_nothing_counted_yet():
    use = told()
    assert use["days"] == [] and use["counted_since"] is None and use["room"]["disk_pct"] == 0


def test_since_january_and_the_week_before():
    # Whoever registered before the counting began isn't in it (the 15th).
    use = told(row("2026-12-20T00:00"), joined=[
        ("2026-12-15", 500), ("2026-12-20", 100), ("2026-12-28", 7), ("2027-01-01", 2),
        ("2027-01-02", 3), ("2027-01-03", 4), ("2027-01-09", 5)])
    assert (use["new_since"], use["new_since_then"]) == (at("2027-01-01"), 14)
    assert (use["new_week"], use["new_week_before"]) == (9, 12)


def test_the_question_reaches_back_far_enough_and_never_further_than_answered():
    assert numbers.since(NOW) == at("2026-12-11")
    assert numbers.since(at("2027-03-01T00:00")) == at("2027-01-01")
    for now in (NOW, at("2027-03-01T00:00"), at("2027-12-31T23:59")):
        assert 1 <= numbers.hours_to_ask(now) <= numbers.MAX_HOURS
        assert now // HOUR * HOUR - (numbers.hours_to_ask(now) - 1) * HOUR == numbers.since(now)


def test_the_start_that_is_said_is_the_start_that_was_counted():
    late = at("2027-06-15T12:00")
    use = told(row("2027-06-10T00:00"), now=late, joined=[("2027-06-10", 2)])
    assert (use["new_since"], use["new_since_then"]) == (at("2027-06-10"), 2)


def test_room_is_the_newest_reading():
    use = told(row("2027-01-08T00:00", disk_used_pct=90),
               row("2027-01-09T10:00", disk_used_pct=40, mailbox_shared=3 * 1024 ** 3))
    assert use["room"] == {"disk_pct": 40, "mailbox_pct": 75}


def test_certificates_count_new_names_only_and_renewals_are_free():
    def one(name, days):
        return {"names": [f"*.{name}", name], "at": NOW - days * DAY}

    issued = [one("a", 1), one("b", 6), one("c", 8), one("d", 60), one("d", 1),
              {"names": ["a", "*.a", "a"], "at": NOW}]
    count = numbers.certificates(issued, NOW, addresses_new=5, complete=True)
    assert (count["used"], count["free"], count["waiting_at_most"]) == (2, 48, 3)
    many = [one(str(i), 1) for i in range(60)]
    assert numbers.certificates(many, NOW, addresses_new=3, complete=True)["free"] == 0
    assert numbers.certificates(many, NOW, addresses_new=3, complete=True)["waiting_at_most"] == 0
    # Half a record gives no number of people.
    assert numbers.certificates(issued, NOW, addresses_new=5, complete=False)["waiting_at_most"] is None
    assert numbers.certificates(issued, NOW, addresses_new=None, complete=True)["waiting_at_most"] is None
