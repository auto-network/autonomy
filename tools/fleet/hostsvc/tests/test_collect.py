"""Cruft collectors: a written rule and a tier each, safe ones on their own,
nothing taken that a VM or a build depends on (auto-tvqio)."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess

import pytest

from tools.fleet.hostsvc import collect, golden_refresh

A = "a0" * 32
GIB = 1024 ** 3
BUILDER = "session-builder-c1825492a12a"


class CollectLife:
    """zfs and docker as the collectors see them; destroys recorded."""

    def __init__(self):
        # name under data/fc/golden -> (creation, clones, used)
        self.goldens = {
            "session-builder-0ld000000001": (100, "", 26 * GIB),
            "session-builder-0ld000000002": (200, f"data/fc/session/run/fcs-9/build", 26 * GIB),
            BUILDER: (300, "", 26 * GIB),
            "node-docker-c7377c6a1dbf5": (150, "", 36 * GIB),
            "node-2026.10.02-9fe288e2": (90, "data/fc/vm/vm1", GIB),
            f"{A}/widgets-000000000001": (110, "", 3 * GIB),
            f"{A}/widgets-000000000002": (210, "data/fc/session/run/fcs-1/root", 3 * GIB),
            f"{A}/widgets-000000000003": (310, "", 3 * GIB),
            f"{A}/retired-000000000001": (120, "", 2 * GIB),
            "widgets": (50, "", 2 * GIB),
        }
        self.other = {"data/fc/guest/g-0000000000000001": 64 << 20,
                      "data/fc/guest/g-current000000000": 64 << 20,
                      "data/fc/platform/p-oldcommit0001": 512 << 20,
                      "data/fc/platform/p-running000001": 512 << 20,
                      "data/fc/session/disk/kept-disk": GIB}
        self.calls = []

    def run(self, argv, check=True):
        self.calls.append(argv)
        out, rc = "", 0
        if argv[:2] == ["zfs", "list"] and "snapshot" in argv:
            out = "".join(f"data/fc/golden/{n}@base\t{c}\t{cl or '-'}\n"
                          for n, (c, cl, _u) in self.goldens.items())
        elif argv[:2] == ["zfs", "list"]:
            rows = {f"data/fc/golden/{n}": u for n, (_c, _cl, u) in self.goldens.items()}
            rows.update(self.other)
            out = "".join(f"{n}\t{u}\n" for n, u in rows.items())
        elif argv[:2] == ["zfs", "destroy"]:
            name = argv[-1][len("data/fc/golden/"):]
            self.goldens.pop(name, None)
            self.other.pop(argv[-1], None)
        elif "docker" in argv:
            out = ("Total:\t2GB\n" if "builder" in argv else "Total reclaimed space: 1.5GB\n") \
                if "prune" in argv else ""
        elif "du" in argv:
            out = f"{100 << 20}\t{argv[-1]}\n"
        return subprocess.CompletedProcess(argv, rc, out, "")

    def guest_drive_name(self):
        return "data/fc/guest/g-current000000000"

    def platform_drive_name(self):
        return "data/fc/platform/p-current00000"

    def records(self):
        return [{"disks": {"guest": "data/fc/guest/g-current000000000",
                           "platform": "data/fc/platform/p-running000001"}}]


@pytest.fixture
def host(tmp_path):
    life = CollectLife()
    state = tmp_path / "state"
    sessions = state / "sessions"
    for d in ("session", "ops", "bundle"):
        (sessions / d).mkdir(parents=True)
    (state / "golden.json").write_text(json.dumps({"builder": BUILDER, "base": {"ok": False}}))
    src = tmp_path / "src"
    for c in ("5edf186c8", "b5b2dd8ee"):
        (src / c).mkdir(parents=True)
    marker = tmp_path / "SOURCE"
    marker.write_text("b5b2dd8ee 2026-11-30T08:30:31Z\n")
    now = [1_800_000_000.0]
    reaped = []
    collectors = collect.Collectors(
        life, state_dir=str(state), sessions_dir=str(sessions),
        served=lambda: [A], recipes=lambda genesis: [("widgets", "FROM x")] if genesis == A else [],
        golden_lock=str(tmp_path / "golden.lock"), source_root=str(src), source_marker=str(marker),
        reap=lambda: reaped.append(1) or ["golden-build-x"], clock=lambda: now[0])
    return collectors, life, tmp_path, now


def targets(items, rule):
    return sorted(i["target"] for i in items if i["rule"] == rule)


def test_every_rule_is_written_down_with_a_tier_and_a_cost():
    assert {r.tier for r in collect.RULES} == set(collect.TIERS)
    for rule in collect.RULES:
        assert rule.rule and rule.cost and hasattr(collect.Collectors, f"_plan_{rule.name}")


def test_safe_keeps_the_current_builder_and_every_image_a_vm_or_build_clones(host):
    collectors, _life, _tmp, _now = host
    plan = collectors.plan(("safe",))
    assert targets(plan, "expired_builders") == ["data/fc/golden/session-builder-0ld000000001"]
    assert targets(plan, "expired_workspace_images") == [f"data/fc/golden/{A}/widgets-000000000001"]
    assert targets(plan, "unused_drives") == ["data/fc/guest/g-0000000000000001",
                                              "data/fc/platform/p-oldcommit0001"]
    assert {i["tier"] for i in plan} == {"safe"}
    assert not [i for i in plan if "node-" in str(i["target"]) or "retired" in str(i["target"])]


def test_no_prune_runs_by_itself_and_none_touches_volumes(host):
    """What the timer, a start and a golden refresh collect is the safe tier;
    a machine's Docker is also its owner's own."""
    collectors, life, _tmp, _now = host
    collectors.run(("safe",))
    assert not [call for call in life.calls if "prune" in call]
    asked = [i["action"][1] for i in collectors.plan(collect.TIERS) if i["kind"] == "docker"]
    assert asked and not [argv for argv in asked if "volume" in argv]


def test_without_a_known_builder_no_builder_is_expired(host):
    collectors, _life, tmp, _now = host
    (tmp / "state" / "golden.json").write_text("{}")
    assert targets(collectors.plan(("safe",)), "expired_builders") == []


def test_the_builder_of_the_last_successful_base_is_current_when_none_is_recorded(host):
    collectors, _life, tmp, _now = host
    (tmp / "state" / "golden.json").write_text(json.dumps({"base": {"ok": True, "builder": BUILDER}}))
    assert targets(collectors.plan(("safe",)), "expired_builders") == [
        "data/fc/golden/session-builder-0ld000000001"]


def test_a_safe_run_collects_and_records_what_it_freed_per_rule(host):
    collectors, life, tmp, now = host
    sessions = tmp / "state" / "sessions"
    dead = sessions / "session" / "auto-dead.json"
    dead.write_text(json.dumps({"stopped": {"kept": "data/fc/session/disk/gone"}}))
    kept = sessions / "session" / "auto-kept.json"
    kept.write_text(json.dumps({"stopped": {"kept": "data/fc/session/disk/kept-disk"}}))
    live = sessions / "session" / "auto-live.json"
    live.write_text(json.dumps({"grant": {}}))
    old_op = sessions / "ops" / "old.json"
    old_op.write_text(json.dumps({"at": now[0] - 25 * 3600}))
    new_op = sessions / "ops" / "new.json"
    new_op.write_text(json.dumps({"at": now[0] - 3600}))
    part = sessions / "bundle" / "auto-x.op.abc.part"
    part.write_bytes(b"x" * 10)
    os.utime(part, (now[0] - 7 * 3600, now[0] - 7 * 3600))
    fresh = sessions / "bundle" / "auto-y.op.abc.part"
    fresh.write_bytes(b"y")
    os.utime(fresh, (now[0] - 60, now[0] - 60))

    record = collectors.run(("safe",), trigger="start")
    assert record["errors"] == [] and record["skipped"] == []
    assert record["freed"]["expired_builders"] == 26 * GIB
    assert record["freed"]["expired_workspace_images"] == 3 * GIB
    assert not [call for call in life.calls if "docker" in call and "ls" not in call]
    assert "session-builder-0ld000000001" not in life.goldens and BUILDER in life.goldens
    assert ["zfs", "destroy", "-r", "data/fc/golden/session-builder-0ld000000002"] not in life.calls
    assert not dead.exists() and kept.exists() and live.exists()
    assert not old_op.exists() and new_op.exists()
    assert not part.exists() and fresh.exists()
    assert any(argv[-1].endswith("/src/5edf186c8") and "rm" in argv for argv in life.calls)
    assert not any(argv[-1].endswith("/src/b5b2dd8ee") for argv in life.calls)
    runs = json.loads((tmp / "state" / "collect.json").read_text())["runs"]
    assert [r["trigger"] for r in runs] == ["start"]


def test_images_wait_while_a_build_holds_the_golden_lock(host):
    collectors, life, tmp, _now = host
    with open(tmp / "golden.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        record = collectors.run(("safe",))
    assert {s["rule"] for s in record["skipped"]} == {"expired_builders", "expired_workspace_images"}
    assert "session-builder-0ld000000001" in life.goldens
    assert "unused_drives" in record["freed"]


def test_standard_takes_unclone_test_node_images_and_workspaces_no_longer_served(host):
    collectors, _life, _tmp, _now = host
    plan = collectors.plan(("standard",))
    assert {i["tier"] for i in plan} == {"standard"}
    assert targets(plan, "unused_node_images") == ["data/fc/golden/node-docker-c7377c6a1dbf5"]
    assert targets(plan, "unused_workspace_images") == [
        f"data/fc/golden/{A}/retired-000000000001", "data/fc/golden/widgets"]


def test_standard_names_no_organizations_image_unused_when_none_reads_as_served(host):
    collectors, _life, _tmp, _now = host
    collectors.served = lambda: []
    assert targets(collectors.plan(("standard",)), "unused_workspace_images") == [
        "data/fc/golden/widgets"]


def test_a_failing_collector_is_recorded_and_the_others_still_run(host, monkeypatch):
    collectors, life, _tmp, _now = host

    def broken(snaps, used):
        raise OSError("no such directory")
    monkeypatch.setattr(collectors, "_plan_old_source_trees", broken)
    record = collectors.run(("safe",))
    assert record["errors"] == [{"rule": "old_source_trees", "detail": "plan failed: no such directory"}]
    assert record["freed"]["expired_builders"] == 26 * GIB


def test_a_refresh_runs_its_after_step_when_it_fails(tmp_path):
    ran = []

    class Life:
        run = staticmethod(lambda argv, check=True: subprocess.CompletedProcess(argv, 0, "", ""))

    refresh = golden_refresh.GoldenRefresh(
        Life(), state_dir=str(tmp_path), recipes=lambda g: [],
        run_base=lambda: {"ok": False, "error": "the session builder did not build"},
        after=lambda: ran.append(1))
    import tools.fleet.hostsvc.golden_build as gb
    orig = gb.reap_orphans
    gb.reap_orphans = lambda life, say=print: []
    try:
        state = refresh.refresh([A])
    finally:
        gb.reap_orphans = orig
    assert state["phase"] == "failed" and ran == [1]


def test_a_successful_base_records_the_current_builder(tmp_path, monkeypatch):
    import tools.fleet.hostsvc.golden_build as gb

    class Life:
        run = staticmethod(lambda argv, check=True: subprocess.CompletedProcess(argv, 0, "", ""))

        def collect_drives(self):
            return []
    monkeypatch.setattr(gb, "reap_orphans", lambda life, say=print: [])
    refresh = golden_refresh.GoldenRefresh(
        Life(), state_dir=str(tmp_path), recipes=lambda g: [],
        run_base=lambda: {"ok": True, "builder": BUILDER, "layer": "l" * 64})
    assert refresh.refresh([A])["builder"] == BUILDER


def test_aggressive_keeps_the_builders_base_images_and_images_a_container_uses(host, monkeypatch):
    collectors, life, _tmp, _now = host
    listing = ("autonomy-session\taaa\t9.1GB\nautonomy-hostsvc\tbbb\t1.2GB\n"
               "autonomy-hostsvc\tccc\t1.1GB\nautonomy-node\tddd\t2.5GB\n")
    real = life.run

    def run(argv, check=True):
        if argv[-4:-2] == ["image", "ls"] or "ls" in argv and "image" in argv:
            return subprocess.CompletedProcess(argv, 0, listing, "")
        if "ps" in argv:
            return subprocess.CompletedProcess(argv, 0, "bbb\n", "")
        return real(argv, check)
    monkeypatch.setattr(life, "run", run)
    plan = collectors.plan(("aggressive",))
    assert [(i["target"], i["bytes"]) for i in plan] == [
        ("docker image ccc", 1_100_000_000), ("docker image ddd", 2_500_000_000)]


def test_runs_take_turns_and_keep_every_record(host):
    """SJC-4, 2026-11-30: the service's start run and a refresh's run
    overlapped, one record was lost and the other met files the first had
    removed. Runs now hold collect.lock in turn."""
    import threading

    collectors, _life, tmp, _now = host
    with open(tmp / "state" / collect.RUN_LOCK, "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        t = threading.Thread(target=collectors.run, kwargs={"trigger": "golden-refresh"})
        t.start()
        t.join(0.3)
        assert t.is_alive()                     # waits for the run holding the lock
    t.join(5)
    collectors.run(trigger="start")
    runs = json.loads((tmp / "state" / "collect.json").read_text())["runs"]
    assert [r["trigger"] for r in runs] == ["golden-refresh", "start"]
    assert all(r["errors"] == [] for r in runs)


def test_a_file_gone_since_the_plan_is_not_an_error(host, monkeypatch):
    collectors, _life, tmp, now = host
    op = tmp / "state" / "sessions" / "ops" / "old.json"
    op.write_text(json.dumps({"at": now[0] - 25 * 3600}))
    plan = collectors.plan
    monkeypatch.setattr(collectors, "plan", lambda tiers, org=None: [op.unlink(), plan(tiers, org)][1])
    record = collectors.run()
    assert record["errors"] == [] and "dead_records" not in record["freed"]


def test_the_golden_lock_is_taken_read_only(host):
    """SJC-4: the host service container mounts /opt/firecracker read-only;
    opening the lock to append failed and read as a build holding it."""
    collectors, life, tmp, _now = host
    lock = tmp / "golden.lock"
    lock.touch()
    lock.chmod(0o444)
    record = collectors.run()
    assert record["skipped"] == [] and "session-builder-0ld000000001" not in life.goldens


def test_an_organizations_plan_holds_no_other_organizations_images(host):
    collectors, life, _tmp, _now = host
    B = "b1" * 32
    life.goldens[f"{B}/gadgets-000000000001"] = (115, "", GIB)
    life.goldens[f"{B}/gadgets-000000000002"] = (215, "", GIB)
    everything = collectors.plan(("safe", "standard"))
    assert f"data/fc/golden/{B}/gadgets-000000000001" in targets(everything, "expired_workspace_images")
    mine = collectors.plan(("safe", "standard"), A)
    assert not [i for i in mine if B in str(i["target"])]
    assert targets(mine, "expired_builders") == ["data/fc/golden/session-builder-0ld000000001"]
    record = collectors.run(("safe",), trigger="reclaim", org=A)
    assert f"{B}/gadgets-000000000001" in life.goldens and record["org"] == A
