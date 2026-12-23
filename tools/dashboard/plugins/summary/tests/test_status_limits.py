from tools.dashboard.plugins.summary import status_limits as sl


class Ledger:
    def __init__(self, on=True):
        self.rows, self.on, self.now, self.broken = {}, on, 1_766_000_000.0, False

    def limits(self):
        def load(org):
            if self.broken:
                raise OSError("database is locked")
            return {k[1]: dict(v) for k, v in self.rows.items() if k[0] == org}

        def save(org, project, rec):
            if self.broken:
                raise OSError("disk full")
            self.rows[(org, project)] = dict(rec)
        return sl.StatusLimits(load=load, save=save, enabled=lambda: self.on, clock=lambda: self.now)


def test_switch_change_and_floor():
    led = Ledger(on=False)
    lim = led.limits()
    assert lim.decide_and_reserve("o", "p", "f1").reason == "switched off"
    led.on = True
    assert lim.decide_and_reserve("o", "p", "f1").run
    lim.finished("o", "p", ok=True)
    assert lim.decide_and_reserve("o", "p", "f1").reason == "no change since the last status"
    assert "15 minutes" in lim.decide_and_reserve("o", "p", "f2").reason
    led.now += sl.FLOOR_S
    assert lim.decide_and_reserve("o", "p", "f2").run


def ran(led, lim, n, every=None, asked=False):
    """*n* runs of one project, each as soon as it may; the times between them."""
    gaps, last = [], None
    for _ in range(n):
        while not lim.decide_and_reserve("o", "p", f"f{led.now}", asked=asked).run:      # never finished: still counted
            led.now += every or 60
        gaps.append(led.now - last if last else 0)
        last = led.now
    return gaps[1:]


def test_it_slows_down_and_never_goes_dark():
    led = Ledger()
    gaps = ran(led, led.limits(), 60)                            # changes all the time, for two days
    assert gaps[:7] == [15 * 60] * 7 and gaps[7:15] == [30 * 60] * 8      # the ninth after 30 minutes
    assert gaps[15] == 60 * 60 and max(gaps) == 60 * 60                    # the seventeenth after 60, and never longer
    d = led.limits().decide_and_reserve("o", "p", "next")
    assert d.reason == "less than 60 minutes since the last run" and d.until == led.now + 60 * 60 and not d.report


def test_nothing_jumps_at_midnight():
    led = Ledger()
    led.now = 1_766_016_000.0 - 2 * 3600                         # 22:00 UTC
    lim = led.limits()
    ran(led, lim, 8)                                             # the eighth at 23:45
    midnight = 1_766_016_000.0
    assert sl._day(midnight) != sl._day(midnight - 1) and led.now == midnight - 15 * 60
    led.now = midnight + 14 * 60
    assert "30 minutes" in lim.decide_and_reserve("o", "p", "f-a").reason
    led.now = midnight + 15 * 60
    assert lim.decide_and_reserve("o", "p", "f-b").run


def test_a_quiet_day_makes_it_quick_again():
    led = Ledger()
    lim = led.limits()
    ran(led, lim, 20)
    led.now += sl.DAY_S
    assert ran(led, lim, 3) == [15 * 60] * 2


def test_the_hard_stop_trips_once_and_ends_by_itself():
    led = Ledger()
    lim = led.limits()
    first = led.now
    assert set(ran(led, lim, sl.PER_PROJECT_PER_DAY, asked=True)) == {15 * 60}          # the operator's own: 15 minutes, always
    led.now += sl.FLOOR_S
    d = lim.decide_and_reserve("o", "p", "f-next", asked=True)
    assert not d.run and d.report == "40 runs in 24 hours for this project" and d.until == first + sl.DAY_S
    assert lim.decide_and_reserve("o", "p", "f-next2", asked=True).report == ""          # reported once a day
    led.now = d.until
    assert lim.decide_and_reserve("o", "p", "f-next3", asked=True).run
    assert sl.RUNS_KEPT > sl.PER_PROJECT_PER_DAY


def test_org_cap_across_projects():
    led = Ledger()
    lim = led.limits()
    for i in range(sl.PER_ORG_PER_DAY):
        assert lim.decide_and_reserve("o", f"p{i}", "f").run
    d = lim.decide_and_reserve("o", "another", "f")
    assert not d.run and d.report == "400 runs in 24 hours for all projects"


def test_three_failures_stop_the_project():
    led = Ledger()
    lim = led.limits()
    for i in range(3):
        assert lim.decide_and_reserve("o", "p", f"f{i}").run
        rec = lim.finished("o", "p", ok=False, reason="no status posted")
        led.now += sl.FLOOR_S
    assert rec["stopped"]["reason"] == "3 failed runs in a row"
    assert lim.decide_and_reserve("o", "p", "f9").reason.startswith("stopped")
    lim.reset("o", "p")
    assert lim.decide_and_reserve("o", "p", "f9").run


def test_fails_closed_when_the_count_cannot_be_read_or_written():
    led = Ledger()
    lim = led.limits()
    led.broken = True
    d = lim.decide_and_reserve("o", "p", "f")
    assert not d.run and "could not be read" in d.reason


def test_a_success_adopts_the_fingerprint_a_failure_does_not():
    led = Ledger()
    lim = led.limits()
    lim.decide_and_reserve("o", "p", "f1")
    lim.finished("o", "p", ok=False)
    led.now += sl.FLOOR_S
    assert lim.decide_and_reserve("o", "p", "f1").run      # the failed run's input is retried
