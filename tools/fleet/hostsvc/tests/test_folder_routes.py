"""The host's shared-folder steps for its VM sessions (auto-z766l): the
routes' state machine over the real commit pipeline (candidate place_base,
build, take, inspect, stage, process), a real FolderService's at_head and
adopt_commit_delta, and real desync; only the writer's copy is a stand-in, a
directory playing the guest's clone. Then the Firecracker writer's copy
itself against a fake guest, zfs and jail."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tools.network import folderkit

try:
    folderkit.desync_path()
except folderkit.DesyncError as exc:      # pragma: no cover - the image carries desync
    pytest.skip(f"desync unavailable: {exc}", allow_module_level=True)

from tools.fleet.hostsvc import folder_routes, folder_writer, vmlife
from tools.fleet.hostsvc.fleet_runtime import _Disabled, _Suspensions
from tools.fleet.hostsvc.guest_link import GuestRefused
from tools.network.shared_folders import candidate as cand
from tools.network.shared_folders import state as st
from tools.network.shared_folders.service import FolderService
from tools.network.shared_folders.writer import WriterCopyError

ORG = "genesis-" + "ab" * 28
FID = "docs"
SESSION = "auto-1106-230000"


class GuestCopy:
    """The writer's copy as the routes see it, a directory standing in for
    the guest's clone: create copies the host's current version (what a clone
    of its snapshot holds), place_base and take are the container's own
    candidate.place_base and candidate.take on the clone's commit directory
    (what files.put and files.get do through the guest agent)."""

    def __init__(self, tmp: Path, fdir: st.FolderDir):
        self.tmp, self.fdir = tmp, fdir
        self.guest = tmp / "guest"
        self.base_prop: str | None = None
        self.calls: list[str] = []
        self.unmounts = True
        self.is_dirty = False
        self.place_failures = 0

    @property
    def current(self) -> Path:
        return self.guest / "current"

    @property
    def commit(self) -> Path:
        return self.guest / "commit"

    def base(self, org, folder_id, session):
        return self.guest.exists(), self.base_prop

    def create(self, org, folder_id, session, snapshot, base, folder_bytes):
        self.calls.append(f"create {snapshot}")
        if not self.guest.exists():
            shutil.copytree(self.fdir.current, self.current)
            self.commit.mkdir()
            self.base_prop = base
        return "/home/agent/shared/docs-work"

    def working_path(self, org, folder_id, session):
        return "/home/agent/shared/docs-work"

    def set_base(self, org, folder_id, session, manifest):
        self.base_prop = manifest

    def freeze(self, *a):
        self.calls.append("freeze")

    def thaw(self, *a):
        self.calls.append("thaw")

    def dirty(self, *a):
        return self.is_dirty

    def mark(self, *a):
        # The guest's slot.mark: what the commit carried is clean.
        self.calls.append("mark")
        self.is_dirty = False
        return True

    def destroy(self, *a):
        self.calls.append("destroy")
        if not self.unmounts:
            return False
        shutil.rmtree(self.guest, ignore_errors=True)
        return True

    def place_base(self, org, folder_id, session, indexes, base, generation):
        if self.place_failures:
            self.place_failures -= 1
            raise WriterCopyError("files.put base.bundle: guest-unreachable")
        cand.place_base(self.commit, indexes, base, generation)

    def take(self, org, folder_id, session, dest):
        return cand.take(self.commit, dest)

    # inside the VM
    def build(self):
        return cand.build(self.commit, self.current, self.tmp / "session-scratch")


class NoHolders:
    """The folder service's transfer on a host no holder answers yet."""

    async def ask_holders(self, request, progress=None):
        return []


class FakeVolumes:
    def __init__(self):
        self.snapshots: list[str] = []

    def snapshot(self, genesis, folder_id, manifest):
        snap = f"data/fc/folders/{genesis[:12]}/{folder_id}@m{manifest[:16]}"
        self.snapshots.append(snap)
        return snap


@pytest.fixture
def host(tmp_path):
    """A host whose copy of ORG/FID is at generation 1, a real FolderService
    over it, and HostFolders with a GuestCopy."""
    root = tmp_path / "folders"
    fdir = st.FolderDir(root / ORG / FID)
    fdir.current.mkdir(parents=True)
    (fdir.current / "graph.db").write_bytes(bytes(range(256)) * 4096)
    (fdir.current / "notes.txt").write_text("generation 1\n")
    manifest = folderkit.index_folder(fdir.current, fdir.indexes())
    fdir.write_state(st.LocalState(1, manifest, 0, True))
    heads = {(ORG, FID): {"generation": 1, "manifest_sha256": manifest, "folder_bytes": 1}}
    service = FolderService(transfer=NoHolders(), read_head=lambda o, f: heads.get((o, f)),
                            kept=lambda: {(ORG, FID)}, root=root, machine="host",
                            suspensions=_Suspensions(), disabled=_Disabled())
    copy = GuestCopy(tmp_path, fdir)
    volumes = FakeVolumes()
    folders = folder_routes.HostFolders(writers=copy, folder_service=lambda: service,
                                        volumes=volumes, root=root)
    return dict(folders=folders, copy=copy, fdir=fdir, heads=heads, manifest=manifest,
                volumes=volumes, service=service)


def sha256_file(path) -> str:
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(coro):
    return asyncio.run(coro)


def call(h, verb, body=None, session=SESSION):
    async def go():
        result = getattr(h["folders"], verb)(session, ORG, FID, body or {})
        return await result if asyncio.iscoroutine(result) else result
    return run(go())


def refused(h, verb, body=None):
    with pytest.raises(folder_routes.FolderRefused) as e:
        call(h, verb, body)
    return e.value


def edit(copy: GuestCopy):
    data = bytearray((copy.current / "graph.db").read_bytes())
    data[300_000:300_100] = b"x" * 100
    (copy.current / "graph.db").write_bytes(bytes(data))
    (copy.current / "notes.txt").write_text("generation 2\n")
    (copy.current / "new.txt").write_text("added\n")


def commit_through(h, release=False):
    """grant, begin, the session's build, prepare, process."""
    granted = call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {"release": release})
    processed = call(h, "process", {"commit_id": prepared["commit_id"]})
    return granted, prepared, processed


# ---- grant -----------------------------------------------------------------------

def test_grant_clones_the_heads_version_snapshot_and_places_its_base(host):
    h = host
    out = call(h, "grant", {"head": h["manifest"]})
    assert out == {"base": h["manifest"], "working_path": "/home/agent/shared/docs-work"}
    assert h["volumes"].snapshots == [f"data/fc/folders/{ORG[:12]}/{FID}@m{h['manifest'][:16]}"]
    assert h["copy"].calls == [f"create {h['volumes'].snapshots[0]}"]
    placed = json.loads((h["copy"].commit / cand.BASE_NAME).read_text())
    assert placed == {"manifest": h["manifest"], "generation": 1}
    # The bundle is the base version's indexes: it imports as that manifest.
    store = folderkit.IndexStore(h["copy"].tmp / "check")
    assert store.import_bundle(h["copy"].commit / cand.BUNDLE_NAME) == h["manifest"]


def test_grant_refuses_a_head_this_host_is_not_at(host):
    h = host
    e = refused(h, "grant", {"head": "f" * 64})
    assert (e.code, e.status) == ("not_at_manifest", 409)
    assert h["copy"].calls == [] and h["volumes"].snapshots == []


def test_grant_refuses_while_this_hosts_copy_is_behind_its_own_head_row(host):
    h = host
    h["heads"][(ORG, FID)] = {"generation": 2, "manifest_sha256": "e" * 64}
    assert refused(h, "grant", {"head": h["manifest"]}).code == "not_at_manifest"


def test_a_repeated_grant_answers_with_the_existing_copys_base_not_the_named_head(host):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    h["folders"]._holdings.clear()                    # a host-service restart
    out = call(h, "grant", {"head": "f" * 64})        # the dashboard names another head
    assert out["base"] == h["manifest"]               # the clone's recorded base
    # Adopted after the restart: thawed (auto-zpbpr), then answered as it is.
    assert h["copy"].calls == [f"create {h['volumes'].snapshots[0]}", "thaw", "create None"]
    assert len(h["volumes"].snapshots) == 1           # no second clone or snapshot


def test_a_folder_with_no_generation_is_granted_from_its_empty_volumes_snapshot(tmp_path):
    root = tmp_path / "folders"
    fdir = st.FolderDir(root / ORG / FID)
    fdir.current.mkdir(parents=True)
    service = FolderService(transfer=None, read_head=lambda o, f: None, kept=lambda: set(),
                            root=root, suspensions=_Suspensions(), disabled=_Disabled())
    copy, volumes = GuestCopy(tmp_path, fdir), FakeVolumes()
    folders = folder_routes.HostFolders(writers=copy, folder_service=lambda: service,
                                        volumes=volumes, root=root)
    h = dict(folders=folders, copy=copy, volumes=volumes)
    assert call(h, "grant", {"head": None})["base"] is None
    assert volumes.snapshots == [f"data/fc/folders/{ORG[:12]}/{FID}@m{'0' * 16}"]
    assert json.loads((copy.commit / cand.BASE_NAME).read_text()) == {"manifest": None,
                                                                      "generation": 0}
    assert not (copy.commit / cand.BUNDLE_NAME).exists()
    # The folder's first commit, from the VM, as a container could make it.
    call(h, "begin")
    (copy.current / "first.txt").write_text("the first file\n")
    copy.build()
    prepared = call(h, "prepare", {})
    assert prepared["base"] is None and prepared["changed"] == ["first.txt"]
    processed = call(h, "process", {"commit_id": prepared["commit_id"]})
    assert processed["delta_sha256"] == prepared["candidate_sha256"]
    assert fdir.delta(None, processed["manifest_sha256"]).is_file()


# ---- the commit ------------------------------------------------------------------

def test_a_commit_rebuilds_the_sessions_version_and_adopts_the_hosts_delta(host):
    h = host
    _granted, prepared, processed = commit_through(h)
    expected = folderkit.index_folder(h["copy"].current, folderkit.IndexStore(h["copy"].tmp / "x"))
    assert prepared["base"] == h["manifest"] and prepared["manifest"] == expected
    assert prepared["changed"] == ["graph.db", "new.txt", "notes.txt"] and prepared["deleted"] == []
    assert processed["manifest_sha256"] == expected
    # The host's delta is the candidate (the dashboard writes the head row
    # only when these equal prepare's report).
    assert processed["delta_sha256"] == prepared["candidate_sha256"]
    assert processed["delta_bytes"] == prepared["candidate_bytes"]
    adopted = h["fdir"].delta(h["manifest"], expected)
    assert adopted.is_file() and sha256_file(adopted) == processed["delta_sha256"]
    # The host's copy did not move: it moves when the head row arrives.
    assert h["fdir"].read_state().manifest_sha256 == h["manifest"]
    # The writer's base moved, on the clone too (a restart's grant answers it).
    assert h["folders"]._holdings[(SESSION, ORG, FID)].base == expected
    assert h["copy"].base_prop == expected
    assert h["copy"].calls[1:] == ["freeze", "thaw"]


def test_prepare_before_begin_is_refused(host):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    assert refused(h, "prepare", {}).code == "not_begun"


def test_no_candidate_handed_over_is_refused(host):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    e = refused(h, "prepare", {})
    assert (e.code, e.status) == ("no_candidate", 422)


def test_begin_refuses_when_the_head_moved_off_the_copys_base(host):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    h["heads"][(ORG, FID)] = {"generation": 2, "manifest_sha256": "e" * 64}
    assert refused(h, "begin").code == "head_changed"
    assert "freeze" not in h["copy"].calls


def test_a_host_delta_that_differs_from_the_candidate_is_refused_and_nothing_adopted(host, monkeypatch):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {})
    # The host's re-chop yields different bytes: the real comparison in
    # candidate.process refuses it.
    from tools.network.shared_folders import snapshot_job

    def other_bytes(tree, current, index_root, out):
        result = snapshot_job_run(tree, current, index_root, out)
        Path(out).write_bytes(Path(out).read_bytes() + b"\0")
        return type(result)(**{**result.__dict__, "delta_sha256": sha256_file(out)})

    snapshot_job_run = snapshot_job.run
    monkeypatch.setattr(snapshot_job, "run", other_bytes)
    e = refused(h, "process", {"commit_id": prepared["commit_id"]})
    assert (e.code, e.status) == ("candidate_mismatch", 422)
    assert not h["fdir"].deltas.exists() or list(h["fdir"].deltas.iterdir()) == []
    assert h["folders"]._holdings[(SESSION, ORG, FID)].base == h["manifest"]   # did not move


def test_published_keeps_the_lease_with_the_new_base_placed(host):
    h = host
    _g, prepared, processed = commit_through(h)
    assert call(h, "published", {"commit_id": prepared["commit_id"], "generation": 2,
                                 "release": False}) == {}
    placed = json.loads((h["copy"].commit / cand.BASE_NAME).read_text())
    assert placed == {"manifest": processed["manifest_sha256"], "generation": 2}
    assert "destroy" not in h["copy"].calls
    # The adopted delta is the head's now: abandon does not delete it.
    call(h, "abandon", {"commit_id": prepared["commit_id"]})
    assert h["fdir"].delta(h["manifest"], processed["manifest_sha256"]).is_file()


def test_published_with_release_destroys_the_copy(host):
    h = host
    _g, prepared, _p = commit_through(h, release=True)
    call(h, "published", {"commit_id": prepared["commit_id"], "generation": 2, "release": True})
    assert h["copy"].calls[-1] == "destroy" and not h["copy"].guest.exists()
    assert (SESSION, ORG, FID) not in h["folders"]._holdings


def test_abandon_deletes_the_adopted_delta_and_is_idempotent(host):
    h = host
    _g, prepared, processed = commit_through(h)
    adopted = h["fdir"].delta(h["manifest"], processed["manifest_sha256"])
    assert adopted.is_file()
    assert call(h, "abandon", {"commit_id": prepared["commit_id"]}) == {}
    assert not adopted.exists()
    assert call(h, "abandon", {"commit_id": prepared["commit_id"]}) == {}
    assert call(h, "abandon", {"commit_id": "c-unknown"}) == {}
    assert list((h["fdir"].root / "commits").iterdir()) == []


def test_abandon_after_prepare_deletes_the_candidate(host):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {})
    call(h, "abandon", {"commit_id": prepared["commit_id"]})
    assert list((h["fdir"].root / "commits").iterdir()) == []
    assert refused(h, "process", {"commit_id": prepared["commit_id"]}).code == "unknown_commit"


def test_a_grant_whose_base_was_not_placed_places_it_when_retried(host):
    h = host
    h["copy"].place_failures = 1
    with pytest.raises(WriterCopyError):
        call(h, "grant", {"head": h["manifest"]})
    assert h["copy"].guest.exists() and not (h["copy"].commit / cand.BASE_NAME).exists()
    out = call(h, "grant", {"head": h["manifest"]})          # the existing-copy branch
    assert out["base"] == h["manifest"]
    assert json.loads((h["copy"].commit / cand.BASE_NAME).read_text()) == {
        "manifest": h["manifest"], "generation": 1}
    store = folderkit.IndexStore(h["copy"].tmp / "check")
    assert store.import_bundle(h["copy"].commit / cand.BUNDLE_NAME) == h["manifest"]


def test_a_lost_published_then_release_keeps_the_adopted_delta(host):
    h = host
    _g, _prepared, processed = commit_through(h)
    adopted = h["fdir"].delta(h["manifest"], processed["manifest_sha256"])
    # The dashboard wrote the head row; its published call never arrived.
    assert call(h, "release", {"discard_uncommitted": True}) == {}
    assert adopted.is_file()                                 # T8: only abandon deletes it


def test_a_lost_published_then_begin_keeps_the_adopted_delta(host):
    h = host
    _g, prepared, processed = commit_through(h)
    adopted = h["fdir"].delta(h["manifest"], processed["manifest_sha256"])
    # The head row the dashboard wrote reached this host; published did not.
    h["heads"][(ORG, FID)] = {"generation": 2, "manifest_sha256": processed["manifest_sha256"]}
    call(h, "begin")
    assert adopted.is_file()
    assert list((h["fdir"].root / "commits").iterdir()) == []   # candidate and work delta gone
    # abandon of that commit after begin dropped it does not delete it either.
    call(h, "abandon", {"commit_id": prepared["commit_id"]})
    assert adopted.is_file()


def test_a_commit_being_processed_joins_a_second_process_and_refuses_a_begin(host, monkeypatch):
    """A2/C: one process writes a commit's files; a retry or a begin waits."""
    import threading

    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {})
    entered, gate, real = threading.Event(), threading.Event(), cand.process

    def slow(*a, **k):
        entered.set()
        gate.wait(10)
        return real(*a, **k)

    monkeypatch.setattr(cand, "process", slow)
    monkeypatch.setattr(folder_routes, "PROCESS_WAIT_S", 0.1)
    folders = h["folders"]

    async def go():
        body = {"commit_id": prepared["commit_id"]}
        first = await folders.process(SESSION, ORG, FID, body)      # started, not done
        while not entered.is_set():
            await asyncio.sleep(0.01)
        # A second process joins the same task (auto-cfbfg); every other
        # verb on the commit is refused while it runs.
        joined = await folders.process(SESSION, ORG, FID, body)
        codes = []
        # (abandon cancels a processing commit: its own test)
        for verb, b in (("begin", {}), ("release", {"discard_uncommitted": True})):
            try:
                await getattr(folders, verb)(SESSION, ORG, FID, b)
            except folder_routes.FolderRefused as exc:
                codes.append(exc.code)
        gate.set()
        out = joined
        while out.get("state") == "processing":
            out = await folders.process(SESSION, ORG, FID, body)
        return (first, joined), out, codes

    (first, joined), result, codes = asyncio.run(go())
    assert first == joined == {"state": "processing"}
    assert codes == ["commit_in_progress"] * 2
    assert result["delta_sha256"] == prepared["candidate_sha256"]   # the one process completed
    # Nothing was dropped or destroyed under it: the delta is adopted, the copy stands.
    assert h["fdir"].delta(h["manifest"], result["manifest_sha256"]).is_file()
    assert h["copy"].guest.exists() and "destroy" not in h["copy"].calls


def test_a_release_waiting_on_the_copy_is_refused_when_a_process_began_meanwhile(host, monkeypatch):
    """A2/C, the reverse ordering: release awaits the copy's state, a process
    begins in the meantime, release resumes and is refused."""
    import threading

    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {})
    in_base, base_gate = threading.Event(), threading.Event()
    in_process, process_gate = threading.Event(), threading.Event()
    real_base, real_process = h["copy"].base, cand.process

    def slow_base(*a):
        in_base.set()
        base_gate.wait(10)
        return real_base(*a)

    def slow_process(*a, **k):
        in_process.set()
        process_gate.wait(10)
        return real_process(*a, **k)

    monkeypatch.setattr(h["copy"], "base", slow_base)
    monkeypatch.setattr(cand, "process", slow_process)
    folders = h["folders"]

    async def until(event):
        while not event.is_set():
            await asyncio.sleep(0.01)

    async def go():
        release = asyncio.create_task(folders.release(SESSION, ORG, FID, {"discard_uncommitted": True}))
        await until(in_base)
        process = asyncio.create_task(folders.process(SESSION, ORG, FID,
                                                      {"commit_id": prepared["commit_id"]}))
        await until(in_process)
        base_gate.set()
        with pytest.raises(folder_routes.FolderRefused) as e:
            await release
        process_gate.set()
        return e.value.code, await process

    code, result = asyncio.run(go())
    assert code == "commit_in_progress"
    assert h["fdir"].delta(h["manifest"], result["manifest_sha256"]).is_file()
    assert h["copy"].guest.exists() and "destroy" not in h["copy"].calls


def test_process_moves_the_clones_base_while_the_commit_is_still_in_flight(host, monkeypatch):
    """3: set_base runs before the commit is processed, so no abandon (refused
    while processing) can race it on the clone."""
    h = host
    seen = []
    real = h["copy"].set_base

    def watching(org, folder_id, session, manifest):
        seen.append(h["folders"]._holdings[(SESSION, ORG, FID)].commit.state)
        real(org, folder_id, session, manifest)

    monkeypatch.setattr(h["copy"], "set_base", watching)
    commit_through(h)
    assert seen == ["processing"]


def _staging_left(h):
    staging = h["fdir"].root / "commit-staging"
    return sorted(p.name for p in staging.iterdir()) if staging.exists() else []


def test_set_base_failing_after_adoption_rolls_the_commit_back(host, monkeypatch):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {})
    real = h["copy"].set_base
    calls = []

    def fails_forward(org, folder_id, session, manifest):
        calls.append(manifest)
        if manifest != h["manifest"]:
            raise OSError("zfs set failed")
        real(org, folder_id, session, manifest)

    monkeypatch.setattr(h["copy"], "set_base", fails_forward)
    with pytest.raises(OSError):
        call(h, "process", {"commit_id": prepared["commit_id"]})
    holding = h["folders"]._holdings[(SESSION, ORG, FID)]
    assert holding.commit.state == "dropped"
    assert holding.base == h["copy"].base_prop == h["manifest"]      # never moved
    assert not h["fdir"].deltas.exists() or list(h["fdir"].deltas.iterdir()) == []
    assert _staging_left(h) == [] and list((h["fdir"].root / "commits").iterdir()) == []
    call(h, "begin")


def test_a_process_that_fails_after_it_began_does_not_wedge_the_holding(host, monkeypatch):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {})

    def broken(*a, **k):
        raise OSError("no space left on device")

    monkeypatch.setattr(h["service"], "adopt_commit_delta", broken)
    with pytest.raises(OSError):
        call(h, "process", {"commit_id": prepared["commit_id"]})
    assert h["folders"]._holdings[(SESSION, ORG, FID)].commit.state == "dropped"
    assert list((h["fdir"].root / "commits").iterdir()) == []
    call(h, "begin")                                          # a new commit can start


def test_abandon_of_a_processed_commit_restores_the_copys_base(host):
    """E1/C7: when the head row is not written, it is as if the commit never
    happened: the base is again the one before process, and a new commit
    can begin (the head row is still that base)."""
    h = host
    _g, prepared, processed = commit_through(h)
    assert h["copy"].base_prop == processed["manifest_sha256"]
    call(h, "abandon", {"commit_id": prepared["commit_id"]})
    assert h["folders"]._holdings[(SESSION, ORG, FID)].base == h["manifest"]
    assert h["copy"].base_prop == h["manifest"]
    assert not h["fdir"].delta(h["manifest"], processed["manifest_sha256"]).exists()
    call(h, "begin")                                          # not head_changed


# ---- release ---------------------------------------------------------------------

def test_release_refuses_a_dirty_copy_unless_the_discard_is_asked(host):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    h["copy"].is_dirty = True
    assert refused(h, "release", {"discard_uncommitted": False}).code == "uncommitted_changes"
    assert h["copy"].guest.exists()
    assert call(h, "release", {"discard_uncommitted": True}) == {}
    assert not h["copy"].guest.exists() and (SESSION, ORG, FID) not in h["folders"]._holdings


def test_a_published_commit_marks_the_copy_clean_so_release_needs_no_discard(host):
    """SJC-3, 2026-11-29: after a commit, release was always refused as
    uncommitted (the guest's dirty mark never moved). Published without
    --release, the commit marks the copy clean; a change after it is dirty
    again."""
    h = host
    _g, prepared, _p = commit_through(h)
    h["copy"].is_dirty = True                                 # what the commit carried
    assert refused(h, "release", {"discard_uncommitted": False}).code == "uncommitted_changes"
    call(h, "published", {"commit_id": prepared["commit_id"], "generation": 2, "release": False})
    assert "mark" in h["copy"].calls
    assert call(h, "release", {"discard_uncommitted": False}) == {}


def test_release_when_the_guest_keeps_the_copy_mounted_still_releases(host):
    h = host
    call(h, "grant", {"head": h["manifest"]})
    h["copy"].unmounts = False                        # T3
    assert call(h, "release", {"discard_uncommitted": True}) == {}
    assert (SESSION, ORG, FID) not in h["folders"]._holdings


def test_copy_reports_this_hosts_copy(host):
    h = host
    assert call(h, "copy") == {"has_copy": True, "manifest": h["manifest"]}


def test_the_freeze_is_thawed_by_this_host_after_freeze_s(host, monkeypatch):
    h = host
    monkeypatch.setattr(folder_routes, "FREEZE_S", 0.01)

    async def go():
        await h["folders"].grant(SESSION, ORG, FID, {"head": h["manifest"]})
        await h["folders"].begin(SESSION, ORG, FID, {})
        await asyncio.sleep(0.1)

    run(go())
    assert h["copy"].calls[-2:] == ["freeze", "thaw"]
    assert h["folders"]._holdings[(SESSION, ORG, FID)].frozen is False


# ---- the Firecracker writer's copy ----------------------------------------------

class ZfsHost:
    """zfs and udevadm as the writer's copy calls them, recorded."""

    def __init__(self):
        self.calls: list[list] = []
        self.datasets = {f"data/fc/folders/{ORG[:12]}/{FID}"}
        self.props: dict[tuple[str, str], str] = {}

    def __call__(self, argv, check=True):
        self.calls.append(list(argv))
        out, rc = "", 0
        if argv[:2] == ["zfs", "list"]:
            rc = 0 if argv[-1] in self.datasets else 1
        elif argv[:2] == ["zfs", "get"]:
            prop, ds = argv[-2], argv[-1]
            out = self.props.get((ds, prop), str(3 * folder_writer.GIB) if prop == "volsize" else "-")
        elif argv[:2] == ["zfs", "clone"]:
            self.datasets.add(argv[-1])
            for i, a in enumerate(argv):
                if a == "-o":
                    k, v = argv[i + 1].split("=", 1)
                    self.props[(argv[-1], k)] = v
        elif argv[:2] == ["zfs", "set"]:
            k, v = argv[2].split("=", 1)
            self.props[(argv[3], k)] = v
        elif argv[:2] == ["zfs", "destroy"]:
            self.datasets.discard(argv[-1])
        if check and rc:
            raise subprocess.CalledProcessError(rc, argv)
        return subprocess.CompletedProcess(argv, rc, out, "")


class Jail:
    def __init__(self, log):
        self.log = log

    refuse = False

    def patch_drive(self, jail_id, drive_id, path_on_host, *, dataset, uid):
        self.log.append(("patch", jail_id, drive_id, path_on_host, dataset, uid))
        if self.refuse:
            raise vmlife.HostError("patch-drive-failed", "PATCH /drives/slot -> 400")


class Life:
    def __init__(self, log):
        self.run = ZfsHost()
        self.fc = Jail(log)
        self.rec = {"session": SESSION, "vmid": "fcs-4", "uid": 30004,
                    "disks": {"slot": "data/fc/session/run/fcs-4/slot"},
                    "folders": [{"org": "other", "folder_id": "x", "working_path": "/w/x"},
                                {"org": ORG, "folder_id": FID, "path": "/home/agent/shared/docs",
                                 "working_path": "/home/agent/shared/docs-work"}]}

    def find(self, session):
        return self.rec if session == SESSION else None


class Stream:
    def __init__(self, guest, op, body):
        self.guest, self.op, self.body = guest, op, body
        self.sent: list[dict] = []
        self.out = list(guest.files_out.get(body["path"], []))
        self.result = {"size": guest.declared.get(body["path"])}

    def send(self, rec, timeout=None):
        self.guest.timeouts.append(timeout)
        self.guest.now[0] += self.guest.tick
        self.sent.append(rec)

    def recv(self, timeout=None):
        self.guest.timeouts.append(timeout)
        self.guest.now[0] += self.guest.tick
        if self.guest.silent:
            raise GuestRefused("guest-timeout", f"no record from the guest in {timeout:.0f}s")
        if self.op == "files.put":
            data = b"".join(base64.b64decode(r.get("data_b64", "")) for r in self.sent)
            self.guest.files_in[self.body["path"]] = data
            return {"ok": True, "result": {"size": len(data)}}
        return self.out.pop(0) if self.out else None

    def close(self):
        pass


class Guest:
    def __init__(self, log):
        self.log = log
        self.refuse: dict[str, GuestRefused] = {}
        self.files_in: dict[str, bytes] = {}
        self.files_out: dict[str, list] = {}
        self.declared: dict[str, int] = {}
        self.timeouts: list = []
        self.silent = False
        self.now = [0.0]       # the writer's clock; each stream record advances it by tick
        self.tick = 0.0

    def request(self, session, op, body):
        self.log.append((op, body))
        if op in self.refuse:
            raise self.refuse[op]
        return {"dirty": True} if op == "slot.dirty" else {}

    def stream(self, session, op, body, timeout=None):
        self.timeouts.append(timeout)
        if op == "files.get" and body["path"] not in self.files_out:
            raise GuestRefused("not-found", body["path"])
        return Stream(self, op, body)


class Volumes:
    @staticmethod
    def dataset(genesis, folder_id):
        return f"data/fc/folders/{genesis[:12]}/{folder_id}"


@pytest.fixture
def fc():
    log: list = []
    life, guest = Life(log), Guest(log)
    return (folder_writer.FirecrackerWriterCopies(life, guest, Volumes(), clock=lambda: guest.now[0]),
            life, guest, log)


def test_create_clones_with_headroom_swaps_the_slot_and_mounts_it(fc):
    w, life, _guest, log = fc
    snap = f"data/fc/folders/{ORG[:12]}/{FID}@m{'a' * 16}"
    assert w.create(ORG, FID, SESSION, snap, "a" * 64, 7 * folder_writer.GIB) \
        == "/home/agent/shared/docs-work"
    clone = "data/fc/session/run/fcs-4/w-docs"
    (cmd,) = [c for c in life.run.calls if c[:2] == ["zfs", "clone"]]
    # origin volsize 3 GiB + max(10 GiB, 2 x 7 GiB)
    assert cmd == ["zfs", "clone", "-o", f"volsize={(3 + 14) * folder_writer.GIB}",
                   "-o", f"autonomy:base={'a' * 64}", snap, clone]
    assert log == [("patch", "fcs-4", "slot", "/w-docs", clone, 30004),
                   # rootfs, session, scratch, the guest and platform drives,
                   # two folders: the slot is /dev/vdh
                   ("slot.mount", {"device": "/dev/vdh",
                                   "path": "/home/agent/shared/docs-work",
                                   "commit_dir": "/home/agent/shared/docs-work-commit"})]
    assert w.base(ORG, FID, SESSION) == (True, "a" * 64)


def test_a_small_folders_clone_gets_ten_gib_of_headroom(fc):
    w, life, _g, _log = fc
    w.create(ORG, FID, SESSION, "s@m0", None, 1)
    (cmd,) = [c for c in life.run.calls if c[:2] == ["zfs", "clone"]]
    assert cmd[3] == f"volsize={13 * folder_writer.GIB}" and cmd[5] == "autonomy:base=-"
    assert w.base(ORG, FID, SESSION) == (True, None)


def test_create_of_an_existing_copy_only_mounts_it_again(fc):
    w, life, _g, log = fc
    w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)
    log.clear()
    w.create(ORG, FID, SESSION, None, "b" * 64, 0)
    assert [e[0] for e in log] == ["slot.mount"]
    assert len([c for c in life.run.calls if c[:2] == ["zfs", "clone"]]) == 1


def test_destroy_unmounts_then_swaps_back_then_destroys(fc):
    w, life, _g, log = fc
    w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)
    log.clear()
    assert w.destroy(ORG, FID, SESSION) is True
    assert log == [("slot.unmount", {}),
                   ("patch", "fcs-4", "slot", "/slot", "data/fc/session/run/fcs-4/slot", 30004)]
    assert life.run.calls[-1] == ["zfs", "destroy", "data/fc/session/run/fcs-4/w-docs"]
    assert w.base(ORG, FID, SESSION) == (False, None)


def test_a_guest_that_does_not_unmount_keeps_the_clone_attached(fc):
    w, life, guest, log = fc
    w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)
    log.clear()
    guest.refuse["slot.unmount"] = GuestRefused("busy", "target is busy")
    assert w.destroy(ORG, FID, SESSION) is False
    assert log == [("slot.unmount", {})]                       # no PATCH back (T3)
    assert "data/fc/session/run/fcs-4/w-docs" in life.run.datasets


def test_freeze_thaw_and_dirty_are_the_guests_slot_ops(fc):
    w, _l, _g, log = fc
    w.freeze(ORG, FID, SESSION)
    w.thaw(ORG, FID, SESSION)
    assert w.dirty(ORG, FID, SESSION) is True
    assert w.mark(ORG, FID, SESSION) is True
    assert log == [("slot.remount", {"mode": "ro"}), ("slot.remount", {"mode": "rw"}),
                   ("slot.dirty", {}), ("slot.mark", {})]


def test_a_guest_older_than_slot_mark_keeps_its_mark_and_the_commit_stands(fc):
    w, _l, guest, _log = fc
    guest.refuse["slot.mark"] = GuestRefused("unknown-op", "'slot.mark' is not served on port 5000")
    assert w.mark(ORG, FID, SESSION) is False


def test_place_base_puts_the_bundle_and_base_json_in_the_clones_commit_directory(fc, tmp_path):
    w, _l, guest, _log = fc
    src = tmp_path / "v1"
    src.mkdir()
    (src / "a.txt").write_text("one\n")
    indexes = folderkit.IndexStore(tmp_path / "index")
    manifest = folderkit.index_folder(src, indexes)
    w.place_base(ORG, FID, SESSION, indexes, manifest, 3)
    assert json.loads(guest.files_in["/run/folder-w/commit/base.json"]) \
        == {"manifest": manifest, "generation": 3}
    bundle = tmp_path / "got.bundle"
    bundle.write_bytes(guest.files_in["/run/folder-w/commit/base.bundle"])
    assert folderkit.IndexStore(tmp_path / "check").import_bundle(bundle) == manifest


def test_take_writes_the_guests_candidate_to_a_host_file(fc, tmp_path):
    w, _l, guest, _log = fc
    w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)
    data = b"delta" * 100_000
    guest.files_out["/run/folder-w/commit/candidate.delta"] = [
        {"data_b64": base64.b64encode(data[:300_000]).decode()},
        {"data_b64": base64.b64encode(data[300_000:]).decode()}, {"end": True}]
    out = w.take(ORG, FID, SESSION, tmp_path / "host" / "c.candidate")
    assert out.read_bytes() == data


def test_take_with_no_candidate_or_a_cut_stream_is_refused_and_leaves_no_file(fc, tmp_path):
    w, _l, guest, _log = fc
    w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)
    with pytest.raises(cand.CandidateRefused) as e:
        w.take(ORG, FID, SESSION, tmp_path / "c")
    assert e.value.code == "no_candidate"
    guest.files_out["/run/folder-w/commit/candidate.delta"] = [{"data_b64": "eA=="}]
    with pytest.raises(cand.CandidateRefused) as e:
        w.take(ORG, FID, SESSION, tmp_path / "c")
    assert e.value.code == "bad_candidate" and not (tmp_path / "c").exists()


CANDIDATE = "/run/folder-w/commit/candidate.delta"


def test_a_candidate_larger_than_its_writers_clone_is_refused(fc, tmp_path):
    """A1 (graph://11b8d0f1-4b0 §11 P1, T2): bounded by the clone's volsize."""
    w, life, guest, _log = fc
    w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)
    life.run.props[("data/fc/session/run/fcs-4/w-docs", "volsize")] = "1000"
    guest.files_out[CANDIDATE] = [{"data_b64": base64.b64encode(b"x" * 600).decode()}] * 2 + [{"end": True}]
    with pytest.raises(cand.CandidateRefused) as e:          # streamed past the size
        w.take(ORG, FID, SESSION, tmp_path / "c")
    assert e.value.code == "candidate_too_large" and not (tmp_path / "c").exists()
    guest.declared[CANDIDATE] = 1001                          # declared past it: nothing read
    guest.files_out[CANDIDATE] = []
    with pytest.raises(cand.CandidateRefused) as e:
        w.take(ORG, FID, SESSION, tmp_path / "c")
    assert e.value.code == "candidate_too_large" and not (tmp_path / "c").exists()
    guest.declared[CANDIDATE] = 1000                          # exactly the clone's size is taken
    guest.files_out[CANDIDATE] = [{"data_b64": base64.b64encode(b"y" * 1000).decode()}, {"end": True}]
    assert w.take(ORG, FID, SESSION, tmp_path / "c").read_bytes() == b"y" * 1000


def test_a_silent_guest_is_refused_guest_timeout_not_waited_on(fc, tmp_path):
    """F1 (graph://11b8d0f1-4b0 §11 P1): every stream record has a deadline."""
    w, _l, guest, _log = fc
    w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)
    guest.files_out[CANDIDATE] = [{"end": True}]
    guest.silent = True
    with pytest.raises(cand.CandidateRefused) as e:
        w.take(ORG, FID, SESSION, tmp_path / "c")
    assert e.value.code == "guest_timeout" and not (tmp_path / "c").exists()
    with pytest.raises(WriterCopyError, match="guest-timeout"):
        w.place_base(ORG, FID, SESSION, None, None, 0)
    assert set(guest.timeouts) == {folder_writer.STREAM_RECORD_TIMEOUT_S}


def test_a_guest_dripping_records_just_inside_each_deadline_meets_the_transfers(fc, tmp_path):
    """F1 (P1/T2): a whole take has a deadline, TRANSFER_BASE_S plus its limit
    at TRANSFER_MIN_BYTES_PER_S: a record every 9.9 s, each in time, staying
    under the clone's size, is refused once that is spent."""
    w, life, guest, _log = fc
    w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)
    life.run.props[("data/fc/session/run/fcs-4/w-docs", "volsize")] = "1000"
    guest.files_out[CANDIDATE] = [{"data_b64": base64.b64encode(b"x").decode()}] * 100 + [{"end": True}]
    guest.tick = 9.9
    with pytest.raises(cand.CandidateRefused) as e:
        w.take(ORG, FID, SESSION, tmp_path / "c")
    assert e.value.code == "guest_timeout" and not (tmp_path / "c").exists()
    deadline = folder_writer.TRANSFER_BASE_S + 1000 / folder_writer.TRANSFER_MIN_BYTES_PER_S
    assert guest.now[0] < deadline + 9.9                       # refused at the deadline, not after
    assert all(t <= folder_writer.STREAM_RECORD_TIMEOUT_S for t in guest.timeouts)
    assert min(guest.timeouts) < folder_writer.STREAM_RECORD_TIMEOUT_S   # the last wait is what is left


def test_a_put_to_a_dripping_guest_meets_the_transfers_deadline(fc):
    w, _l, guest, _log = fc
    guest.tick = 9.9
    data = b"z" * (10 * folder_writer.PUT_CHUNK)
    with pytest.raises(WriterCopyError, match="guest-timeout"):
        w._put(SESSION, "base.bundle", io.BytesIO(data), len(data))
    assert "/run/folder-w/commit/base.bundle" not in guest.files_in


def test_a_refused_patch_is_the_writers_error(fc):
    """§8.3: a refusal is {"error", "detail"}: a refused PATCH reaches the
    route as WriterCopyError (working_copy_failed), never a bare 500."""
    w, life, _g, _log = fc
    life.fc.refuse = True
    with pytest.raises(WriterCopyError, match="patch-drive-failed"):
        w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)


def test_a_session_whose_vm_does_not_mount_the_folder_has_no_copy(fc):
    w, life, _g, _log = fc
    life.rec["folders"] = []
    with pytest.raises(WriterCopyError):
        w.create(ORG, FID, SESSION, "s@m1", "b" * 64, 0)


# ---- the routes over the remote API ---------------------------------------------

def _dispatch(app, method, path, body=None, caller=None):
    from tools.dashboard import remote_api
    from tools.fleet.hostsvc.tests import test_session_api as tsa

    async def chunks():
        yield json.dumps(body).encode()

    async def go():
        payload = {"method": method, "path": path, "query": "",
                   "headers": {"content-type": "application/json"} if body is not None else {}}
        reply = await remote_api.dispatch(app, payload, caller or tsa._caller(),
                                          chunks() if body is not None else None)
        if isinstance(reply, dict):
            return reply
        messages = [m async for m in reply]
        return json.loads(messages[0])["result"]["status"], json.loads(b"".join(messages[1:]))

    return asyncio.run(go())


@pytest.fixture
def started(keys, tmp_path, host):
    """A VM session created through session_api, and its app with the
    folder routes over *host*'s HostFolders."""
    from tools.fleet.hostsvc import session_api
    from tools.fleet.hostsvc.tests import test_session_api as tsa

    life = tsa.FakeLife()
    service = session_api.SessionService(life, host_machine_pub=tsa.HOST,
                                         state_dir=str(tmp_path / "svc"),
                                         capacity=tsa.capacity_for(tmp_path))
    app = session_api.make_app(service, folders=host["folders"])
    assert tsa._create(app, tsa._launch(tsa._grant(keys)))[0] == 202
    return app, tsa


@pytest.fixture
def keys():
    """test_session_api's grant keys: its persona certifying its serving key."""
    import time as _time

    from tools.fleet.hostsvc.tests import test_session_api as tsa

    from tools.network.idkit import Subject, issue_cert
    now = int(_time.time())
    cert = issue_cert(tsa.PERSONA_KEY, tsa.SERVING_KEY.public_hex, scope=("fleet:sync",),
                      org=tsa.ORG, subject=Subject("persona", tsa.PERSONA_KEY.public_hex),
                      not_before=now - 60, not_after=now + 7 * 86_400)
    return tsa.SERVING_KEY, cert


def test_the_routes_answer_the_sessions_dashboard_for_its_organizations_folder(started, host):
    app, tsa = started
    base = f"/api/session/{tsa.SESSION}/folder/{tsa.ORG}/{FID}"
    assert tsa.ORG == ORG
    assert _dispatch(app, "GET", f"{base}/copy") == (200, {"has_copy": True,
                                                           "manifest": host["manifest"]})
    status, body = _dispatch(app, "POST", f"{base}/grant", {"head": host["manifest"]})
    assert (status, body["base"]) == (200, host["manifest"])
    status, body = _dispatch(app, "POST", f"{base}/grant", {"head": "f" * 64})
    assert status == 200        # idempotent: the existing copy
    status, body = _dispatch(app, "POST", f"{base}/begin", {})
    assert (status, body) == (200, {"commit_dir": "/home/agent/shared/docs-work-commit"})
    status, body = _dispatch(app, "POST", f"{base}/prepare", {"release": False})
    assert (status, body["error"]) == (422, "no_candidate") and set(body) == {"error", "detail"}


def test_a_writers_copy_failure_is_a_json_refusal(started, host, monkeypatch):
    app, tsa = started

    def refused(*a):
        raise folder_routes.WriterCopyError("slot: patch-drive-failed: PATCH /drives/slot -> 400")

    monkeypatch.setattr(host["copy"], "create", refused)
    status, body = _dispatch(app, "POST", f"/api/session/{tsa.SESSION}/folder/{ORG}/{FID}/grant",
                             {"head": host["manifest"]})
    assert status == 500 and body["error"] == "working_copy_failed" and "patch-drive-failed" in body["detail"]


def test_an_unexpected_failure_is_named_and_logged(started, host, monkeypatch, caplog):
    """auto-cfbfg (SJC-4 2026-11-30 09:07Z): a 1.5 GB prepare failed with a
    bare 500 and nothing in the log, so the session saw host_status_500. An
    unexpected exception is logged with its traceback and answered as the
    host's reason."""
    app, tsa = started

    def boom(*a):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(host["copy"], "create", boom)
    status, body = _dispatch(app, "POST", f"/api/session/{tsa.SESSION}/folder/{ORG}/{FID}/grant",
                             {"head": host["manifest"]})
    assert (status, body["error"]) == (500, "host_error")
    assert body["detail"].startswith("OSError: [Errno 28] No space left on device")
    assert any("shared folder grant" in r.getMessage() and r.exc_info for r in caplog.records)


def test_another_organizations_folder_or_another_dashboard_is_refused(started, host):
    app, tsa = started
    other = "genesis-" + "cd" * 28
    status, body = _dispatch(app, "GET", f"/api/session/{tsa.SESSION}/folder/{other}/{FID}/copy")
    assert (status, body["error"]) == (403, "grant-other-organization")
    status, _body = _dispatch(app, "GET", f"/api/session/{tsa.SESSION}/folder/{ORG}/{FID}/copy",
                              caller=tsa._caller(pub="b7" * 32))
    assert status == 403
    status, body = _dispatch(app, "GET", f"/api/session/{tsa.SESSION}/folder/{ORG}/{FID}/grant")
    assert (status, body["error"]) == (404, "no_such_verb")
    assert host["copy"].calls == []


# ---- guest_link.Stream's deadline (F1) ---------------------------------------------

def test_a_stream_with_a_timeout_refuses_a_silent_guest():
    import socket
    import threading

    from tools.fleet.hostsvc import guest_link

    host_end, guest_end = socket.socketpair()
    try:
        with pytest.raises(GuestRefused) as e:                 # no first reply
            guest_link.Stream(host_end, "files.get", {"path": "/x"}, timeout=0.2)
        assert e.value.code == guest_link.GUEST_TIMEOUT
    finally:
        guest_end.close()
    host_end, guest_end = socket.socketpair()

    def answer_then_go_quiet():
        guest_link.read(guest_end)
        guest_end.sendall(guest_link.encode({"ok": True, "end": False, "result": {"size": 3}}))

    t = threading.Thread(target=answer_then_go_quiet)
    t.start()
    try:
        stream = guest_link.Stream(host_end, "files.get", {"path": "/x"}, timeout=2)
        t.join()
        assert stream.result == {"size": 3}
        with pytest.raises(GuestRefused) as e:                 # no record after it
            stream.recv(timeout=0.2)
        assert e.value.code == guest_link.GUEST_TIMEOUT
        stream.close()
    finally:
        guest_end.close()


def test_a_guest_dribbling_one_record_is_refused_at_the_records_deadline():
    """F1: the deadline is the record's, across the recvs that assemble it,
    not each recv's: one byte a second never resets it."""
    import socket
    import threading
    import time as _time

    from tools.fleet.hostsvc import guest_link

    host_end, guest_end = socket.socketpair()
    stop = threading.Event()

    def guest():
        guest_link.read(guest_end)
        guest_end.sendall(guest_link.encode({"ok": True, "end": False, "result": {}}))
        for byte in guest_link.encode({"data_b64": "eHh4eHh4eHh4eHh4"}):
            if stop.wait(0.3):            # one byte every 0.3 s: 30+ bytes take ~10 s
                return
            try:
                guest_end.sendall(bytes([byte]))
            except OSError:
                return

    t = threading.Thread(target=guest)
    t.start()
    try:
        stream = guest_link.Stream(host_end, "files.get", {"path": "/x"}, timeout=2)
        began = _time.monotonic()
        with pytest.raises(GuestRefused) as e:
            stream.recv(timeout=1.0)
        took = _time.monotonic() - began
        assert e.value.code == guest_link.GUEST_TIMEOUT and took < 2.0
        stream.close()
    finally:
        stop.set()
        t.join()
        guest_end.close()


def test_a_writer_copy_held_across_a_host_service_restart_still_commits(host):
    """SJC-3, 2026-11-29: the holdings are in memory and the host service
    restarts on every update while VMs keep running; a lease held across it
    answered not_holder to every commit. The copy that exists is adopted
    with the base its clone records, and the commit goes through."""
    h = host
    call(h, "grant", {"head": h["manifest"]})
    h["folders"]._holdings.clear()                            # the restart
    # The session's next commit starts with begin, never another grant.
    begun = call(h, "begin")
    assert begun["commit_dir"].endswith("-commit")
    assert h["folders"]._holdings[(SESSION, ORG, FID)].base == h["manifest"]


def test_a_commit_lost_to_a_restart_leaves_no_frozen_copy_or_candidate(host):
    """auto-zpbpr: a restart between begin and prepare lost the thaw timer,
    so the session's copy stayed read-only and prepare answered not_begun;
    after prepare, the prepared commit was lost and its candidate stayed on
    the host. The adopted holding thaws the copy and removes the leftovers,
    and the session's command starts the commit again (folder_cmd)."""
    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")                                          # frozen
    root = h["folders"]._fdir(ORG, FID).root
    (root / "commits").mkdir(exist_ok=True)
    stale = root / "commits" / "c-0123456789abcdef.candidate"
    stale.write_bytes(b"lost")
    (root / "commit-staging").mkdir(exist_ok=True)
    h["folders"]._holdings.clear()                            # the restart
    before = list(h["copy"].calls)
    assert refused(h, "prepare").code == "not_begun"          # what the command sees
    assert h["copy"].calls[len(before):] == ["thaw"]          # thawed on adoption
    assert not stale.exists() and not (root / "commit-staging").exists()
    begun = call(h, "begin")                                  # the command starts again
    assert begun["commit_dir"].endswith("-commit")


def test_a_grant_after_a_restart_recovers_the_copy_too(host):
    """The dashboard grants again after the host service restarts (SJC-4
    2026-11-30 09:09:35): that adoption also thaws the copy and removes the
    lost commit's candidate. A repeated grant with the holding in memory
    does neither."""
    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    root = h["folders"]._fdir(ORG, FID).root
    (root / "commits").mkdir(exist_ok=True)
    stale = root / "commits" / "c-00000000000000aa.candidate"
    stale.write_bytes(b"lost")
    calls = len(h["copy"].calls)
    call(h, "grant", {"head": h["manifest"]})                 # holding in memory
    assert "thaw" not in h["copy"].calls[calls:] and stale.exists()
    h["folders"]._holdings.clear()                            # the restart
    calls = len(h["copy"].calls)
    call(h, "grant", {"head": h["manifest"]})
    assert "thaw" in h["copy"].calls[calls:] and not stale.exists()


def test_no_writer_copy_is_still_not_a_holder(host):
    h = host
    assert refused(h, "begin").code == "not_holder"


def test_a_long_processing_answers_processing_and_the_same_task_is_asked_again(host, monkeypatch):
    """auto-cfbfg (SJC-4 2026-11-30: 302 files took 31.5 s to process, past
    the dashboard's ~30 s forward bound, and the commit was abandoned): the
    host processes as a task; a call that waits PROCESS_WAIT_S without the
    result answers {state: processing}, and the next call joins the same
    task and gets the result. A processing that fails is kept and answered."""
    import time as _time
    from tools.fleet.hostsvc import folder_routes as fr

    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {})
    real = fr.candidate_mod.process
    monkeypatch.setattr(fr.candidate_mod, "process",
                        lambda *a, **kw: (_time.sleep(0.6), real(*a, **kw))[1])
    monkeypatch.setattr(fr, "PROCESS_WAIT_S", 0.2)
    body = {"commit_id": prepared["commit_id"]}

    async def go():
        first = await h["folders"].process(SESSION, ORG, FID, body)
        calls = 1
        out = first
        while out.get("state") == "processing":
            out = await h["folders"].process(SESSION, ORG, FID, body)
            calls += 1
        again = await h["folders"].process(SESSION, ORG, FID, body)   # kept, not redone
        return first, out, calls, again

    first, out, calls, again = run(go())
    assert first == {"state": "processing"} and calls >= 2
    assert out["delta_sha256"] == prepared["candidate_sha256"] and again == out
    assert h["folders"]._holdings[(SESSION, ORG, FID)].base == out["manifest_sha256"]


def test_a_failed_processing_is_answered_to_the_next_ask(host, monkeypatch):
    from tools.fleet.hostsvc import folder_routes as fr

    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {})

    def refuse(*a, **kw):
        import time as _time
        _time.sleep(0.4)
        raise fr.candidate_mod.CandidateRefused("candidate_mismatch", "not the candidate")

    monkeypatch.setattr(fr.candidate_mod, "process", refuse)
    monkeypatch.setattr(fr, "PROCESS_WAIT_S", 0.1)
    body = {"commit_id": prepared["commit_id"]}

    async def go():
        first = await h["folders"].process(SESSION, ORG, FID, body)
        await asyncio.sleep(0.6)
        try:
            await h["folders"].process(SESSION, ORG, FID, body)
        except fr.FolderRefused as exc:
            return first, exc
        return first, None

    first, exc = run(go())
    assert first == {"state": "processing"}
    assert exc is not None and (exc.code, exc.status) == ("candidate_mismatch", 422)


def test_an_abandon_during_processing_cancels_it_and_restores_the_base(host, monkeypatch):
    """SJC-4 2026-11-30 20:30-20:35: the dashboard dropped a commit the host
    was still processing; the host's task finished anyway and moved the
    copy's base to a version never published, so every later commit was
    refused head_changed. An abandon while processing cancels the task, the
    base stays the head's, and a new commit can begin."""
    import threading
    from tools.fleet.hostsvc import folder_routes as fr

    h = host
    call(h, "grant", {"head": h["manifest"]})
    call(h, "begin")
    edit(h["copy"])
    h["copy"].build()
    prepared = call(h, "prepare", {})
    entered, real = threading.Event(), fr.candidate_mod.process

    def slow(*a, **kw):
        entered.set()
        import time as _time
        _time.sleep(0.5)
        return real(*a, **kw)

    monkeypatch.setattr(fr.candidate_mod, "process", slow)
    monkeypatch.setattr(fr, "PROCESS_WAIT_S", 2.0)
    body = {"commit_id": prepared["commit_id"]}

    async def go():
        task = asyncio.create_task(h["folders"].process(SESSION, ORG, FID, body))
        while not entered.is_set():
            await asyncio.sleep(0.01)
        out = await h["folders"].abandon(SESSION, ORG, FID, body)
        try:
            await task
        except fr.FolderRefused:
            pass
        return out

    assert run(go()) == {}
    holding = h["folders"]._holdings[(SESSION, ORG, FID)]
    assert holding.base == h["manifest"] and holding.commit.state == "dropped"
    assert h["copy"].base_prop in (None, h["manifest"])        # never moved, or moved back
    assert call(h, "begin")["commit_dir"]                     # a new commit can begin


def test_a_commit_begun_right_after_a_publish_waits_for_its_head_row(host, monkeypatch):
    """auto-cfbfg: the head row of a version this host just published reaches
    it by fleet sync 1-20 s later; a commit begun meanwhile was refused
    head_changed though nothing else had changed. Begin waits for that row,
    and still refuses when it does not come or another head arrives."""
    import threading

    h = host
    monkeypatch.setattr(folder_routes, "HEAD_POLL_S", 0.05)
    _g, prepared, processed = commit_through(h)
    new = processed["manifest_sha256"]
    assert h["heads"][(ORG, FID)]["manifest_sha256"] != new        # not arrived yet
    timer = threading.Timer(0.3, lambda: h["heads"].__setitem__(
        (ORG, FID), {"generation": 2, "manifest_sha256": new}))
    timer.start()
    call(h, "begin")                                               # waited for it
    timer.join()
    assert h["folders"]._holdings[(SESSION, ORG, FID)].published is None


def test_a_published_head_that_never_arrives_is_still_refused(host, monkeypatch):
    h = host
    monkeypatch.setattr(folder_routes, "HEAD_POLL_S", 0.05)
    monkeypatch.setattr(folder_routes, "HEAD_ARRIVAL_S", 0.3)
    commit_through(h)
    assert refused(h, "begin").code == "head_changed"


def test_a_head_another_commit_moved_is_refused_without_waiting(host, monkeypatch):
    h = host
    monkeypatch.setattr(folder_routes, "HEAD_ARRIVAL_S", 30.0)
    call(h, "grant", {"head": h["manifest"]})
    h["heads"][(ORG, FID)] = {"generation": 2, "manifest_sha256": "e" * 64}
    started = time.time()
    assert refused(h, "begin").code == "head_changed"
    assert time.time() - started < 5
