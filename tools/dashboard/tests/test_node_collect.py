"""Cruft collection on a dashboard node (auto-o0fuk): Docker's rules only, run
in the dashboard's own namespace, recorded in this machine's Settings."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents import image_builder
from tools.dashboard import node_collect
from tools.fleet.hostsvc import collect


NOW = 1_800_000_000.0
OURS = "label=autonomy.built-from"


class NodeDocker:
    """*untagged*: ``{id: (repository, label, its digests, a container uses it)}``."""

    def __init__(self, untagged=()):
        self.calls = []
        self.untagged = dict(untagged)

    def run(self, argv, check=True):
        self.calls.append(argv)
        if argv[0] == "zfs":
            raise FileNotFoundError("zfs")             # a dashboard node has no ZFS
        out = ""
        if argv[:3] == ["docker", "system", "df"]:
            out = "Build Cache\t2.5GB\n"
        elif argv[:3] == ["docker", "image", "ls"] and "dangling=true" in argv:
            label = argv[argv.index("dangling=true") + 2] if argv.count("--filter") == 2 else None
            out = "".join(f"{i}\t{repo}\t1GB\n" for i, (repo, own, _digests, _used) in self.untagged.items()
                          if label is None or label == own)
        elif argv[:3] == ["docker", "ps", "-aq"]:
            out = "c1\n"
        elif argv[:2] == ["docker", "inspect"]:
            out = "".join(f"{i}\n" for i, row in self.untagged.items() if row[3])
        elif argv[:3] == ["docker", "image", "inspect"]:
            out = "".join(f"{i}\t{self.untagged[i][2]}\n" for i in argv[5:])
        elif argv[:3] == ["docker", "image", "ls"]:
            out = "autonomy-session\taaa\t9.1GB\nautonomy-node\tbbb\t2.5GB\n"
        elif "prune" in argv:
            out = "Total reclaimed space: 1GB\n"
        return subprocess.CompletedProcess(argv, 0, out, "")


def test_a_node_has_only_dockers_rules_run_in_its_own_namespace(monkeypatch, tmp_path):
    docker = NodeDocker()
    monkeypatch.setattr(image_builder, "_refresh_lock_path", lambda: tmp_path / "b" / "refresh.lock")
    monkeypatch.setattr(node_collect, "_Local", lambda: docker)
    runs = []
    c = node_collect.collectors(write=runs.append, clock=lambda: 1_800_000_000.0)
    assert [r.name for r in c.rules] == list(node_collect.NODE_RULES)
    plan = c.plan(("safe", "standard", "aggressive"))
    assert {i["rule"] for i in plan} == {"docker_build_cache", "docker_unused_images"}
    assert [i["target"] for i in plan if i["rule"] == "docker_unused_images"] == ["docker image bbb"]
    record = c.run(("safe", "standard"), trigger="reclaim")
    assert record["freed"] == {"docker_build_cache": 1_000_000_000} and record["errors"] == []
    assert runs == [record]
    assert not [a for a in docker.calls if a[0] == "nsenter"]                 # no host prefix
    assert all(a[0] in ("docker", "zfs") for a in docker.calls)


LAST, BEFORE, OLDER = ("sha256:" + c * 64 for c in "abc")
NODE = "ghcr.io/example/autonomy-node"
UNTAGGED = {
    "ours": ("<none>", OURS, "", False), "ours-used": ("<none>", OURS, "", True),
    "built-here": ("<none>", "label=com.docker.compose.project=autonomy", "", False),
    "older-release": (NODE, None, f"{NODE}@{OLDER}", False),
    "release-before": (NODE, None, f"{NODE}@{BEFORE}", False), LAST: (NODE, None, "", False),
    "theirs": ("<none>", None, "", False), "their-app": ("example/shop", None, "", False),
}


@pytest.fixture
def node(monkeypatch, tmp_path):
    """``run(docker, hours)``: the clean-up that runs by itself, *hours* after
    the first; what it changed in Docker and its record."""
    monkeypatch.setattr(image_builder, "_refresh_lock_path", lambda: tmp_path / "b" / "refresh.lock")
    monkeypatch.setattr(node_collect.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr("tools.data_paths.DATA_ROOT", tmp_path)

    def run(docker, hours):
        docker.calls.clear()
        runs = []
        monkeypatch.setattr(node_collect, "_Local", lambda: docker)
        node_collect.collectors(write=runs.append, clock=lambda: NOW + hours * 3600).run(("safe",))
        assert runs[0]["errors"] == []
        return [a[3] for a in docker.calls if a[:3] == ["docker", "image", "rm"]], runs[0], docker.calls
    return run


def test_by_itself_only_untagged_images_of_ours_go_each_by_its_id(node, tmp_path):
    history = tmp_path / "release" / "history"
    history.mkdir(parents=True)
    for path, digest, at in ((history / "a.env", OLDER, 1), (history / "b.env", BEFORE, 2),
                             (history.parent / "installed.env", LAST, 3)):
        path.write_text(f"AUTONOMY_NODE_IMAGE={NODE}@{digest}\n")
        os.utime(path, (at, at))
    docker = NodeDocker(UNTAGGED)
    assert node(docker, 0)[0] == node(docker, 23)[0] == []           # seen, and not yet for a day
    gone, record, calls = node(docker, 24)
    assert gone == ["built-here", "older-release", "ours"]
    assert record["freed"] == {"docker_own_dangling": 3 * 1_000_000_000}
    assert not [a for a in calls if {"prune", "volume", "builder"} & set(a)]


def test_an_image_used_again_in_between_begins_its_day_anew(node):
    docker = NodeDocker({"ours": ("<none>", OURS, "", False)})
    node(docker, 0)
    docker.untagged = {"ours": ("<none>", OURS, "", True)}
    node(docker, 20)
    docker.untagged = {"ours": ("<none>", OURS, "", False)}
    assert node(docker, 30)[0] == node(docker, 53)[0] == []
    assert node(docker, 54)[0] == ["ours"]


@pytest.mark.parametrize("used_during_collection", [False, True])
def test_retention_removes_only_an_old_unused_rollback_tag(node, monkeypatch, used_during_collection):
    repo = "autonomy-session-dind"
    rows = [
        (repo, "latest", "active", 0),
        (repo, "latest-pre-1111111", "newest", 5),
        (repo, "latest-pre-2222222", "old", 6),
        (repo, "latest-pre-3333333", "used", 7),
        (repo, "latest-pre-4444444", "release", 8),
        (repo, "off-pre-5555555", "missing-current", 9),
        (repo, "delayed", "delayed-current", 0),
        (repo, "delayed-pre-aaaaaaa", "delayed-newest", 1),
        (repo, "delayed-pre-bbbbbbb", "too-young", 2),
        (repo, "today", "today-current", 0),
        (repo, "today-pre-ccccccc", "recently-replaced", 20),
        (repo, "expired", "expired-current", 14),
        (repo, "expired-pre-ddddddd", "expired-rollback", 20),
        ("autonomy-node", "local", "local-current", 0),
        ("autonomy-node", "local-pre-6666666", "local-one", 6),
        ("autonomy-node", "local-pre-7777777", "local-two", 7),
        ("ubuntu", "latest", "foreign-current", 0),
        ("ubuntu", "latest-pre-8888888", "foreign-new", 6),
        ("ubuntu", "latest-pre-9999999", "foreign-old", 7),
    ]
    monkeypatch.setattr(node_collect, "release_images", lambda: {LAST})
    monkeypatch.setattr(node_collect, "owns_rollback", lambda repository: repository != "ubuntu")

    class Docker(NodeDocker):
        def run(self, argv, check=True):
            if argv[:3] == ["docker", "image", "ls"] and "dangling=true" not in argv:
                out = "".join(f"{repo}\t{tag}\t{image}\n" for repo, tag, image, _days in rows)
            elif argv[:3] == ["docker", "image", "inspect"]:
                if argv[4] == "{{.Id}}":
                    match = [(tag, image) for _repo, tag, image, _days in rows if argv[-1] == f"{repo}:{tag}"]
                    assert len(match) == 1
                    out = match[0][1] + "\n"
                else:
                    out = ""
                    for _repo, _tag, image, days in rows:
                        if image in argv[5:]:
                            at = datetime.fromtimestamp(NOW - days * 86400, timezone.utc).isoformat()
                            digests = f"{repo}@{LAST}" if image == "release" else ""
                            out += f"{image}\t{at}\t{digests}\n"
            elif argv[:3] == ["docker", "ps", "-aq"] and "--filter" in argv:
                out = "new-container\n" if used_during_collection and argv[-1] == "ancestor=old" else ""
            elif argv[:2] == ["docker", "inspect"]:
                out = "used\n"
            else:
                return super().run(argv, check)
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, out, "")

    _gone, record, calls = node(Docker(), 0)
    removed = [call for call in calls if call[:3] == ["docker", "image", "rm"]]
    expected = [f"{repo}:expired-pre-ddddddd"]
    if not used_during_collection:
        expected.append(f"{repo}:latest-pre-2222222")
    assert sorted(removed) == [["docker", "image", "rm", "--no-prune", ref] for ref in expected]
    assert sorted(item["target"] for item in record["items"]) == expected


def test_no_clean_up_while_an_image_is_built_and_no_build_begins_in_a_clean_up(node, tmp_path):
    docker = NodeDocker(UNTAGGED)
    node(docker, 0)
    with image_builder.image_store(), image_builder.image_store() as both:       # two builds beside each other
        assert both
        gone, record, _calls = node(docker, 48)
    assert gone == [] and {s["why"] for s in record["skipped"]} == {"an image is being built"}

    # What runs every build of ours holds it.
    during = f"from agents import image_builder as b; from pathlib import Path; b._refresh_lock_path = lambda: Path({str(tmp_path / 'b' / 'refresh.lock')!r})\nwith b.image_store(clean_up=True) as may: print('may', may)"
    done = image_builder._build([sys.executable, "-c", during], runner=subprocess.run, cwd=str(Path(__file__).parents[3]))
    assert "may False" in done.stdout

    began = threading.Event()

    def build():
        with image_builder.image_store():
            began.set()
    with image_builder.image_store(clean_up=True) as may:
        thread = threading.Thread(target=build)
        thread.start()
        assert may and not began.wait(0.3)
    assert began.wait(5)
    thread.join()


def test_a_run_by_itself_that_found_nothing_leaves_no_record(node, monkeypatch):
    kept, docker = [], NodeDocker({"ours": ("<none>", OURS, "", False)})
    node(docker, -10_000_000)
    monkeypatch.setattr(node_collect, "record", kept.append)
    docker.untagged = {}
    node_collect.tick()
    assert kept == []


def test_an_update_holds_off_the_clean_up_all_its_way(node, monkeypatch, tmp_path):
    from tools.dashboard import software_update as su
    from tools.dashboard import software_update_apply as apply

    seen = []

    def fetched(*_a, **_kw):
        with image_builder.image_store(clean_up=True) as may:
            seen.append(may)
        return {"updated": False}
    monkeypatch.setattr(su, "lock_path", lambda: tmp_path / "update.lock")
    monkeypatch.setattr(su, "apply_update", fetched)
    assert apply.update("u1", sync_clones=lambda: None) is True and seen == [False]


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
