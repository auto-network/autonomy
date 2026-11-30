"""The reclaim action's dashboard side (auto-gpenb): archive then discard
each of the member's stopped sessions on a host, a failed archive keeping its
disk, and the shared items only for the host's owner."""

from __future__ import annotations

import asyncio
import io
import tarfile

import pytest

from tools.dashboard import fleet_machines, microvm_reclaim, remote_api

HOST = "c3" * 32
TARGET = ("org", {"org": "boatlore", "persona_pub": "d3" * 32, "machine_pub": HOST})


def _plan(owner=True):
    return {"tier": "standard", "owner": owner,
            "shared": [{"rule": "unused_node_images", "target": "data/fc/golden/node-docker-c1",
                        "bytes": 9}],
            "sessions": [{"session": "auto-a", "bytes": 5}, {"session": "auto-b", "bytes": 7}]}


@pytest.fixture
def host(monkeypatch):
    calls = []
    plan = {"value": _plan()}

    async def call_json(target, method, path, body=None, *, query="", timeout=0, **kw):
        calls.append((method, path, query, body))
        if method == "GET":
            return 200, plan["value"], {"ok": True}
        if path.endswith("/discard"):
            return 200, {"discarded": path.split("/")[3], "freed": 5}, {"ok": True}
        plan["value"] = {**plan["value"], "reclaim": {"running": False, "last": {
            "trigger": "reclaim", "at": 9e12, "freed": {"unused_node_images": 9}}}}
        return 202, {"started": True}, {"ok": True}

    monkeypatch.setattr(fleet_machines, "host_target", lambda org, pub: TARGET)
    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(microvm_reclaim, "SHARED_POLL_S", 0.01)
    return calls, plan


def _run(record):
    async def go():
        await microvm_reclaim._run(record)
    asyncio.run(go())
    return record


def _record(archive=True):
    return {"id": "j", "org": "boatlore", "host": HOST, "tier": "standard", "archive": archive,
            "state": "running", "sessions": [], "shared": None, "error": None}


def test_each_session_is_archived_then_discarded_and_a_failed_archive_keeps_its_disk(
        host, monkeypatch):
    calls, _plan_ = host
    archived = []

    async def archive(name, machine_pub):
        archived.append(name)
        if name == "auto-b":
            raise microvm_reclaim.ReclaimError("the archive boot was refused")
        return {"branches": {"autonomy": "abc"}, "files": 3, "bytes": 100}

    monkeypatch.setattr(microvm_reclaim, "archive", archive)
    record = _run(_record())
    assert record["state"] == "done" and archived == ["auto-a", "auto-b"]
    assert [(s["session"], s["state"]) for s in record["sessions"]] == [
        ("auto-a", "reclaimed"), ("auto-b", "kept")]
    discards = [c[1] for c in calls if c[1].endswith("/discard")]
    assert discards == ["/api/session/auto-a/discard"]           # auto-b's disk stays
    assert ("POST", "/api/machine/reclaim", "", {"tier": "standard"}) in calls
    assert record["shared"]["freed"] == {"unused_node_images": 9}


def test_a_member_who_is_not_the_hosts_owner_reclaims_only_their_sessions(host, monkeypatch):
    calls, plan = host
    plan["value"] = _plan(owner=False)

    async def archive(name, machine_pub):
        return {}

    monkeypatch.setattr(microvm_reclaim, "archive", archive)
    record = _run(_record())
    assert record["shared"] is None
    assert not [c for c in calls if c[1] == "/api/machine/reclaim" and c[0] == "POST"]


def _tar(files: dict, links: dict = (), truncate: int = 0) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target in dict(links).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    data = buf.getvalue()
    return data[:-truncate] if truncate else data


def _whole(data: bytes) -> bytes:
    """output.tar as a host sends an archive proven whole: the trailer last."""
    import hashlib

    from tools.fleet.hostsvc.runtime_api import archive_trailer

    return data + archive_trailer(len(data), hashlib.sha256(data).hexdigest())


class Pieces:
    def __init__(self, data):
        self.data = data

    def __aiter__(self):
        async def gen():
            for i in range(0, len(self.data), 4096):
                yield self.data[i:i + 4096], False
        return gen()

    async def cancel(self):
        pass


@pytest.fixture
def output(monkeypatch, tmp_path):
    from tools.dashboard import microvm_launch

    run_dir = tmp_path / "agent-runs" / "auto-a"
    run_dir.mkdir(parents=True)
    sent = {}

    async def host_target(host, session):
        return TARGET

    async def call(target, method, path, *, timeout=0, **kw):
        return {"ok": True, "result": {"status": 200}}, Pieces(sent["tar"])

    monkeypatch.setattr(remote_api, "host_target", host_target)
    monkeypatch.setattr(remote_api, "call", call)
    monkeypatch.setattr(microvm_launch, "_run_dir", lambda name: run_dir)
    return run_dir, sent


def test_the_output_and_transcripts_land_in_the_run_folder_and_nothing_outside(output):
    run_dir, sent = output
    tar = _tar({"RESULTS.md": b"# done\n", "shots/a.png": b"png" * 5000,
                "transcripts/claude/-workspace-repo/3f2a.jsonl": b"{}\n"},
               links={"repo": "/workspace/repo", "escape": "../../etc"})
    sent["tar"] = _whole(tar)
    files, size = asyncio.run(microvm_reclaim._output("auto-a", HOST))
    assert files == 3 and size == len(tar)
    assert (run_dir / "RESULTS.md").read_bytes() == b"# done\n"
    assert (run_dir / "transcripts/claude/-workspace-repo/3f2a.jsonl").exists()
    assert not (run_dir / "repo").exists() and not (run_dir / "escape").exists()


def _member_boundary_cut() -> bytes:
    """A tar cut right after its first member: it reads as a valid, shorter
    archive (security review of auto-gpenb, C)."""
    first = _tar({"a.txt": b"a" * 512})
    whole = _tar({"a.txt": b"a" * 512, "b.txt": b"b" * 512})
    return whole[:len(first) - 1024]       # a's header and data, no end blocks, no b


@pytest.mark.parametrize("make", [
    lambda: _tar({"RESULTS.md": b"x" * 20000}, truncate=11000),     # cut, no trailer
    _member_boundary_cut,                                            # cut on a member: no trailer
    lambda: _tar({"RESULTS.md": b"x"}) + b"\nAUTONOMY-ARCHIVE-END " + b"0" * 20 + b" "
            + b"0" * 64 + b"\n",                                     # an end that does not match
    lambda: _whole(_tar({"RESULTS.md": b"x" * 2000}))[:-1]])         # the trailer itself cut
def test_an_archive_not_proven_whole_raises_and_extracts_nothing(output, make):
    run_dir, sent = output
    sent["tar"] = make()
    with pytest.raises(microvm_reclaim.ReclaimError):
        asyncio.run(microvm_reclaim._output("auto-a", HOST))
    assert not (run_dir / "RESULTS.md").exists() and not (run_dir / "a.txt").exists()


def test_a_clone_whose_status_failed_keeps_the_disk_and_an_absent_one_is_skipped(monkeypatch):
    """Security review of auto-gpenb (B)."""
    from tools.dashboard import microvm_worktrees

    rows = {"value": []}

    async def host_call(session, host, method, path, **kw):
        import json
        return 200, json.dumps(rows["value"]).encode()

    monkeypatch.setattr(microvm_worktrees, "_host_call", host_call)
    rows["value"] = [{"session": "auto-a", "repo": "app", "error": "guest-timeout"},
                     {"session": "auto-a", "repo": "lib", "ahead": 1}]
    with pytest.raises(microvm_reclaim.ReclaimError, match="guest-timeout"):
        asyncio.run(microvm_reclaim._repos("auto-a", HOST))
    rows["value"] = [{"session": "auto-a", "repo": "app", "absent": True},
                     {"session": "auto-a", "repo": "lib", "ahead": 1},
                     {"session": "auto-b", "repo": "other", "error": "guest-timeout"}]
    assert asyncio.run(microvm_reclaim._repos("auto-a", HOST)) == ["lib"]
