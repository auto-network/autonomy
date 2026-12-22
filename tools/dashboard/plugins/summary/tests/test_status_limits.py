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


def test_daily_caps_trip_once_and_count_before_the_run():
    led = Ledger()
    lim = led.limits()
    for i in range(sl.PER_PROJECT_PER_DAY):
        d = lim.decide_and_reserve("o", "p", f"f{i}")
        assert d.run, d.reason
        led.now += sl.FLOOR_S                     # never finished: still counted
    d = lim.decide_and_reserve("o", "p", "f-next")
    assert not d.run and d.report == f"{sl.PER_PROJECT_PER_DAY} runs today for this project"
    led.now += sl.FLOOR_S
    d2 = lim.decide_and_reserve("o", "p", "f-next2")
    assert not d2.run and d2.report == ""          # reported once a day


def test_org_cap_across_projects():
    led = Ledger()
    lim = led.limits()
    for i in range(sl.PER_ORG_PER_DAY):
        assert lim.decide_and_reserve("o", f"p{i}", "f").run
    d = lim.decide_and_reserve("o", "another", "f")
    assert not d.run and "runs today for all projects" in d.report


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
