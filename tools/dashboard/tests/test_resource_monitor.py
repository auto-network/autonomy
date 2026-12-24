"""Tests for the session resource metrics collector (resource_monitor)."""

import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from tools.dashboard.resource_monitor import (
    ResourceMonitor,
    _CgroupReader,
    _SessionState,
    _du_bytes,
    _parse_docker_size,
    _proc_tree_sample,
    _run_dir_for,
)


# ── unit helpers ────────────────────────────────────────────────


def test_parse_docker_size():
    assert _parse_docker_size("12.3MB (virtual 4.5GB)") == 12_300_000
    assert _parse_docker_size("0B (virtual 1.2GB)") == 0
    assert _parse_docker_size("456kB") == 456_000
    assert _parse_docker_size("1.5GiB") == int(1.5 * 2**30)
    assert _parse_docker_size("garbage") is None


def test_du_bytes_counts_tree(tmp_path):
    (tmp_path / "a").write_bytes(b"x" * 10_000)
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b").write_bytes(b"y" * 20_000)
    total = _du_bytes(tmp_path)
    # st_blocks rounds up to block granularity — at least the data, and
    # not wildly more (two files < 64KiB apparent).
    assert total >= 30_000
    assert total < 200_000


def test_du_bytes_missing_path(tmp_path):
    assert _du_bytes(tmp_path / "nope") == 0


def test_run_dir_for():
    row = {"resolution_dir":
           "/x/data/agent-runs/auto-1-999/sessions/autonomy/uuid-1"}
    assert _run_dir_for(row) == Path("/x/data/agent-runs/auto-1-999")
    assert _run_dir_for({"jsonl_path": "/home/j/.claude/p/s.jsonl"}) is None
    assert _run_dir_for({}) is None


def test_proc_tree_sample_self():
    """Sampling our own process works and returns sane numbers."""
    cpu_ns, rss = _proc_tree_sample(os.getpid())
    assert cpu_ns > 0
    assert rss > 1024 * 1024  # a python process holds > 1MiB


def test_proc_tree_sample_gone_pid():
    cpu_ns, rss = _proc_tree_sample(2**22 + 12345)
    assert (cpu_ns, rss) == (0, 0)


# ── cgroup reader against a fake tree ───────────────────────────


CID = "abc123def456"


def _make_v2_tree(root: Path, scope: str) -> Path:
    d = root / scope
    d.mkdir(parents=True)
    (d / "cpu.stat").write_text(
        "usage_usec 5000000\nuser_usec 3000000\nsystem_usec 2000000\n")
    (d / "memory.current").write_text("104857600\n")
    (d / "memory.stat").write_text("anon 90000000\ninactive_file 4857600\n")
    return d


def test_cgroup_v2_systemd(tmp_path, monkeypatch):
    _make_v2_tree(tmp_path, f"system.slice/docker-{CID}.scope")
    monkeypatch.setattr(_CgroupReader, "ROOT", tmp_path)
    reader = _CgroupReader.probe(CID)
    assert reader is not None
    assert reader.backend == "v2-systemd"
    assert reader.read_cpu_ns() == 5_000_000_000
    assert reader.read_mem_bytes() == 104_857_600 - 4_857_600


def test_cgroup_v2_cgroupfs(tmp_path, monkeypatch):
    _make_v2_tree(tmp_path, f"docker/{CID}")
    monkeypatch.setattr(_CgroupReader, "ROOT", tmp_path)
    reader = _CgroupReader.probe(CID)
    assert reader is not None
    assert reader.backend == "v2-cgroupfs"


def test_cgroup_v1(tmp_path, monkeypatch):
    cpu = tmp_path / f"cpu,cpuacct/docker/{CID}"
    cpu.mkdir(parents=True)
    (cpu / "cpuacct.usage").write_text("7000000000\n")
    mem = tmp_path / f"memory/docker/{CID}"
    mem.mkdir(parents=True)
    (mem / "memory.usage_in_bytes").write_text("50000000\n")
    (mem / "memory.stat").write_text("total_inactive_file 10000000\n")
    monkeypatch.setattr(_CgroupReader, "ROOT", tmp_path)
    reader = _CgroupReader.probe(CID)
    assert reader is not None
    assert reader.backend == "v1"
    assert reader.read_cpu_ns() == 7_000_000_000
    assert reader.read_mem_bytes() == 40_000_000


def test_cgroup_probe_miss(tmp_path, monkeypatch):
    monkeypatch.setattr(_CgroupReader, "ROOT", tmp_path)
    assert _CgroupReader.probe(CID) is None


# ── tick behavior ───────────────────────────────────────────────


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    """A monitor with worktrees under tmp and DB writes captured."""
    m = ResourceMonitor(cpu_interval=6,
                        worktrees_dir=tmp_path / "worktrees")
    writes: list[tuple] = []
    monkeypatch.setattr(
        "tools.dashboard.resource_monitor.update_disk_usage",
        lambda *a: writes.append(a))
    m._test_writes = writes
    return m


def _host_row(tmp_path, name="auto-t1", entry_count=1, created_at=None):
    run_dir = tmp_path / "agent-runs" / f"{name}-123"
    res_dir = run_dir / "sessions" / "autonomy" / "uuid-1"
    res_dir.mkdir(parents=True, exist_ok=True)
    (res_dir / "log.jsonl").write_bytes(b"z" * 5000)
    return {
        "tmux_name": name,
        "type": "host",
        "resolution_dir": str(res_dir),
        "jsonl_path": str(res_dir / "log.jsonl"),
        "startup_state": None,
        "entry_count": entry_count,
        "created_at": created_at if created_at is not None else time.time(),
    }


def _prime_host_state(m, name):
    """Pre-resolve a session as a host handle on our own pid."""
    s = _SessionState(kind="host", backend="proc", pane_pid=os.getpid())
    m._states[name] = s
    return s


def test_tick_samples_cpu_mem(monitor, tmp_path):
    row = _host_row(tmp_path)
    _prime_host_state(monitor, row["tmux_name"])
    now = time.time()
    monitor._tick([row], now)
    monitor._tick([row], now + 6)
    s = monitor._states[row["tmux_name"]]
    assert s.mem_bytes > 0
    assert s.cpu_pct is not None and s.cpu_pct >= 0
    assert len(s.history) >= 1


def test_disk_staggered_one_per_tick(monitor, tmp_path):
    rows = [_host_row(tmp_path, f"auto-t{i}") for i in range(3)]
    for r in rows:
        _prime_host_state(monitor, r["tmux_name"])
    now = time.time()
    monitor._tick(rows, now)
    assert len(monitor._test_writes) == 1  # one disk measure only
    monitor._tick(rows, now + 6)
    assert len(monitor._test_writes) == 2  # next session's turn
    # measured sessions have all class clocks scheduled into the future
    measured = {w[0] for w in monitor._test_writes}
    for name in measured:
        for due in monitor._states[name].next_disk_at.values():
            assert due > now + 30


def test_disk_measure_components(monitor, tmp_path):
    row = _host_row(tmp_path)
    name = row["tmux_name"]
    state = _prime_host_state(monitor, name)
    wt = tmp_path / "worktrees" / name / "repo"
    wt.mkdir(parents=True)
    (wt / "f").write_bytes(b"w" * 8000)
    disk = monitor._scan_disk(row, state, time.time())
    assert set(disk["components"]) == {"run_dir", "worktrees"}
    assert disk["total"] == sum(disk["components"].values())
    assert disk["total"] >= 13_000
    assert "run_dir" in disk["timings_ms"]


def test_idle_session_stops_scanning(monitor, tmp_path):
    """No new turns since last scan → no disk walk at all."""
    row = _host_row(tmp_path, entry_count=5)
    state = _prime_host_state(monitor, row["tmux_name"])
    now = time.time()
    assert monitor._scan_disk(row, state, now) is not None
    # both class clocks come due again, but entry_count is unchanged
    assert monitor._scan_disk(row, state, now + 10_000) is None
    assert len(monitor._test_writes) == 1
    # a new turn re-enables scanning
    row["entry_count"] = 6
    assert monitor._scan_disk(row, state, now + 20_000) is not None
    assert len(monitor._test_writes) == 2


def test_cadence_by_class_and_age(monitor, tmp_path):
    now = time.time()
    young = _host_row(tmp_path, "auto-young", created_at=now - 60)
    old = _host_row(tmp_path, "auto-old", created_at=now - 7200)
    ys = _prime_host_state(monitor, "auto-young")
    os_ = _prime_host_state(monitor, "auto-old")
    monitor._scan_disk(young, ys, now)
    monitor._scan_disk(old, os_, now)
    # young: fast=60s heavy=300s; old: fast=300s heavy=1800s
    assert ys.next_disk_at["fast"] == pytest.approx(now + 60, abs=1)
    assert ys.next_disk_at["heavy"] == pytest.approx(now + 300, abs=1)
    assert os_.next_disk_at["fast"] == pytest.approx(now + 300, abs=1)
    assert os_.next_disk_at["heavy"] == pytest.approx(now + 1800, abs=1)


def test_partial_scan_merges_components(monitor, tmp_path):
    """A fast-only rescan keeps the last heavy components in the total."""
    row = _host_row(tmp_path, entry_count=1)
    name = row["tmux_name"]
    state = _prime_host_state(monitor, name)
    wt = tmp_path / "worktrees" / name
    wt.mkdir(parents=True)
    (wt / "f").write_bytes(b"w" * 8000)
    now = time.time()
    full = monitor._scan_disk(row, state, now)
    assert set(full["components"]) == {"run_dir", "worktrees"}
    # only fast is due 90s later (young session: fast=60, heavy=300)
    row["entry_count"] = 2
    merged = monitor._scan_disk(row, state, now + 90)
    assert set(merged["components"]) == {"run_dir", "worktrees"}
    assert merged["total"] == sum(merged["components"].values())
    assert state.next_disk_at["heavy"] == pytest.approx(now + 300, abs=1)


def test_force_refresh_bypasses_clocks_and_idle_skip(monitor, tmp_path):
    row = _host_row(tmp_path, entry_count=3)
    state = _prime_host_state(monitor, row["tmux_name"])
    now = time.time()
    monitor._scan_disk(row, state, now)
    # idle + nothing due → a normal scan is a no-op, force still measures
    assert monitor._scan_disk(row, state, now + 1) is None
    disk = monitor._scan_disk(row, state, now + 2, force=True)
    assert disk is not None and "run_dir" in disk["components"]
    assert len(monitor._test_writes) == 2


def test_booting_sessions_not_polled(monitor, tmp_path):
    row = _host_row(tmp_path)
    row["startup_state"] = "launching_container"
    monitor._tick([row], time.time())
    assert row["tmux_name"] not in monitor._states


def test_dead_sessions_dropped_from_poll_set(monitor, tmp_path):
    row = _host_row(tmp_path)
    _prime_host_state(monitor, row["tmux_name"])
    monitor._tick([row], time.time())
    monitor._tick([], time.time() + 6)  # no longer live
    assert monitor._states == {}


def test_finalize_persists_and_stops_tracking(monitor, tmp_path):
    row = _host_row(tmp_path)
    name = row["tmux_name"]
    _prime_host_state(monitor, name)
    monitor._finalize(name, row)
    assert name not in monitor._states
    assert len(monitor._test_writes) == 1
    wname, wbytes, wdetail, wts = monitor._test_writes[0]
    assert wname == name
    assert wbytes > 0
    detail = json.loads(wdetail)
    # final measure never includes container storage — the container is gone
    assert "container_fs" not in detail["components"]
    assert detail["total"] == wbytes


def test_health_reports_costs(monitor, tmp_path):
    row = _host_row(tmp_path)
    _prime_host_state(monitor, row["tmux_name"])
    monitor._tick([row], time.time())
    health = monitor.get_health()
    assert health["tick"]["count"] == 1
    assert health["tick"]["max_ms"] >= 0
    assert health["disk_measure"]["count"] == 1
    assert health["tracked"] == 1
    snap = monitor.snapshot(include_history=True)
    assert row["tmux_name"] in snap["sessions"]
    assert "history" in snap["sessions"][row["tmux_name"]]


def test_unresolved_backoff(monitor, tmp_path, monkeypatch):
    """Resolution failure backs off instead of hammering subprocesses."""
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        raise OSError("no docker, no tmux")

    monkeypatch.setattr(
        "tools.dashboard.resource_monitor.subprocess.run", fake_run)
    row = _host_row(tmp_path)
    now = time.time()
    monitor._tick([row], now)
    n_first = len(calls)
    assert n_first >= 1
    monitor._tick([row], now + 1)  # inside backoff window
    assert len(calls) == n_first
    state = monitor._states[row["tmux_name"]]
    assert state.kind == "unresolved"
    assert state.next_resolve_at > now


# ── snapshot / restore across hot reload ────────────────────────


def test_snapshot_restore_roundtrip(monitor, tmp_path):
    row = _host_row(tmp_path)
    name = row["tmux_name"]
    _prime_host_state(monitor, name)
    now = time.time()
    monitor._tick([row], now)
    monitor._tick([row], now + 6)
    old = monitor._states[name]
    assert len(old.history) >= 1

    state_path = tmp_path / "rm.state"
    monitor.save_state(state_path)

    fresh = ResourceMonitor(cpu_interval=6,
                            worktrees_dir=tmp_path / "worktrees")
    assert fresh.load_state(state_path) is True
    s = fresh._states[name]
    assert s.kind == "unresolved"          # handle re-resolves on next tick
    assert list(s.history) == [tuple(p) for p in old.history]
    assert s.last_cpu_ns == old.last_cpu_ns  # CPU delta spans the reload
    assert s.mem_bytes == old.mem_bytes
    assert s.disk == old.disk
    assert s.next_disk_at == old.next_disk_at
    assert s.disk_entry_count == old.disk_entry_count


def test_restore_drops_stale_sessions(monitor, tmp_path):
    row = _host_row(tmp_path)
    name = row["tmux_name"]
    state = _prime_host_state(monitor, name)
    monitor._tick([row], time.time())
    state.sampled_at = time.time() - 3600  # long-dead process
    state_path = tmp_path / "rm.state"
    monitor.save_state(state_path)
    fresh = ResourceMonitor(cpu_interval=6,
                            worktrees_dir=tmp_path / "worktrees")
    assert fresh.load_state(state_path) is False
    assert fresh._states == {}


def test_restore_missing_or_corrupt(monitor, tmp_path):
    assert monitor.load_state(tmp_path / "nope.state") is False
    bad = tmp_path / "bad.state"
    bad.write_text("{not json")
    assert monitor.load_state(bad) is False
    wrong = tmp_path / "wrong.state"
    wrong.write_text('{"version": 999, "sessions": {}}')
    assert monitor.load_state(wrong) is False


# ── API endpoint ────────────────────────────────────────────────


def test_api_resources_endpoint(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from tools.dashboard import server as srv
    from tools.dashboard import unlock_routes

    # The handler is under test, not the gate: an identity another test on
    # this worker enrolled would otherwise turn the gate on (401).
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: False)

    client = TestClient(srv.app)  # no lifespan — handler needs no startup
    resp = client.get("/api/resources")
    assert resp.status_code == 200
    body = resp.json()
    assert "sessions" in body and "health" in body
    assert "tick" in body["health"]


# ── DB migration + persistence roundtrip ────────────────────────


def test_disk_columns_migration_and_update(tmp_path):
    from tools.dashboard.dao import dashboard_db as db

    db_path = tmp_path / "dash.db"
    old_conn = db._conn
    old_path = db._DB_PATH
    try:
        db._conn = None
        db._DB_PATH = db_path
        db.init_db(db_path)
        conn = db.get_conn()
        conn.execute(
            "INSERT INTO tmux_sessions (tmux_name, type, project, created_at)"
            " VALUES ('auto-x', 'host', 'autonomy', 1.0)")
        conn.commit()
        db.update_disk_usage("auto-x", 12345, '{"total": 12345}', 99.0)
        row = db.get_session("auto-x")
        assert row["disk_bytes"] == 12345
        assert json.loads(row["disk_detail"])["total"] == 12345
        assert row["disk_sampled_at"] == 99.0
    finally:
        if db._conn is not None:
            db._conn.close()
        db._conn = old_conn
        db._DB_PATH = old_path


# ── container storage: fallback + nested Docker (auto-ipq3l) ─────────────

class _Done:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.returncode, self.stderr = stdout, returncode, ""


def _container_state(tmp_path, nested_docker=False):
    return _SessionState(kind="container", backend="v2",
                         upper_dir=tmp_path / "no-such-upper",
                         nested_docker=nested_docker)


def test_missing_upper_dir_falls_back_to_docker_ps_size(monitor, tmp_path,
                                                         monkeypatch):
    """A missing upper dir used to return None before the fallback, so every
    card showed zero container storage."""
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return _Done("auto-c\t2.5GB (virtual 9GB)\n")

    monkeypatch.setattr("tools.dashboard.resource_monitor.subprocess.run",
                        fake_run)
    monkeypatch.setattr(monitor, "_in_background", lambda key, fn: fn())
    got = monitor._container_layer_bytes("auto-c", _container_state(tmp_path))
    assert got is not None and got[:2] == ("container_fs", 2_500_000_000)
    assert calls[0][:3] == ["docker", "ps", "-s"]


def test_privileged_container_reports_nested_docker(monitor, tmp_path,
                                                     monkeypatch):
    execs = []

    def fake_run(cmd, **kw):
        if cmd[:2] == ["docker", "exec"]:
            execs.append(cmd)
            return _Done("1200000\t/var/lib/docker\n")
        return _Done("")

    monkeypatch.setattr("tools.dashboard.resource_monitor.subprocess.run",
                        fake_run)
    monkeypatch.setattr(monitor, "_in_background", lambda key, fn: fn())
    name = "auto-dind"
    state = _container_state(tmp_path, nested_docker=True)
    monitor._states[name] = state
    row = {"tmux_name": name, "entry_count": 1, "created_at": time.time()}
    monitor._scan_disk(row, state, time.time(), force=True)
    assert execs == [["docker", "exec", "-u", "0", name,
                      "du", "-sxk", "/var/lib/docker"]]
    assert state.disk["components"]["nested_docker"] == 1200000 * 1024
    assert state.disk["total"] == sum(state.disk["components"].values())
    # a HEAVY rescan does not drop it while the next measure is in flight
    monkeypatch.setattr(monitor, "_in_background", lambda key, fn: None)
    monitor._scan_disk(row, state, time.time(), force=True)
    assert state.disk["components"]["nested_docker"] == 1200000 * 1024


def test_unprivileged_container_is_not_exec_measured(monitor, tmp_path,
                                                      monkeypatch):
    execs = []
    monkeypatch.setattr(
        "tools.dashboard.resource_monitor.subprocess.run",
        lambda cmd, **kw: execs.append(cmd) or _Done(""))
    monkeypatch.setattr(monitor, "_in_background", lambda key, fn: fn())
    name = "auto-plain"
    state = _container_state(tmp_path)
    monitor._states[name] = state
    row = {"tmux_name": name, "entry_count": 1, "created_at": time.time()}
    monitor._scan_disk(row, state, time.time(), force=True)
    assert not any(c[:2] == ["docker", "exec"] for c in execs)


@pytest.mark.parametrize("host,nested", [
    ({"Privileged": True, "Runtime": "runc"}, True), ({"Privileged": False, "Runtime": "sysbox-runc"}, True),
    ({"Privileged": False, "Runtime": "runc"}, False),
])
def test_resolve_container_without_graphdriver(monitor, tmp_path, monkeypatch, host, nested):
    """Docker's containerd image store reports no GraphDriver; the session
    must still bind to its container cgroup, not fall back to the tmux pane."""
    _make_v2_tree(tmp_path / "cg", f"system.slice/docker-{CID}.scope")
    monkeypatch.setattr(_CgroupReader, "ROOT", tmp_path / "cg")

    class R:
        returncode = 0
        stdout = json.dumps([{"Id": CID, "HostConfig": host}])
        stderr = ""

    monkeypatch.setattr("tools.dashboard.resource_monitor.subprocess.run",
                        lambda cmd, **kw: R())
    state = _SessionState()
    monitor._resolve("auto-x", state)
    assert state.kind == "container"
    assert state.container_id == CID
    assert state.nested_docker is nested
    assert state.upper_dir is None


# ── microvm sessions: one host call per host per tick (auto-bspiu) ──────────
# graph://34c55915-196 §5: the host's GET /api/machine/resources answers
# {sampled_at, vms: {<session>: {vmid, cpu_ns, mem_bytes, disk, disk_sampled_at}}}.

import asyncio  # noqa: E402

from tools.dashboard import remote_api  # noqa: E402

HOST_A, HOST_B = "a1" * 32, "b2" * 32


def _vm_row(name, host, org=None):
    return {"tmux_name": name, "backend": "microvm", "host_machine_pub": host,
            "startup_state": None, "entry_count": 1, "created_at": time.time(),
            "org": org}


def _vm_entry(cpu_ns, mem=512 << 20):
    # §5's disk: the three zvols as components, total their sum.
    return {"vmid": "fcs-1", "cpu_ns": cpu_ns, "mem_bytes": mem,
            "disk": {"components": {"session_disk": 3 << 30, "scratch": 1 << 30,
                                    "root_written": 200 << 20},
                     "total": (4 << 30) + (200 << 20)},
            "disk_sampled_at": 1000.0}


class FakeHosts:
    """remote_api as the collector reaches a host: each call is recorded and
    answered from ``replies[(host, org)]`` or ``replies[host]`` (a dict, an
    exception, or a delay). A row's organization is its ``org`` field; the
    call's target is in the organization of the session it was made for,
    as fleet_machines.session_host_target makes it."""

    def __init__(self, monkeypatch):
        self.calls: list[tuple] = []
        self.orgs: list[str | None] = []
        self.replies: dict[object, object] = {}
        self.target_delay: dict[str, float] = {}
        org_of: dict[str, str | None] = {}

        def session_org(row):
            org_of[row["tmux_name"]] = row.get("org")
            return row.get("org")

        async def host_target(host, session):
            if host in self.target_delay:
                await asyncio.sleep(self.target_delay[host])
            return ("org-target", host, org_of[session])

        async def call_json(target, method, path, body=None, *, query="", timeout=0):
            _, host, org = target
            self.calls.append((host, method, path))
            self.orgs.append(org)
            reply = self.replies.get((host, org), self.replies.get(host))
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, float):
                await asyncio.sleep(reply)
                return 200, {"sampled_at": 1, "vms": {}}, {}
            return 200, reply, {"ok": True}

        monkeypatch.setattr("tools.dashboard.session_presence.session_org", session_org)
        monkeypatch.setattr(remote_api, "host_target", host_target)
        monkeypatch.setattr(remote_api, "call_json", call_json)


@pytest.fixture
def hosts(monkeypatch):
    return FakeHosts(monkeypatch)


def _run_tick(m, rows, now):
    replies = asyncio.run(m._fetch_vm_replies(rows))
    m._tick(rows, now, replies)


def test_a_vm_row_has_a_container_rows_shape(monitor, tmp_path, hosts, monkeypatch):
    """Shape parity against a real container row: the container session is
    resolved by docker inspect, read from a cgroup tree and disk-scanned by
    the container path; the VM row, filled from its host's reply, has the
    same fields with the same types, and the disk fields the card reads."""
    cgroup = _make_v2_tree(tmp_path / "cgroup", f"system.slice/docker-{CID}.scope")
    monkeypatch.setattr(_CgroupReader, "ROOT", tmp_path / "cgroup")
    upper = tmp_path / "upper"
    upper.mkdir()
    (upper / "layer.bin").write_bytes(b"u" * 8192)
    inspect = json.dumps([{"Id": CID, "GraphDriver": {"Data": {"UpperDir": str(upper)}},
                           "HostConfig": {"Privileged": False}}])
    monkeypatch.setattr("tools.dashboard.resource_monitor.subprocess.run",
                        lambda cmd, **kw: _Done(inspect))
    rows = [_host_row(tmp_path, name="auto-c"), _vm_row("auto-v", HOST_A)]
    hosts.replies[HOST_A] = {"sampled_at": 1000.0, "vms": {"auto-v": _vm_entry(10**9)}}
    _run_tick(monitor, rows, 1000.0)
    (cgroup / "cpu.stat").write_text("usage_usec 8000000\n")       # +3 s of CPU
    hosts.replies[HOST_A] = {"sampled_at": 1006.0, "vms": {"auto-v": _vm_entry(4 * 10**9)}}
    _run_tick(monitor, rows, 1006.0)
    snap = monitor.snapshot(include_history=True)["sessions"]
    ct, vm = snap["auto-c"], snap["auto-v"]
    assert (ct["kind"], ct["backend"]) == ("container", "v2-systemd")
    assert "container_fs" in ct["disk"]["components"]
    assert set(vm) == set(ct)
    assert {k: type(v) for k, v in vm.items()} == {k: type(v) for k, v in ct.items()}
    for row in (ct, vm):
        assert isinstance(row["disk"]["components"], dict)
        assert row["disk"]["total"] == sum(row["disk"]["components"].values())
        assert [len(p) for p in row["history"]] == [3]
    assert (vm["kind"], vm["backend"]) == ("vm", "microvm")
    assert vm["cpu_pct"] == ct["cpu_pct"] == 50.0       # 3 s of CPU over 6 s, both paths
    assert vm["mem_bytes"] == 512 << 20 and vm["sampled_at"] == 1006.0
    assert vm["disk"] == _vm_entry(0)["disk"] and vm["disk_sampled_at"] == 1000.0
    assert vm["history"] == [(1006.0, 50.0, 512 << 20)]
    assert all(c[1:] == ("GET", "/api/machine/resources") for c in hosts.calls)


def test_one_host_call_per_host_for_three_sessions(monitor, hosts):
    rows = [_vm_row(f"auto-v{i}", HOST_A) for i in range(3)] + [_vm_row("auto-w", HOST_B)]
    rows.append({**_vm_row("auto-boot", HOST_B), "startup_state": "launching_container"})
    hosts.replies[HOST_A] = {"sampled_at": 1.0, "vms": {
        f"auto-v{i}": _vm_entry(i) for i in range(3)}}
    hosts.replies[HOST_B] = {"sampled_at": 1.0, "vms": {"auto-w": _vm_entry(0)}}
    _run_tick(monitor, rows, 1.0)
    assert sorted(h for h, _, _ in hosts.calls) == [HOST_A, HOST_B]
    assert set(monitor.snapshot()["sessions"]) == {"auto-v0", "auto-v1", "auto-v2", "auto-w"}
    _run_tick(monitor, rows, 7.0)
    assert len(hosts.calls) == 4                  # again one per host


def test_an_unreachable_host_leaves_only_its_sessions_unresolved(monitor, tmp_path,
                                                                 hosts, monkeypatch):
    monkeypatch.setattr("tools.dashboard.resource_monitor._VM_CALL_TIMEOUT_S", 0.2)
    _prime_host_state(monitor, "auto-c")
    rows = [_host_row(tmp_path, name="auto-c"), _vm_row("auto-a", HOST_A),
            _vm_row("auto-b", HOST_B)]
    hosts.replies[HOST_A] = {"sampled_at": 1.0, "vms": {"auto-a": _vm_entry(0)}}
    hosts.replies[HOST_B] = {"sampled_at": 1.0, "vms": {"auto-b": _vm_entry(0)}}
    _run_tick(monitor, rows, 1.0)
    assert set(monitor.snapshot()["sessions"]) == {"auto-c", "auto-a", "auto-b"}
    for failure in (ConnectionError("no route"), 5.0):     # refused, then hangs
        hosts.replies[HOST_A] = {"sampled_at": 7.0, "vms": {"auto-a": _vm_entry(6)}}
        hosts.replies[HOST_B] = failure
        t0 = time.monotonic()
        _run_tick(monitor, rows, 7.0)
        assert time.monotonic() - t0 < 2              # one timeout, not a hang
        snap = monitor.snapshot()
        assert set(snap["sessions"]) == {"auto-c", "auto-a"}
        assert snap["health"]["unresolved"] == ["auto-b"]


def test_a_reply_that_breaks_the_routes_contract_leaves_its_sessions_unresolved_and_is_logged(
        monitor, hosts, caplog):
    """A bad host reply is handled as an unreachable host (S3): its sessions
    unresolved, the others unaffected, and the failure logged at warning,
    not hidden."""
    import logging

    rows = [_vm_row("auto-a", HOST_A), _vm_row("auto-b", HOST_B)]
    hosts.replies[HOST_A] = {"sampled_at": 1.0, "vms": {"auto-a": _vm_entry(0)}}
    hosts.replies[HOST_B] = {"sampled_at": 1.0, "vms": {"auto-b": {"cpu_ns": 1}}}
    with caplog.at_level(logging.WARNING, logger="tools.dashboard.resource_monitor"):
        _run_tick(monitor, rows, 1.0)
    assert set(monitor.snapshot()["sessions"]) == {"auto-a"}
    assert "broke its contract" in caplog.text and HOST_B[:12] in caplog.text


def test_a_microvm_session_without_a_host_is_unresolved_not_measured_here(
        monitor, hosts, monkeypatch):
    """A microvm placement naming no host is not resolved as a local
    container or pane (no docker inspect), and no host is called."""
    monkeypatch.setattr("tools.dashboard.resource_monitor.subprocess.run",
                        lambda *a, **k: pytest.fail("measured as a local session"))
    rows = [_vm_row("auto-v", None)]
    _run_tick(monitor, rows, 1.0)
    assert hosts.calls == [] and "auto-v" not in monitor.snapshot()["sessions"]


def test_refresh_of_a_vm_session_asks_its_host(monitor, hosts, monkeypatch):
    row = _vm_row("auto-v", HOST_A)
    monkeypatch.setattr("tools.dashboard.dao.dashboard_db.get_session", lambda n: row)
    monkeypatch.setattr(
        "tools.dashboard.session_lifecycle_worker.derive_lifecycle_state",
        lambda r: "RUNNING")
    hosts.replies[HOST_A] = {"sampled_at": 5.0, "vms": {"auto-v": _vm_entry(0)}}
    disk = asyncio.run(monitor.refresh_disk("auto-v"))
    assert hosts.calls == [(HOST_A, "GET", "/api/machine/resources")]
    assert disk == _vm_entry(0)["disk"]
    assert monitor._test_writes == []             # nothing measured locally
    hosts.replies[HOST_A] = ConnectionError("down")
    assert asyncio.run(monitor.refresh_disk("auto-v")) is None


def test_a_host_serving_two_organizations_is_called_once_for_each(monitor, hosts):
    """The route answers only its caller's organization's VMs, and a host
    serves several: one call per host per organization, each in that
    organization, and every session gets its own organization's reply."""
    rows = [_vm_row("auto-a1", HOST_A, "acme"), _vm_row("auto-a2", HOST_A, "acme"),
            _vm_row("auto-w1", HOST_A, "widgets"), _vm_row("auto-b1", HOST_B, "acme")]
    hosts.replies[(HOST_A, "acme")] = {"sampled_at": 1.0, "vms": {
        "auto-a1": _vm_entry(0), "auto-a2": _vm_entry(0)}}
    hosts.replies[(HOST_A, "widgets")] = {"sampled_at": 1.0, "vms": {
        "auto-w1": _vm_entry(0, mem=7)}}
    hosts.replies[(HOST_B, "acme")] = {"sampled_at": 1.0, "vms": {"auto-b1": _vm_entry(0)}}
    _run_tick(monitor, rows, 1.0)
    assert sorted(zip((h for h, _, _ in hosts.calls), hosts.orgs)) == sorted(
        [(HOST_A, "acme"), (HOST_A, "widgets"), (HOST_B, "acme")])
    snap = monitor.snapshot()["sessions"]
    assert set(snap) == {"auto-a1", "auto-a2", "auto-w1", "auto-b1"}
    assert snap["auto-w1"]["mem_bytes"] == 7
    # One organization's call failing leaves the other's sessions on that host.
    hosts.replies[(HOST_A, "widgets")] = ConnectionError("refused")
    hosts.replies[(HOST_A, "acme")] = {"sampled_at": 7.0, "vms": {
        "auto-a1": _vm_entry(6), "auto-a2": _vm_entry(6)}}
    _run_tick(monitor, rows, 7.0)
    assert set(monitor.snapshot()["sessions"]) == {"auto-a1", "auto-a2", "auto-b1"}


def test_a_slow_target_resolution_is_inside_the_one_timeout(monitor, hosts, monkeypatch):
    """S3: resolving the host's call target counts against the same one
    timeout per host per tick as the call itself."""
    monkeypatch.setattr("tools.dashboard.resource_monitor._VM_CALL_TIMEOUT_S", 0.2)
    rows = [_vm_row("auto-a", HOST_A), _vm_row("auto-b", HOST_B)]
    hosts.replies[HOST_A] = {"sampled_at": 1.0, "vms": {"auto-a": _vm_entry(0)}}
    hosts.replies[HOST_B] = {"sampled_at": 1.0, "vms": {"auto-b": _vm_entry(0)}}
    hosts.target_delay[HOST_B] = 5.0
    t0 = time.monotonic()
    _run_tick(monitor, rows, 1.0)
    assert time.monotonic() - t0 < 2
    assert set(monitor.snapshot()["sessions"]) == {"auto-a"}
    assert [h for h, _, _ in hosts.calls] == [HOST_A]       # B never got past its target


# ── the memory limit ────────────────────────────────────────────


def _limits(d: Path, *, hits: int, kills: int, limit="2147483648") -> None:
    (d / "memory.max").write_text(f"{limit}\n")
    (d / "memory.swap.current").write_text("1048576\n")
    (d / "memory.events.local").write_text(f"max 9\noom {hits}\noom_kill 0\n")
    (d / "memory.events").write_text(f"max 9\noom {hits}\noom_kill {kills}\n")


@pytest.fixture
def limited(monitor, tmp_path, monkeypatch):
    """A monitor with one container session at a 2 GiB limit, its cgroup dir,
    and what the session was told."""
    d = _make_v2_tree(tmp_path / "cg", f"docker/{CID}")
    _limits(d, hits=0, kills=0)
    state = _SessionState(kind="container", container_id=CID,
                          reader=_CgroupReader("v2-cgroupfs", d, d))
    monitor._states["auto-t1"] = state
    told = []
    monkeypatch.setattr(
        "tools.dashboard.session_notify.deliver_task_notification_sync",
        lambda name, nid, **kw: told.append((name, nid, kw["summary"])) or "accepted")
    monkeypatch.setattr(monitor, "_in_background", lambda key, fn: fn())
    return monitor, d, told


def _sample(m, now):
    m._sample_cpu_mem("auto-t1", m._states["auto-t1"], now)


def test_snapshot_carries_the_limit(limited):
    m, d, _ = limited
    _sample(m, 1000.0)
    assert m.snapshot()["sessions"]["auto-t1"]["mem_limit_bytes"] == 2 << 30
    _limits(d, hits=0, kills=0, limit="max")
    _sample(m, 1006.0)
    assert m.snapshot()["sessions"]["auto-t1"]["mem_limit_bytes"] is None


def test_a_kill_at_the_limit_is_told_once_and_repeats_are_gathered(limited):
    m, d, told = limited
    _sample(m, 1000.0)
    _limits(d, hits=1, kills=1)
    _sample(m, 1006.0)
    _sample(m, 1012.0)
    assert len(told) == 1
    assert "limit of 2 GB" in told[0][2] and "killed 1 process " in told[0][2]
    _limits(d, hits=4, kills=4)
    _sample(m, 1018.0)
    assert len(told) == 1, "within the interval nothing more is said"
    _sample(m, 1400.0)
    assert len(told) == 2 and "killed 3 processes" in told[1][2]


def test_a_nested_containers_own_limit_is_not_the_sessions(limited):
    m, d, told = limited
    _sample(m, 1000.0)
    _limits(d, hits=0, kills=2)
    _sample(m, 1006.0)
    _limits(d, hits=1, kills=3)
    _sample(m, 1012.0)
    assert len(told) == 1 and "killed 1 process " in told[0][2]


def test_kills_from_before_the_first_sample_are_not_news(limited):
    m, d, told = limited
    _limits(d, hits=3, kills=3)
    _sample(m, 1000.0)
    assert told == []


def test_a_container_ended_by_its_limit_says_so_and_is_told_on_return(limited, monkeypatch):
    m, d, told = limited
    _sample(m, 1000.0)
    (d / "cpu.stat").unlink()               # the container is gone
    _sample(m, 1006.0)
    asked = []

    class Events:
        returncode, stdout = 0, "oom <no value>\ndie 137\n"
    monkeypatch.setattr("tools.dashboard.resource_monitor.subprocess.run",
                        lambda cmd, **_kw: asked.append(cmd) or Events)
    assert m.limit_death_reason("auto-t1") == "Ended at its memory limit of 2 GB"
    assert f"container={CID}" in asked[0] and asked[0][asked[0].index("--since") + 1] == "999"
    # It runs again, in a new container.
    d2 = _make_v2_tree(d.parent, "again")
    _limits(d2, hits=0, kills=0)
    m._states["auto-t1"] = _SessionState(
        kind="container", container_id="fff", reader=_CgroupReader("v2-cgroupfs", d2, d2))
    _sample(m, 1100.0)
    assert len(told) == 1 and told[0][2].startswith("This session ended because")


def test_a_container_stopped_otherwise_has_no_limit_reason(limited, monkeypatch):
    m, _d, _ = limited
    _sample(m, 1000.0)

    class Events:
        returncode, stdout = 0, "kill <no value>\ndie 137\n"
    monkeypatch.setattr("tools.dashboard.resource_monitor.subprocess.run",
                        lambda *_a, **_kw: Events)
    assert m.limit_death_reason("auto-t1") is None
    assert m.limit_death_reason("never-seen") is None


def test_limit_state_survives_a_dashboard_restart(limited, tmp_path):
    m, d, _ = limited
    _sample(m, time.time())
    m._limit_deaths["auto-t2"] = 1 << 30
    m.save_state(tmp_path / "snap")
    again = ResourceMonitor(cpu_interval=6, worktrees_dir=tmp_path)
    assert again.load_state(tmp_path / "snap")
    assert again._states["auto-t1"].limit_hits == (0, 0)
    assert again._limit_deaths == {"auto-t2": 1 << 30}


# ── changing it: PUT /api/session/{name}/memory ─────────────────


@pytest.fixture
def memory_api(monkeypatch):
    """The route over a 48 GiB machine and a session using 4 GiB, unlimited."""
    from starlette.testclient import TestClient

    from agents import session_memory
    from tools.dashboard import server as srv
    from tools.dashboard import unlock_routes

    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: False)
    now = {"need_bytes": 4 << 30, "limit_bytes": None}
    done = []
    monkeypatch.setattr(srv.resource_monitor, "memory_now",
                        lambda name: now if name == "auto-t1" else None)
    monkeypatch.setattr(session_memory, "machine_mib", lambda: 48 * 1024)
    monkeypatch.setattr(session_memory, "default_mib", lambda: 24 * 1024)

    def apply(name, mib):
        done.append(("apply", name, mib))
        now["limit_bytes"] = mib << 20
    monkeypatch.setattr(session_memory, "apply", apply)
    monkeypatch.setattr(session_memory, "remember",
                        lambda name, mib: done.append(("remember", name, mib)))
    return TestClient(srv.app), done, monkeypatch


def test_the_limit_is_changed_in_place_and_kept(memory_api):
    client, done, _ = memory_api
    assert client.get("/api/session/auto-t1/memory").json()["limit_mib"] is None
    resp = client.put("/api/session/auto-t1/memory", json={"limit_mib": 8192})
    assert resp.status_code == 200 and resp.json()["limit_mib"] == 8192
    assert done == [("apply", "auto-t1", 8192), ("remember", "auto-t1", 8192)]


@pytest.mark.parametrize("name,mib,status", [
    ("auto-t1", 4200, 409),             # would kill it: 4096 in use
    ("auto-t1", 40 * 1024, 400),        # above the machine's ceiling
    ("auto-t1", 10, 400),
    ("auto-t1", "8192", 400),
    ("auto-gone", 8192, 404),
])
def test_a_limit_that_cannot_be_is_refused_untouched(memory_api, name, mib, status):
    client, done, _ = memory_api
    resp = client.put(f"/api/session/{name}/memory", json={"limit_mib": mib})
    assert resp.status_code == status and resp.json()["error"]
    assert done == []


def test_a_limit_docker_refused_is_not_kept(memory_api):
    from agents import session_memory
    client, done, monkeypatch = memory_api
    monkeypatch.setattr(session_memory, "apply", lambda name, mib: "no such container")
    resp = client.put("/api/session/auto-t1/memory", json={"limit_mib": 8192})
    assert resp.status_code == 502 and done == []


def _as_session(monkeypatch, name):
    """The caller a session's own token makes; the checks stay the real ones."""
    from tools.dashboard import api_auth
    caller = api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.ORG_SESSION, subject=name, org="autonomy")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: caller)


def test_a_session_may_change_no_limit_not_even_its_own(memory_api):
    client, done, monkeypatch = memory_api
    _as_session(monkeypatch, "auto-t1")
    assert client.put("/api/session/auto-t1/memory", json={"limit_mib": 8192}).status_code == 403
    assert client.put("/api/machine/session-memory", json={"limit_mib": 8192}).status_code == 403
    assert done == []


def test_a_session_sees_its_own_limit_and_no_sign_of_another_session(memory_api):
    client, _done, monkeypatch = memory_api
    _as_session(monkeypatch, "auto-t1")
    assert client.get("/api/session/auto-t1/memory").status_code == 200
    _as_session(monkeypatch, "auto-other")
    there, gone = (client.get(f"/api/session/{n}/memory") for n in ("auto-t1", "auto-gone"))
    assert there.status_code == gone.status_code == 404
    assert there.text.replace("auto-t1", "X") == gone.text.replace("auto-gone", "X")


@pytest.mark.asyncio
async def test_a_microvm_session_of_another_is_as_absent_as_any(monkeypatch):
    from starlette.requests import Request

    from tools.dashboard import server as srv
    request = Request({"type": "http", "method": "GET", "headers": [],
                       "path_params": {"tmux_name": "auto-vm"}})
    _as_session(monkeypatch, "auto-other")
    assert (await srv._vm_memory_fixed(request, "host")).status_code == 404
    _as_session(monkeypatch, "auto-vm")
    assert (await srv._vm_memory_fixed(request, "host")).status_code == 409


def test_the_operator_sets_the_machines_default(memory_api):
    from agents import session_memory
    client, done, monkeypatch = memory_api
    monkeypatch.setattr(session_memory, "remember_default",
                        lambda mib: done.append(("default", mib)))
    assert client.put("/api/machine/session-memory", json={"limit_mib": 8192}).status_code == 200
    assert client.put("/api/machine/session-memory",
                      json={"limit_mib": 40 * 1024}).status_code == 400
    assert done == [("default", 8192)]
