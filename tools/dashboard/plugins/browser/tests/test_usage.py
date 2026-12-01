"""Container usage for the operator's lease list: one docker call, cached,
never on the request path."""

import json
import subprocess
import threading

from tools.dashboard.plugins.browser import containers


def _proc(stdout, rc=0):
    return subprocess.CompletedProcess(["docker"], rc, stdout=stdout, stderr="")


def test_stats_all_is_one_call_without_names(monkeypatch):
    calls = []
    lines = "\n".join(json.dumps(i) for i in (
        {"Name": "brl-a", "CPUPerc": "12.5%", "MemUsage": "300MiB / 2GiB"},
        {"Name": "brl-b", "CPUPerc": "0.00%", "MemUsage": "1.5GiB / 2GiB"},
    )) + "\nnot json\n"

    def docker(*args, **kw):
        calls.append(args)
        return _proc(lines)

    monkeypatch.setattr(containers, "_docker", docker)
    usage = containers.stats_all()
    assert len(calls) == 1 and calls[0][:2] == ("stats", "--no-stream")
    assert "brl-a" not in calls[0]
    assert usage == {"brl-a": {"cpu": 12.5, "mem_mb": 300.0},
                     "brl-b": {"cpu": 0.0, "mem_mb": 1536.0}}


def test_stats_all_survives_docker_down(monkeypatch):
    def docker(*args, **kw):
        raise containers.DockerUnavailable("down")
    monkeypatch.setattr(containers, "_docker", docker)
    assert containers.stats_all() == {}


def test_usage_snapshot_never_waits_and_refreshes_once(monkeypatch):
    monkeypatch.setattr(containers, "_usage_cache",
                        {"at": float("-inf"), "data": {}, "refreshing": False})
    gate, calls = threading.Event(), []

    def slow_stats():
        calls.append(1)
        gate.wait(5)
        return {"brl-a": {"cpu": 1.0, "mem_mb": 2.0}}

    monkeypatch.setattr(containers, "stats_all", slow_stats)
    assert containers.usage_snapshot() == {}      # returns at once, refresh started
    assert containers.usage_snapshot() == {}      # still in flight: no second call
    gate.set()
    for t in threading.enumerate():
        if t.name == "browser-usage":
            t.join(5)
    assert calls == [1]
    assert containers.usage_snapshot() == {"brl-a": {"cpu": 1.0, "mem_mb": 2.0}}
    assert calls == [1]                           # fresh: served from cache
