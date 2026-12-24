"""Cruft collection on a dashboard node (auto-o0fuk): Docker's rules only, run
in the dashboard's own namespace, recorded in this machine's Settings."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

from tools.dashboard import node_collect
from tools.fleet.hostsvc import collect


class NodeDocker:
    def __init__(self):
        self.calls = []

    def run(self, argv, check=True):
        self.calls.append(argv)
        if argv[0] == "zfs":
            raise FileNotFoundError("zfs")             # a dashboard node has no ZFS
        out = ""
        if argv[:3] == ["docker", "system", "df"]:
            out = "Build Cache\t2.5GB\n"
        elif argv[:3] == ["docker", "image", "ls"]:
            out = "autonomy-session\taaa\t9.1GB\nautonomy-node\tbbb\t2.5GB\n"
        elif "prune" in argv:
            out = "Total reclaimed space: 1GB\n"
        return subprocess.CompletedProcess(argv, 0, out, "")


def test_a_node_has_only_dockers_rules_run_in_its_own_namespace(monkeypatch):
    docker = NodeDocker()
    monkeypatch.setattr(node_collect, "_Local", lambda: docker)
    runs = []
    c = node_collect.collectors(write=runs.append, clock=lambda: 1_800_000_000.0)
    assert [r.name for r in c.rules] == list(node_collect.NODE_RULES)
    plan = c.plan(("safe", "standard", "aggressive"))
    assert {i["rule"] for i in plan} == set(node_collect.NODE_RULES)
    assert [i["target"] for i in plan if i["rule"] == "docker_unused_images"] == ["docker image bbb"]
    docker.calls.clear()
    assert c.plan(("safe",)) == [] and not [a for a in docker.calls if a[0] == "docker"]   # nothing by itself
    record = c.run(("safe", "standard"), trigger="reclaim")
    assert record["freed"] == {"docker_build_cache": 1_000_000_000} and record["errors"] == []
    assert runs == [record]
    assert not [a for a in docker.calls if a[0] == "nsenter"]                 # no host prefix
    assert all(a[0] in ("docker", "zfs") for a in docker.calls)


def test_runs_are_kept_by_day_and_days_past_retention_dropped(monkeypatch):
    from tools.graph import ops as graph_ops
    from tools.graph import settings_ops

    rows, removed = {}, []
    monkeypatch.setattr(graph_ops, "upsert_by_key",
                        lambda set_id, rev, key, payload, *, org, state: rows.__setitem__(key, payload))
    monkeypatch.setattr(settings_ops, "read_set", lambda set_id, *, org: SimpleNamespace(
        members=[SimpleNamespace(key=k, payload=v) for k, v in rows.items()]))
    monkeypatch.setattr(settings_ops, "remove_settings_by_key_prefix",
                        lambda set_id, *, prefix, org: removed.append(prefix) or 1)
    rows["2026-10-01:120000"] = {"trigger": "schedule", "tiers": ["safe"], "finished_at": 1.0}
    run = {"at": 1_796_083_200.0, "trigger": "start", "tiers": ["safe"], "finished_at": 1_796_083_201.0,
           "freed": {"docker_dangling": 5}, "items": [], "skipped": [], "errors": []}
    node_collect.record(run)
    assert "2026-12-01:000000" in rows and rows["2026-12-01:000000"]["freed"] == {"docker_dangling": 5}
    assert removed == ["2026-10-01"]
    assert node_collect.runs()[0]["at"] == "2026-12-01T00:00:00Z"


def test_the_hosts_collectors_keep_their_rules_and_prefix():
    c = collect.Collectors(NodeDocker(), state_dir="/x", served=lambda: [], recipes=lambda g: [])
    assert len(c.rules) == len(collect.RULES) and c.prefix == list(collect.HOST)
