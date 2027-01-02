"""The hourly record of a machine's free disk, and when it counts as low."""

import logging
from collections import namedtuple
from types import SimpleNamespace

import pytest

from tools.dashboard import machine_disk as md

GIB = 1024 ** 3
DAY = 86400.0
NOW = 1_798_000_000.0                       # 2026-12-23
ME, OTHER = "a" * 64, "b" * 64
Disk = namedtuple("Disk", "total used free")


def _row(days_ago, free_gib, *, total_gib=1000, low=False):
    return {"free_bytes": int(free_gib * GIB), "total_bytes": total_gib * GIB,
            "measured_at": NOW - days_ago * DAY, "low": low}


@pytest.fixture
def store(monkeypatch):
    """The personal store's rows, and the disks this machine has."""
    from tools.dashboard import tokens_rollup
    from tools.graph import ops, settings_ops

    s = SimpleNamespace(rows={}, disks={"/": 60})
    monkeypatch.setattr(tokens_rollup, "machine_identity", lambda: ME)
    monkeypatch.setattr(ops, "upsert_by_key",
                        lambda set_id, rev, key, payload, *, org: s.rows.__setitem__(key, payload))
    monkeypatch.setattr(settings_ops, "read_set", lambda set_id, *, org, peers: SimpleNamespace(
        members=[SimpleNamespace(id=k, key=k, payload=v) for k, v in s.rows.items()]))
    monkeypatch.setattr(settings_ops, "remove_setting", lambda id_, *, org: s.rows.pop(id_))
    monkeypatch.setattr(md, "measure", lambda: (s.disks["/"] * GIB, 1000 * GIB))
    return s


def test_the_fuller_of_the_two_disks_counts(monkeypatch):
    disks = {"/data": Disk(1000 * GIB, 0, 500 * GIB), "/": Disk(200 * GIB, 0, 20 * GIB)}
    monkeypatch.setattr(md.shutil, "disk_usage", disks.__getitem__)
    assert md.measure(("/data", "/")) == (20 * GIB, 200 * GIB)
    disks["/data"] = Disk(1000 * GIB, 0, 65 * GIB)
    assert md.measure(("/data", "/")) == (65 * GIB, 1000 * GIB)
    assert md.measure(("/data", "/"), for_pressure=True) == (20 * GIB, 200 * GIB)


def test_the_pace_is_that_of_the_last_two_weeks():
    left = lambda free, *rows: md.days_left(free * GIB, 1000 * GIB, NOW, list(rows))
    assert left(60, _row(7, 110)) == pytest.approx(60 / (50 / 7))
    assert left(60, _row(20, 900), _row(10, 160), _row(4, 70)) == pytest.approx(6.0)
    assert left(60, _row(2.9, 110)) is None             # not measured for long enough
    assert left(60, _row(7, 50)) is None                # it isn't filling
    assert left(60, _row(7, 110, total_gib=500)) is None    # another disk
    assert left(60) is None


@pytest.mark.parametrize("free,total,left,was,low", [
    (99, 1000, None, False, True),          # under a tenth
    (101, 1000, 2, False, False),
    (99, 900, None, False, False),          # under 100 GB, but not filling
    (99, 900, 29, False, True),
    (90, 250, None, False, False),          # a laptop with a small disk, at rest
    (119, 1000, None, True, True),          # the margin: 12%
    (121, 1000, None, True, False),
    (119, 900, 40, True, True),             # the margin: 120 GB and 45 days
    (119, 900, 50, True, False),
    (31, 250, None, True, False),           # and a small disk gets out again
])
def test_when_it_is_low_and_when_no_longer(free, total, left, was, low):
    assert md.is_low(free * GIB, total * GIB, left, was) is low


def test_one_row_a_day_holds_the_newest_value(store):
    md.record(NOW)
    store.disks["/"] = 58
    md.record(NOW + 3600)
    assert list(store.rows) == [f"2026-12-23:{ME}"]
    assert store.rows[f"2026-12-23:{ME}"] == {
        "free_bytes": 58 * GIB, "total_bytes": 1000 * GIB, "measured_at": NOW + 3600, "low": True}


def test_another_machines_rows_are_not_its_own(store):
    store.rows[f"2026-12-16:{OTHER}"] = _row(7, 990, low=True)
    store.disks["/"] = 115
    assert md.record(NOW)["low"] is False


def test_the_margin_uses_the_machines_own_last_answer(store):
    store.rows[f"2026-12-22:{ME}"] = _row(1, 90, low=True)
    store.disks["/"] = 115
    assert md.record(NOW)["low"] is True
    store.disks["/"] = 125
    assert md.record(NOW + 3600)["low"] is False


def test_a_machine_removes_only_its_own_old_rows(store):
    store.rows[f"2026-10-01:{ME}"] = _row(83, 500)
    store.rows[f"2026-10-01:{OTHER}"] = _row(83, 500)
    store.rows[f"2026-12-01:{ME}"] = _row(22, 500)
    md.record(NOW)
    assert sorted(store.rows) == sorted([
        f"2026-10-01:{OTHER}", f"2026-12-01:{ME}", f"2026-12-23:{ME}"])


def test_a_clock_a_year_ahead_harms_no_other_machine_and_leaves_nothing(store):
    others = {f"2026-12-{d}:{OTHER}": _row(23 - d, 500) for d in (20, 21, 22, 23)}
    store.rows.update(others)
    md.record(NOW + 365 * DAY)
    assert others.items() <= store.rows.items()
    md.record(NOW)                          # the clock is right again
    assert store.rows.keys() == others.keys() | {f"2026-12-23:{ME}"}


def test_a_clock_hours_ahead_on_the_same_day_costs_no_value(store):
    """Today's row is updated in place: it is both the one from the future and
    the one just written."""
    md.record(NOW + 3 * 3600)
    store.disks["/"] = 58
    md.record(NOW)
    assert store.rows[f"2026-12-23:{ME}"]["free_bytes"] == 58 * GIB
    assert store.rows[f"2026-12-23:{ME}"]["measured_at"] == NOW


def test_a_machine_without_an_id_records_nothing(store, monkeypatch):
    from tools.dashboard import tokens_rollup
    monkeypatch.setattr(tokens_rollup, "machine_identity", lambda: None)
    assert md.record(NOW) is None and store.rows == {}


def test_a_full_disk_is_one_quiet_line_and_stops_nothing(monkeypatch, caplog):
    def full():
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(md, "record", full)
    monkeypatch.setattr(md, "_last_failure", None)
    with caplog.at_level(logging.INFO):
        md.tick(), md.tick(), md.tick()
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    monkeypatch.setattr(md, "record", lambda: None)
    md.tick()
    monkeypatch.setattr(md, "record", full)
    md.tick()
    assert len(caplog.records) == 2


def test_the_rows_shape_is_the_registered_one():
    from tools.graph.schemas.registry import SchemaValidationError, validate_payload
    validate_payload(md.SET_ID, md.SCHEMA_REVISION, _row(0, 60))
    with pytest.raises(SchemaValidationError):
        validate_payload(md.SET_ID, md.SCHEMA_REVISION, {"free_bytes": 1})


def test_pressure_sends_the_five_largest_writers_to_the_configured_session(tmp_path, monkeypatch):
    pressure = md.DiskPressure(tmp_path / "cgroup")
    services = pressure.root / "system.slice"
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    sent = []
    monkeypatch.setattr("tools.data_paths.DATA_ROOT", data)
    recipient = None
    monkeypatch.setattr(md, "_warning_session", lambda: recipient)
    monkeypatch.setattr(md, "_writer_names", lambda: {})
    monkeypatch.setattr(
        "tools.dashboard.session_notify.deliver_task_notification_sync",
        lambda target, notice, **message: sent.append((target, message)) or "accepted",
    )
    free = 70
    monkeypatch.setattr(md, "measure", lambda **_: (free * GIB, 900 * GIB))

    paths = [services / f"worker-{i}.service" / "io.stat" for i in range(1, 7)]
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_text("8:0 rbytes=100 wbytes=0 rios=1 wios=0\n")
    pressure.tick()
    assert not sent

    for offset, path in enumerate(paths, 1):
        path.write_text(f"8:0 rbytes=200 wbytes={offset * GIB} rios=2 wios={offset}\n")
    free = 60
    pressure.tick()
    assert not sent
    recipient = "auto-example"
    pressure.tick()
    md.DiskPressure(pressure.root).tick()  # The dashboard may restart during the same incident.
    assert len(sent) == 1
    target, message = sent[0]
    assert target == "auto-example"
    assert "60 GB" in message["summary"]
    assert message["body"].splitlines()[2:] == [
        f"- worker-{i}.service wrote {i}.00 GB." for i in range(6, 1, -1)
    ]

    free = 65
    pressure.tick()
    free = 59
    pressure.tick()
    assert len(sent) == 2


def test_small_disk_uses_a_tenth_of_capacity(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    monkeypatch.setattr("tools.data_paths.DATA_ROOT", data)
    monkeypatch.setattr(md, "_warning_session", lambda: "auto-example")
    sent = []
    monkeypatch.setattr("tools.dashboard.session_notify.deliver_task_notification_sync",
                        lambda *args, **kwargs: sent.append(kwargs) or "accepted")
    pressure = md.DiskPressure(tmp_path / "cgroup")
    free = 7
    monkeypatch.setattr(md, "measure", lambda **_: (free * GIB, 60 * GIB))
    pressure.tick()
    assert not sent
    free = 6
    pressure.tick()
    assert len(sent) == 1


def test_cgroup_write_measurement_counts_stacked_devices_once(tmp_path):
    block = tmp_path / "block"
    slaves = block / "253:0" / "slaves"
    slaves.mkdir(parents=True)
    partition = block / "disk" / "p3"
    partition.mkdir(parents=True)
    (partition / "dev").write_text("259:3\n")
    (partition / "partition").write_text("3\n")
    (partition.parent / "dev").write_text("259:0\n")
    (slaves / "p3").symlink_to(partition)
    root = tmp_path / "cgroup"
    group = root / "docker" / "writer"
    group.mkdir(parents=True)
    (group / "io.stat").write_text(
        f"253:0 rbytes=0 wbytes={2 * GIB} rios=0 wios=1\n"
        f"259:0 rbytes=0 wbytes={2 * GIB} rios=0 wios=1\n"
        f"8:0 rbytes=0 wbytes={GIB} rios=0 wios=1\n"
    )
    assert md._cgroup_writes(root, block) == {"writer": 3 * GIB}


# ── the line on the front page ──────────────────────────────────


@pytest.fixture
def fleet(store, monkeypatch):
    from tools.dashboard import session_presence
    monkeypatch.setattr(session_presence, "_active_roster", lambda: {"pub-a": ME, "pub-b": OTHER})
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {ME: "Workshop", OTHER: "Attic"})

    def put(machine, days_ago, free_gib, **kw):
        store.rows[f"{days_ago}:{machine}"] = _row(days_ago, free_gib, **kw)
    return put


@pytest.mark.parametrize("rows,text,tight", [
    ([(0, 60)], "Workshop has 60 GB left on its disk", False),
    ([(7, 107), (0, 60)], "Workshop has 60 GB left on its disk, about 9 days at this pace", False),
    ([(10, 91), (0, 90)], "Workshop has 90 GB left on its disk", False),
    ([(10, 130), (0, 90)], "Workshop has 90 GB left on its disk, about 3 weeks at this pace", False),
    ([(5, 65), (0, 15)], "Workshop has 15 GB left on its disk, about 2 days at this pace", True),
    ([(4, 64), (0, 16)], "Workshop has 16 GB left on its disk, about 1 day at this pace", True),
    ([(4, 64), (0, 4)], "Workshop has 4 GB left on its disk, less than a day at this pace", True),
    ([(0, 0.4)], "Workshop has less than 1 GB left on its disk", True),
    ([(5 / 24, 60)], "Workshop had 60 GB left on its disk 5 hours ago and hasn\u2019t answered since", False),
    ([(3, 60)], "Workshop had 60 GB left on its disk 3 days ago and hasn\u2019t answered since", False),
])
def test_the_words(fleet, rows, text, tight):
    for days_ago, free in rows:
        fleet(ME, days_ago, free, low=True)
    assert md.warning(NOW) == {"text": text, "tight": tight}


def test_nothing_is_said_without_need(fleet, store):
    assert md.warning(NOW) is None
    fleet(ME, 0, 500)
    fleet(ME, 5, 60, low=True)              # it was low, and has room again
    fleet(OTHER, 20, 60, low=True)          # off for weeks
    fleet("c" * 64, 0, 10, low=True)        # no longer one of their machines
    fleet(ME, -300, 1, low=True)            # written by a clock that was ahead
    assert md.warning(NOW) is None


def test_of_several_machines_the_one_that_fills_first(fleet):
    fleet(ME, 0, 30, low=True)              # less room, but it isn't known to fill
    fleet(OTHER, 5, 110, low=True)
    fleet(OTHER, 0, 80, low=True)
    assert md.warning(NOW)["text"].startswith("Attic has 80 GB left on its disk, about 13 days")


def test_a_single_machine_without_a_name(fleet, monkeypatch):
    from tools.dashboard import session_presence
    monkeypatch.setattr(session_presence, "_active_roster", lambda: None)
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {})
    fleet(ME, 0, 60, low=True)
    assert md.warning(NOW)["text"] == "This machine has 60 GB left on its disk"
