"""The librarians' figures on the Tokens page."""
from tools.dashboard.plugins.librarians import days

DAY = 86400
MIDNIGHT = 1_798_416_000                    # 28 December 2026, 00:00 UTC


def test_each_computers_day_counts_for_the_readers_day_that_shares_most_of_it():
    rows = {"2026-12-28:SJC:secrets": {"found": 3, "right": 2, "wrong": 1, "runs": 9}, "2026-12-28:Home:secrets": {"found": 1},
            "2026-12-27:SJC:secrets": {"found": 5}, "2026-12-01:SJC:secrets": {"found": 9}, "2026-12-28:SJC:links": {"wrong": 4}}
    five_behind = [MIDNIGHT - DAY + 5 * 3600, MIDNIGHT + 5 * 3600, MIDNIGHT + DAY + 5 * 3600]
    got = days.results(rows, five_behind)
    assert got["librarian.secrets"] == [{"found": 5, "right": 0, "wrong": 0}, {"found": 4, "right": 2, "wrong": 1}]
    assert got["librarian.links"][1] == {"found": 0, "right": 0, "wrong": 4} and len(got) == 2
    assert days.results({}, five_behind) == {}
