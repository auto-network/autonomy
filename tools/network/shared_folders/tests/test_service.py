"""The folder service over real folderkit/desync, with an in-memory transfer
network standing in for RaptorQ until it lands (graph://0fba493b-78d v6,
"Synchronization and the folder service", "Delta objects and indexes",
"Concurrent commits")."""
from __future__ import annotations

import asyncio
import hashlib
import os
import random
import shutil
from pathlib import Path

import pytest

from tools.network import folderkit

try:
    folderkit.desync_path()
except folderkit.DesyncError as exc:  # not in the images yet
    pytest.skip(f"desync unavailable: {exc}", allow_module_level=True)

from tools.network.shared_folders import state as st
from tools.network.shared_folders.arrival import Arrival
from tools.network.shared_folders.interfaces import (
    Progress,
    SourceProgress,
    UnavailableTransfer,
)
from tools.network.shared_folders.service import CATCH_UP_PREFIX, FolderService

ORG, FID = "autonomy", "librarian-db"


class Network:
    """Machines, seeded objects, and who fetched what from whom."""

    def __init__(self):
        self.services: dict[str, FolderService] = {}
        self.objects: dict[str, Path] = {}
        self.idle: dict[str, list] = {}
        self.fetches: list[tuple[str, tuple[str, ...], int, str]] = []
        self.asked = 0

    def pulls_finished(self):
        """Every puller is done: the transfer layer reports idle objects."""
        for callbacks in list(self.idle.values()):
            for callback in callbacks:
                if callback:
                    callback()
        self.idle.clear()


class FakeTransfer:
    def __init__(self, net: Network, machine: str):
        self.net, self.machine = net, machine

    async def ask_holders(self, request):
        self.net.asked += 1
        replies = []
        for name, service in sorted(self.net.services.items()):
            if name != self.machine:
                replies.append(await service.handle_delta_request(request, self.machine))
        return replies

    async def offer(self, path):
        return self.seed(path)

    def seed(self, path, *, on_idle=None):
        object_id = st.sha256_file(Path(path))
        self.net.objects[object_id] = Path(path)
        self.net.idle.setdefault(object_id, []).append(on_idle)
        return object_id

    def unseed(self, object_id):
        self.net.objects.pop(object_id, None)

    async def fetch(self, object_id, holders, out, on_progress):
        src = self.net.objects[object_id]
        size = src.stat().st_size
        self.net.fetches.append((self.machine, tuple(holders), size, object_id))
        shutil.copyfile(src, out)
        on_progress(Progress(size, size, [SourceProgress(h, "direct", size // len(holders))
                                          for h in holders]))


def _db_file(path: Path, rows: int, seed: int) -> None:
    rng = random.Random(seed)
    path.write_bytes(b"".join(rng.randbytes(300) for _ in range(rows)))


class Machine:
    def __init__(self, net: Network, root: Path, name: str, head_box: dict):
        self.name, self.net, self.root = name, net, root
        self.published = []
        self.kept = True
        self.head_box = head_box
        self.service = FolderService(
            transfer=FakeTransfer(net, name), root=root / name, machine=name,
            read_head=lambda org, fid: self.head_box.get("head"),
            kept=lambda: {(ORG, FID): None} if self.kept else {},
            publish=lambda topic, data: self.published.append((topic, data)),
        )
        self.dir = st.FolderDir(root / name / ORG / FID)
        net.services[name] = self.service

    def commit(self, generation: int, mutate, *, at: int | None = None) -> dict:
        """Play the commit on this machine's host (v6 "Commit"): the writer's
        copy is a copy of the machine copy; snapshot it against the head;
        hand the commit delta to this machine's service; write the head row.
        The machine copy itself is changed only by the service's apply."""
        work = self.root / f"{self.name}-writer-{generation}"
        shutil.rmtree(work, ignore_errors=True)
        if self.dir.current.exists():
            shutil.copytree(self.dir.current, work, symlinks=True)
        else:
            work.mkdir(parents=True)
        mutate(work)
        local = self.dir.read_state()
        parent = local.manifest_sha256 if local else None
        out = self.root / f"{self.name}-commit-{generation}.obj"
        manifest = folderkit.snapshot(work, parent, self.dir.indexes(), out).index
        self.service.adopt_commit_delta(ORG, FID, parent, manifest, out)
        head = {"generation": generation, "manifest_sha256": manifest,
                "committed_at": at if at is not None else generation,
                "delta_sha256": st.sha256_file(out), "delta_bytes": out.stat().st_size,
                "folder_bytes": sum(p.stat().st_size for p in work.rglob("*") if p.is_file())}
        self.head_box["head"] = head
        return head

    async def sync(self):
        """As the head row's arrival would: queue the folder, then a pass."""
        self.service._loop = asyncio.get_running_loop()
        self.service._enqueue(Arrival(frozenset({FID}), frozenset(), False, "sync"))
        await self.service.run_once()

    def files(self) -> dict[str, bytes]:
        root = self.dir.current
        return {p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*")) if p.is_file()}

    def deltas(self) -> list[str]:
        return sorted(p.name for p in self.dir.deltas.iterdir()) if self.dir.deltas.is_dir() else []


@pytest.fixture
def world(tmp_path):
    net = Network()
    head: dict = {}
    a = Machine(net, tmp_path, "A", head)
    b = Machine(net, tmp_path, "B", head)
    return net, head, a, b, tmp_path


def _gen1(folder: Path):
    _db_file(folder / "lib.db", 4000, 1)
    (folder / "notes").mkdir()
    for i in range(20):
        (folder / "notes" / f"{i}.txt").write_text(f"note {i}\n" * 50)


def _page(offset: int):
    def change(folder: Path):
        with open(folder / "lib.db", "r+b") as fh:      # the writer's copy
            fh.seek(offset)
            fh.write(os.urandom(4096))
    return change


def run(coro):
    return asyncio.run(coro)


def test_the_committing_machine_applies_its_own_commit_without_the_network(world):
    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    assert net.asked == 0 and a.dir.read_state().generation == 1
    assert (a.dir.current / "notes" / "3.txt").exists()


def test_one_generation_behind_pulls_the_commit_delta_by_its_name(world):
    net, head, a, b, tmp = world
    c = Machine(net, tmp, "C", head)
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    run(c.sync())
    h2 = a.commit(2, _page(600_000))
    run(a.sync())
    net.fetches.clear()
    run(b.sync())
    run(c.sync())
    # Both pull the object the head row names; once B has it, B serves it too.
    assert [f[3] for f in net.fetches] == [h2["delta_sha256"]] * 2
    assert net.fetches[0][1] == ("A",) and net.fetches[1][1] == ("A", "B")
    assert b.files() == c.files() == a.files()


def test_a_commit_delta_is_kept_until_the_next_commit_replaces_it(world):
    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    h2 = a.commit(2, _page(10_000))
    run(a.sync())
    run(b.sync())
    (kept,) = b.deltas()                       # the 1→2 commit delta
    assert kept.endswith(h2["manifest_sha256"])
    h3 = a.commit(3, _page(20_000))
    run(a.sync())
    run(b.sync())
    (kept,) = b.deltas()                       # 1→2 replaced by 2→3
    assert kept.endswith(h3["manifest_sha256"])
    assert a.deltas() == b.deltas()


def test_several_generations_behind_is_one_catch_up_kept_only_while_pulled(world):
    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    whole = net.fetches[-1][2]
    for generation, offset in ((2, 100_000), (3, 400_000), (4, 900_000)):
        a.commit(generation, _page(offset))
        run(a.sync())
    net.fetches.clear()
    run(b.sync())
    assert b.files() == a.files() and b.dir.read_state().generation == 4
    (fetch,) = net.fetches                     # generations 2 and 3 never moved
    # 4 KiB pages at three places, each costing its 16 KiB-average chunk.
    assert fetch[2] < whole / 4, (fetch[2], whole)
    # A built a catch-up delta for B; it lives only while it is pulled.
    assert any(n.startswith(CATCH_UP_PREFIX) for n in a.deltas())
    net.pulls_finished()
    assert not any(n.startswith(CATCH_UP_PREFIX) for n in a.deltas())
    assert len(a.deltas()) == 1                # the 3→4 commit delta stays
    assert b.deltas() == []                    # the puller keeps no catch-up


def test_two_machines_behind_at_the_same_generation_share_one_catch_up(world):
    net, head, a, b, tmp = world
    c = Machine(net, tmp, "C", head)
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    run(c.sync())
    for generation in (2, 3):
        a.commit(generation, _page(generation * 50_000))
        run(a.sync())
    net.fetches.clear()
    run(b.sync())
    run(c.sync())
    assert len({f[3] for f in net.fetches}) == 1    # the same bytes, one name
    assert b.files() == c.files() == a.files()


def _cut_off(machine: Machine, head: dict) -> dict:
    """Give *machine* its own view of the head row, as when it cannot reach
    the others; returns that view."""
    private = {"head": dict(head["head"])}
    machine.head_box = private
    return private


def test_the_newest_head_wins_even_with_a_lower_generation(world):
    """v6 "Concurrent commits" case 4: A commits 2 and 3 while cut off from
    B, which commits its own 2 later; B's row is the newest and wins. A
    follows it by manifest, although its number is lower."""
    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    _cut_off(b, head)
    a.commit(2, _page(10_000), at=100)
    run(a.sync())
    a.commit(3, _page(20_000), at=110)
    run(a.sync())
    winner = b.commit(2, lambda f: (f / "notes" / "1.txt").write_text("B's change\n"), at=200)
    run(b.sync())
    head["head"] = winner                      # the sync loop settles on the newest
    b.head_box = head
    run(a.sync())
    assert a.files() == b.files()
    state = a.dir.read_state()
    assert (state.manifest_sha256, state.generation) == (winner["manifest_sha256"], 2)


def test_a_head_with_the_same_number_and_another_manifest_is_followed(world):
    """v6 "Concurrent commits" case 3: two different generation-2 heads; B
    applied the one that loses and pulls a catch-up given its manifest."""
    net, head, a, b, tmp = world
    c = Machine(net, tmp, "C", head)
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    run(c.sync())
    _cut_off(c, head)
    lost = a.commit(2, _page(10_000), at=100)
    run(a.sync())
    run(b.sync())
    assert b.dir.read_state().manifest_sha256 == lost["manifest_sha256"]
    winner = c.commit(2, lambda f: (f / "notes" / "2.txt").write_text("C's change\n"), at=200)
    run(c.sync())
    head["head"] = winner
    c.head_box = head
    run(b.sync())
    run(a.sync())
    assert a.files() == b.files() == c.files()
    assert b.dir.read_state().manifest_sha256 == winner["manifest_sha256"]


def test_a_holder_without_my_manifest_takes_it_when_offered(world):
    net, head, a, b, _ = world
    h1 = a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    h2 = a.commit(2, _page(10_000))
    run(a.sync())
    h3 = a.commit(3, _page(30_000))
    run(a.sync())
    a.dir.indexes().remove_manifest(h1["manifest_sha256"],
                                    keep=[h2["manifest_sha256"], h3["manifest_sha256"]])
    run(b.sync())
    assert b.files() == a.files()
    assert a.dir.indexes().has_index(h1["manifest_sha256"])   # A kept the offered index


def test_local_damage_falls_back_to_pulling_the_whole_folder(world):
    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    with open(b.dir.current / "lib.db", "r+b") as fh:   # damage B's copy, in a
        fh.seek(100)                                       # chunk the delta lacks
        fh.write(b"\0" * 64)
    (b.dir.current / "stray.txt").write_text("not in any index")
    # desync refuses a damaged seed: the next generation changes lib.db.
    a.commit(2, _page(600_000))
    run(a.sync())
    run(b.sync())
    assert b.files() == a.files()
    assert b.dir.read_state().generation == 2


def test_status_is_published_in_the_screens_shape(world):
    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    assert {topic for topic, _ in b.published} == {"shared-folder.changed"}
    states = [data["folder"]["local"]["state"] for _, data in b.published]
    assert states[-2:] == ["syncing", "current"]
    assert all(data["org"] == ORG and data["folder"]["id"] == FID for _, data in b.published)
    assert b.service.local_status(ORG)[FID] == {"state": "current", "generation": 1,
                                                 "head_generation": 1}


def test_progress_only_moves_forward_and_counts_peers(world):
    net, head, a, b, _ = world
    service = b.service
    folder = service._folder(ORG, FID)
    from tools.network.shared_folders.service import _Transfer
    folder.state, folder.transfer = "syncing", _Transfer(1, 0.0)
    service._progress(folder, Progress(50, 100, [SourceProgress("A", "lan", 30),
                                                 SourceProgress("C", "relay", 20)]))
    service._progress(folder, Progress(40, 90, []))
    transfer = service.local_status(ORG)[FID]["transfer"]
    assert (transfer["received_bytes"], transfer["total_bytes"], transfer["peers"]) == (50, 100, 2)
    assert "sources" not in transfer           # v6: a count of peers, no list


def test_a_folder_no_workspace_here_uses_is_not_kept(world):
    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    b.kept = False
    b.service._kept_dirty = True
    run(b.sync())
    assert b.service.local_status(ORG)[FID]["state"] == "not_kept"


def test_without_the_transfer_layer_the_status_says_so(tmp_path):
    head = {"generation": 1, "manifest_sha256": "a" * 64, "committed_at": 1,
            "delta_sha256": "b" * 64, "delta_bytes": 1, "folder_bytes": 1}
    service = FolderService(transfer=UnavailableTransfer(), root=tmp_path, machine="B",
                            read_head=lambda o, f: head, kept=lambda: {(ORG, FID): None})
    run(service.run_once())
    status = service.local_status(ORG)[FID]
    assert status["state"] == "failed" and status["reason"] == "transfer_unavailable"


def test_the_screen_reaches_this_machines_service_in_process(world):
    from tools.network.shared_folders import service as service_mod

    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    assert service_mod.machine_local_status(ORG) is None      # not running here
    service_mod.install_dashboard_service(b.service)
    try:
        assert service_mod.dashboard_service() is b.service
        assert service_mod.machine_local_status(ORG)[FID]["state"] == "current"
    finally:
        service_mod.install_dashboard_service(None)


def test_old_manifests_are_kept_up_to_sixteen_times_the_current_one(tmp_path):
    fdir = st.FolderDir(tmp_path / "f")
    fdir.current.mkdir(parents=True)
    shas = []
    for generation in range(40):
        (fdir.current / "a.txt").write_text(f"generation {generation}\n")
        shas.append(folderkit.index_folder(fdir.current, fdir.indexes()))
        os.utime(fdir.indexes().manifest_path(shas[-1]), (generation, generation))
    removed = st.retain_manifests(fdir, shas[-1])
    indexes = fdir.indexes()
    budget = 16 * indexes.index_bytes(shas[-1])
    left = [s for s in shas[:-1] if indexes.has_index(s)]
    assert sum(indexes.index_bytes(s) for s in left) <= budget
    assert removed and set(removed) == set(shas[:-1]) - set(left)
    assert left == shas[-1 - len(left):-1]     # the newest old ones survive


# ── the machine copy changes only by rename-into-place or unlink ────────────
#
# A writer's overlay working copy uses a hard-link copy of current/ as its
# lower (v6 component 4). Any in-place write, truncate, chmod or touch of a
# file in current/ would change that lower under the writer. Every path that
# changes the copy is exercised below with such a lower taken first; the
# lower must come out byte-, mode-, mtime- and inode-identical.

def _hardlink_lower(machine: Machine, name: str) -> Path:
    lower = machine.dir.root / "lowers" / name
    for src in sorted(machine.dir.current.rglob("*")):
        dst = lower / src.relative_to(machine.dir.current)
        if src.is_dir() and not src.is_symlink():
            dst.mkdir(parents=True, exist_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.link(src, dst, follow_symlinks=False)
    return lower


def _fingerprint(lower: Path) -> dict:
    out = {}
    for path in sorted(lower.rglob("*")):
        if path.is_file() and not path.is_symlink():
            info = path.stat()
            out[path.relative_to(lower).as_posix()] = (
                hashlib.sha256(path.read_bytes()).hexdigest(), info.st_mode,
                info.st_mtime_ns, info.st_size, info.st_ino)
    return out


def test_no_path_changes_a_file_of_the_machine_copy_in_place(world, tmp_path):
    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())

    # 1. catching up, and 2. applying this machine's own commit: changed,
    #    removed, newly executable and added files
    lower_b, lower_a = _hardlink_lower(b, "catch-up"), _hardlink_lower(a, "own-commit")
    before_b, before_a = _fingerprint(lower_b), _fingerprint(lower_a)

    def change(folder):
        _page(4096)(folder)
        (folder / "notes" / "7.txt").unlink()
        os.chmod(folder / "notes" / "8.txt", 0o755)
        (folder / "notes" / "new.txt").write_text("added\n")

    a.commit(2, change)
    run(a.sync())
    run(b.sync())
    assert b.files() == a.files()
    assert _fingerprint(lower_b) == before_b
    assert _fingerprint(lower_a) == before_a

    # 3. serving: A builds a whole-folder object for C while a lower of A exists
    lower_a = _hardlink_lower(a, "serving")
    before_a = _fingerprint(lower_a)
    c = Machine(net, tmp_path, "C", head)
    run(c.sync())
    assert _fingerprint(lower_a) == before_a

    # 4. damage recovery: a pull of the whole folder over a damaged copy
    with open(b.dir.current / "notes" / "1.txt", "r+b") as fh:   # the test's act
        fh.write(b"damaged")
    lower_b = _hardlink_lower(b, "damage")
    before_b = _fingerprint(lower_b)
    a.commit(3, lambda folder: (folder / "notes" / "1.txt").write_text("g3\n"))
    run(a.sync())
    run(b.sync())
    assert b.files() == a.files()
    assert _fingerprint(lower_b) == before_b


def test_the_fingerprint_catches_an_in_place_write(world):
    """The guard above is only worth something if it fails on the defect."""
    net, head, a, b, _ = world
    a.commit(1, _gen1)
    run(a.sync())
    run(b.sync())
    lower = _hardlink_lower(b, "probe")
    before = _fingerprint(lower)
    with open(b.dir.current / "notes" / "0.txt", "r+b") as fh:
        fh.write(b"X")
    assert _fingerprint(lower) != before
    os.chmod(b.dir.current / "notes" / "1.txt", 0o600)
    assert _fingerprint(lower) != before
