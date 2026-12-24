"""When a copy is due, what its container may do, and what becomes of one that
ended without the process that started it."""
import json
import subprocess
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from agents.mount_plan import NodeTopology, NodeVolume
from tools.dashboard.plugins.backup import node_run as nr

NOW = 1_800_000_000.0
DAY = 86400.0
PLACE = {"place": "0" * 32, "source": "/media/ann/T7/Autonomy backups", "label": "T7", "kind": "disk",
         "node": "attic-0a1b2c", "every_s": 86400, "keep": 7, "on": True, "same_disk": False}
TOPOLOGY = NodeTopology(is_host_process=False, volumes=(
    NodeVolume(name="n_data", mount_point="/app/data", host_source=""), NodeVolume(name="n_code", mount_point="/app", host_source=""),
    NodeVolume(name="n_orgs", mount_point="/app/orgs", host_source="")))


def _r(ago, verdict="complete"):
    at = datetime.fromtimestamp(NOW - ago, timezone.utc).isoformat()
    return at, {"verdict": verdict, "started_at": at, "finished_at": at, "origin": "node"}


@pytest.mark.parametrize("runs,due", [
    ([], True), ([_r(DAY - 60)], False), ([_r(DAY)], True), ([_r(9 * DAY)], True),
    ([_r(600, "failed"), _r(2 * DAY)], False), ([_r(3601, "failed"), _r(2 * DAY)], True),
    ([_r(3601, "failed"), _r(3 * 3600)], False),
    ([_r(-9 * DAY)], True),                                  # the clock had been ahead: that run counts for nothing
])
def test_it_goes_by_the_age_of_the_last_good_copy(runs, due):
    assert nr.is_due(PLACE, runs, NOW) is due
    assert not nr.is_due({**PLACE, "on": False}, runs, NOW) and not nr.is_due(None, runs, NOW)


def test_the_container_sees_the_data_the_place_and_nothing_else():
    argv = nr.node_argv(["run"], PLACE["source"], topology=TOPOLOGY, image="i", detached=True, started="t")
    assert argv[argv.index("--network") + 1] == "none" and argv[argv.index("--cap-drop") + 1] == "ALL"
    assert "no-new-privileges" in argv and "--privileged" not in argv and "docker.sock" not in " ".join(argv)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert mounts == ["type=volume,source=n_data,target=/from", f"type=bind,source={PLACE['source']},target=/to",
                      "type=volume,source=n_orgs,target=/from-orgs,readonly", "type=volume,source=n_code,target=/app,readonly"]
    assert argv[argv.index("--memory") + 1] == argv[argv.index("--memory-swap") + 1] == "1g" and "--pids-limit" in argv and "--cpu-shares" in argv
    assert "-v" not in argv                                  # it would make a folder that isn't there
    look = nr.node_argv(["disks"], "/", topology=TOPOLOGY, image="i", look_only=True)
    assert "type=bind,source=/,target=/to,readonly" in look


@pytest.fixture
def docker(monkeypatch):
    """Docker with at most one container of ours, and the rows it leads to."""
    d = SimpleNamespace(there=None, log="", calls=[], rows={}, refuse="")

    def run(argv, **_kw):
        d.calls.append(argv[1])
        out, code, err = "", 0, ""
        if argv[1] == "inspect":
            code, out = (1, "") if d.there is None else (0, ("true" if d.there else "false") + (f" {d.started}" if "Labels" in argv[3] else ""))
        elif argv[1] == "logs":
            out = d.log
        elif argv[1] == "rm":
            assert "v" in argv[2]                            # else a nameless volume stays, one a day
            d.there = None
        elif argv[1] == "run":
            if d.refuse:
                code, err = 125, d.refuse
            else:
                d.there, d.started = True, next(a for a in argv if a.startswith(nr.STARTED))[len(nr.STARTED) + 1:]
        return subprocess.CompletedProcess(argv, code, out, err)
    monkeypatch.setattr(nr.subprocess, "run", run)
    monkeypatch.setattr(nr, "node_argv", lambda verb, source, **k: ["docker", "run", f"{nr.STARTED}={k.get('started', '')}"])
    monkeypatch.setattr(nr.time, "sleep", lambda _s: setattr(d, "there", False))
    from tools.dashboard import unfinished_setup
    monkeypatch.setattr(unfinished_setup, "unfinished", lambda: False)
    monkeypatch.setattr(nr, "_place", lambda: PLACE)
    monkeypatch.setattr(nr, "record", lambda started, ended, place: d.rows.__setitem__(started.isoformat(), ended))
    monkeypatch.setattr(nr, "_step", None)
    return d


def test_one_process_starts_it_and_another_reads_how_it_ended(docker):
    assert nr.start(PLACE, NOW) and nr._step == "copy"
    docker.log = '{"step": "copy"}\n{"step": "check"}\n'
    assert nr.collect(wait=False) == "running" and nr._step == "check"
    nr._step = None                                          # the app was updated: another process
    docker.log += json.dumps({"ok": True, "bytes": 5}) + "\n"
    assert nr.collect() == "done" and list(docker.rows.values()) == [{"ok": True, "bytes": 5}]
    assert docker.there is None and nr.collect() == "none"


def test_one_that_died_with_the_computer_is_a_failed_run_and_blocks_nothing(docker):
    nr.start(PLACE, NOW)
    docker.there = False
    assert nr.start(PLACE, NOW + 7200)
    assert [r["why"] for r in docker.rows.values()] == ["stopped"]


def test_a_second_start_while_one_runs_does_nothing(docker):
    nr.start(PLACE, NOW)
    assert nr.start(PLACE, NOW) is False and docker.calls.count("run") == 1


def test_a_disk_that_is_not_connected(docker):
    docker.refuse = "invalid mount config for type \"bind\": bind source path does not exist: /media/x"
    assert nr.start(PLACE, NOW) is False
    assert [r["why"] for r in docker.rows.values()] == ["no-place"]


def test_never_set_up_docker_is_not_even_asked(docker, monkeypatch):
    monkeypatch.setattr(nr, "_place", lambda: None)
    monkeypatch.setattr(nr, "_runs", lambda: [])
    nr.tick(NOW)
    assert docker.calls == []


def test_nothing_is_copied_before_the_set_up_is_finished_and_that_is_no_failure(docker, monkeypatch):
    from tools.dashboard import unfinished_setup
    from tools.dashboard.plugins.backup import state
    monkeypatch.setattr(nr, "_runs", lambda: [])
    monkeypatch.setattr(unfinished_setup, "unfinished", lambda: True)
    nr.tick(NOW)
    assert nr.start(PLACE, NOW) is False                     # nor by the button
    assert "run" not in docker.calls and docker.rows == {} and nr._step is None and state.judge([], [], NOW) is None
    monkeypatch.setattr(unfinished_setup, "unfinished", lambda: False)
    nr.tick(NOW + 60)
    assert docker.calls.count("run") == 1 and docker.there


def test_a_reason_stays_a_reason_on_the_way_to_the_page(monkeypatch):
    monkeypatch.setattr(nr, "call", lambda *a, **k: {"ok": False, "why": "inside"})
    with pytest.raises(nr.CantUse, match="inside"):
        nr.choose("own", "/var/lib/docker/volumes/x/_data/y")
    assert "inside" in nr.SAID


def test_only_places_that_took_a_test_write_are_offered_other_disks_first(monkeypatch):
    monkeypatch.setenv("AUTONOMY_HOST_HOME", "/home/ann")
    disks = [{"path": "/mnt/T7", "same_disk": False}, {"path": "/mnt/locked", "same_disk": False}, {"path": "/mnt/c", "same_disk": True}]
    monkeypatch.setattr(nr, "_place", lambda: PLACE)
    monkeypatch.setattr(nr, "_runs", lambda: [])

    def call(verb, source, look_only=False, timeout=60, under=""):
        if verb[0] in ("disks", "size"):
            assert look_only
            return {"ok": True, "disks": disks, "taken": 100 * GB}
        assert verb == ["try", "--node", PLACE["node"]]
        return {"ok": source != "/mnt/locked", "free": 900 * GB, "total": 1000 * GB, "mine": 0, "why": "not-writable"}
    monkeypatch.setattr(nr, "call", call)
    assert [(p["id"], p["path"], p["same_disk"], p["keeps"]) for p in nr.places()] == [
        ("/mnt/T7", "/mnt/T7/Autonomy backups", False, 7),
        ("/mnt/c", "/mnt/c/Autonomy backups", True, 7), ("home", "/home/ann/Autonomy backups", True, 7)]


def test_on_windows_its_drives_have_their_names_and_linux_no_more_room_than_c(monkeypatch):
    from tools.graph import settings_ops
    monkeypatch.setenv("AUTONOMY_HOST_HOME", "/home/ann")
    monkeypatch.setattr(nr, "_place", lambda: None)
    monkeypatch.setattr(nr, "_runs", lambda: [])
    monkeypatch.setattr(nr, "_node_name", lambda: PLACE["node"])
    rows = []
    monkeypatch.setattr(settings_ops, "upsert_by_key", lambda set_id, rev, key, row, *, org: rows.append(row))
    asked = {}

    def call(verb, source, look_only=False, timeout=60, under=""):
        asked[verb[0], source] = under
        return {"ok": True, "taken": GB, "place": "0" * 32, "free": 60 * GB, "total": 107 * GB, "mine": 0, "same_disk": source != "/mnt/d", "disks": [
            {"path": "/mnt/c", "same_disk": True, "drive": "C:"}, {"path": "/mnt/d", "same_disk": False, "drive": "D:"}]}
    monkeypatch.setattr(nr, "call", call)
    assert [(p["name"], p["path"]) for p in nr.places()] == [
        ("D:", "D:\\Autonomy backups"), ("C:", "C:\\Autonomy backups"), ("Your home folder", "/home/ann/Autonomy backups")]
    assert asked["try", "/home/ann"] == "/mnt/c" and asked["try", "/mnt/d"] == asked["try", "/mnt/c"] == ""
    assert nr.choose("home")["under"] == "/mnt/c" and "under" not in nr.choose("/mnt/d")
    assert nr._shown_on("D:", rows[-1]["source"]) == "D:\\Autonomy backups"
    argv = nr.node_argv(["run"], "/home/ann/x", topology=TOPOLOGY, image="i", under="/mnt/c")
    assert "type=bind,source=/mnt/c,target=/under,readonly" in argv
    from tools.dashboard.plugins.backup.entrypoints.schemas import BackupPlaceV1
    for row in rows:
        BackupPlaceV1.validate(row)


def test_linux_under_windows_whose_drive_cannot_be_asked(monkeypatch):
    """It would say a terabyte that isn't there: no number then, and the others first."""
    monkeypatch.setenv("AUTONOMY_HOST_HOME", "/home/ann")
    monkeypatch.setattr(nr, "_place", lambda: PLACE)
    monkeypatch.setattr(nr, "_runs", lambda: [])
    for drives in ([], [{"path": "/mnt/c", "same_disk": True, "drive": "C:"}]):
        disks = [{"path": "/mnt/d", "same_disk": False, "drive": "D:"}, *drives]
        monkeypatch.setattr(nr, "call", lambda verb, source, look_only=False, timeout=60, under="": {
            "ok": not under and source != "/mnt/c", "disks": disks, "taken": GB, "free": 1000 * GB, "total": 1007 * GB, "mine": 0, "wsl": True})
        assert [(p["id"], p["free"], p["keeps"]) for p in nr.places()] == [("/mnt/d", 1000 * GB, 7), ("home", None, None)]


@pytest.mark.parametrize("name,path,shown", [
    ("D:", "/mnt/d", "D:\\"), ("D:", "/mnt/d/a b/c", "D:\\a b\\c"), ("data", "/data/x", "/data/x"),
    ("d", "/mnt/d/x", "/mnt/d/x"), ("T7", "/host_mnt/Volumes/T7", "/Volumes/T7")])
def test_a_path_as_the_person_knows_it(name, path, shown):
    assert nr._shown_on(name, path) == shown


GB = 2 ** 30


@pytest.mark.parametrize("same,free,total,mine,taken,keeps", [
    (True, 133, 885, 0, 131, 0),                             # it would fit once, and leave the computer without room
    (False, 1450, 1450, 0, 131, 7),
    (True, 100, 200, 0, 20, 3),                              # 20 stay free, and one more has to fit beside those kept
    (False, 3, 4, 0, 1, 1), (False, 2, 4, 0, 1, 0),          # a stick
    (True, 20, 885, 700, 100, 5),                            # chosen again: its own copies count as room
])
def test_as_many_as_there_is_room_for(same, free, total, mine, taken, keeps):
    assert nr.room_for({"free": free * GB, "total": total * GB, "mine": mine * GB, "same_disk": same}, taken * GB) == keeps


def test_a_place_without_room_is_refused_and_one_with_little_keeps_fewer(monkeypatch):
    from tools.graph import settings_ops
    rows, free = [], [15]
    monkeypatch.setattr(nr, "_place", lambda: None)
    monkeypatch.setattr(nr, "_runs", lambda: [])
    monkeypatch.setattr(nr, "_node_name", lambda: PLACE["node"])
    monkeypatch.setattr(settings_ops, "upsert_by_key", lambda set_id, rev, key, row, *, org: rows.append(row))
    monkeypatch.setattr(nr, "call", lambda verb, source, look_only=False, timeout=60, under="": {"ok": True, "taken": 10 * GB} if verb == ["size"] else
                        {"ok": True, "place": "0" * 32, "free": free[0] * GB, "total": 100 * GB, "mine": 0, "same_disk": True})
    with pytest.raises(nr.CantUse, match="full"):
        nr.choose("own", "/srv/x")
    free[0] = 55
    assert nr.choose("own", "/srv/x")["keep"] == 3 and len(rows) == 1 and rows[0]["same_disk"] is True


@pytest.mark.parametrize("folder", ["", "relative", "/a/../../etc", "/with,comma"])
def test_a_folder_that_cannot_be_meant(monkeypatch, folder):
    monkeypatch.setattr(nr, "call", lambda *a, **k: pytest.fail("Docker was asked"))
    with pytest.raises(nr.CantUse):
        nr.choose("own", folder)


@pytest.mark.parametrize("path,method", [("node", "GET"), ("node/places", "GET"), ("node/place", "POST"), ("node/run", "POST"), ("away", "POST")])
def test_only_the_owner_of_the_computer(monkeypatch, path, method):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard.plugins.backup.entrypoints import api
    monkeypatch.setattr(api, "principal_from_request", lambda _r: SimpleNamespace(global_authority=False))
    client = TestClient(Starlette(routes=api.routes))
    assert client.request(method, f"/api/backup/{path}", json={} if method == "POST" else None).status_code == 403


@pytest.fixture
def rows(monkeypatch):
    """backup.run rows as the store keeps them."""
    from tools.graph import settings_ops
    kept = {}
    monkeypatch.setattr(settings_ops, "upsert_by_key", lambda set_id, rev, key, row, *, org: kept.__setitem__(key, row))
    monkeypatch.setattr(settings_ops, "read_set", lambda set_id, *, org, peers: SimpleNamespace(
        members=[SimpleNamespace(key=k, payload=p) for k, p in kept.items()]))
    monkeypatch.setattr(settings_ops, "read_set_key", lambda set_id, key, *, org, peers: {"id": key} if key in kept else None)
    monkeypatch.setattr(settings_ops, "remove_setting", lambda key, *, org: kept.pop(key))
    monkeypatch.setattr(nr, "_tracker_on", lambda: False)
    monkeypatch.setattr(nr, "_place", lambda: PLACE)
    monkeypatch.setattr(nr, "restore_lines", lambda: ("", ""))
    return kept


def test_the_last_good_copy_is_never_forgotten(rows):
    """A place that is gone is tried each hour, for weeks."""
    from tools.dashboard.plugins.backup import state
    at = lambda h: datetime.fromtimestamp(NOW + h * 3600, timezone.utc)
    good = nr.record(at(0), {"ok": True, "bytes": 5}, PLACE)
    for hour in range(1, 71):
        nr.record(at(hour), {"ok": False, "why": "no-place"}, PLACE)
    assert good in rows and len(rows) == 61
    assert state.judge(list(rows.items()), [], NOW + 70 * 3600)["good_at"] > 0
    shown = nr.view()["backups"]
    assert [b["ok"] for b in shown] == [False, True]         # that it fails, and what there is


def test_the_page_lists_the_copies_that_are_there(rows):
    """Somebody who taps often sees no copy that has gone meanwhile."""
    for second in range(6):
        nr.record(datetime.fromtimestamp(NOW + second * 60, timezone.utc), {"ok": True, "bytes": 5 + second, "kept": min(3, second + 1)}, PLACE)
    assert [b["bytes"] for b in nr.view()["backups"]] == [10, 9, 8]
    nr.record(datetime.fromtimestamp(NOW + 999, timezone.utc), {"ok": False, "why": "full"}, PLACE)
    assert [b["ok"] for b in nr.view()["backups"]] == [False, True, True, True]
    from tools.dashboard.plugins.backup.entrypoints.schemas import BackupRunV1
    for row in rows.values():
        BackupRunV1.validate(row)


def test_room_is_counted_by_the_copy_once_there_is_one(rows, monkeypatch):
    mb = 2 ** 20
    monkeypatch.setattr(nr, "call", lambda *a, **k: {"ok": True, "taken": 900 * mb})
    assert nr._taken() == 900 * mb
    nr.record(datetime.fromtimestamp(NOW, timezone.utc), {"ok": True, "bytes": 260 * mb, "kept": 1}, PLACE)
    assert nr._taken() == 325 * mb
    stick = {"free": 1900 * mb, "total": 1900 * mb, "mine": 0, "same_disk": False}
    assert nr.room_for(stick, nr._taken()) == 4              # one more has to fit beside those kept
    assert nr.room_for({**stick, "free": 1100 * mb, "total": 1100 * mb}, nr._taken()) == 2


@pytest.mark.parametrize("digest,tag,has,link", [
    (False, "v1.2.0", "quickstart.sh --source", False), (True, "v1.2.0", "deploy/releases/v1.2.0.env --restore", False),
    (True, "", "<address of the newest release's .env file> --restore", True)])
def test_the_way_back_is_the_one_this_computer_was_installed_with(monkeypatch, digest, tag, has, link):
    from tools.dashboard import software_release
    monkeypatch.setattr(software_release, "from_a_release", lambda _root: digest)
    monkeypatch.setattr(software_release, "installed_tag", lambda _root: tag)
    line, releases = nr.restore_lines()
    assert has in line and bool(releases) is link and "\n" in line


def test_a_place_chosen_just_before_the_app_was_updated(docker, monkeypatch):
    """The old process stored the place and ended: the new one makes the first copy."""
    monkeypatch.setattr(nr, "_runs", lambda: [])
    nr.tick(NOW)
    assert docker.there and docker.calls.count("run") == 1
    nr._step = None                                          # and once more, while it runs
    nr.tick(NOW + 60)
    assert docker.calls.count("run") == 1 and nr._step == "copy" and docker.rows == {}
