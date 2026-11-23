"""Snapshot, delta, apply and catch-up against the pinned desync binary."""

from __future__ import annotations

import os
import random
import shutil
import sqlite3
from pathlib import Path

import pytest

from tools.network import folderkit
from tools.network.folderkit import FolderError, IndexStore, LocalDamage, apply, build_delta, snapshot, verify

try:
    folderkit.desync_path()
except folderkit.DesyncError as exc:  # not in the images yet
    pytest.skip(f"desync unavailable: {exc}", allow_module_level=True)



def _db(path: Path, rows: int, seed: int) -> None:
    rng = random.Random(seed)
    con = sqlite3.connect(path)
    con.execute("PRAGMA page_size=4096")
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, body TEXT)")
    con.execute("CREATE INDEX t_body ON t(body)")
    con.executemany("INSERT INTO t VALUES (?, ?)", ((i, rng.randbytes(300).hex()) for i in range(rows)))
    con.commit()
    con.close()


def _mutate_db(path: Path, seed: int, updates: int = 50, inserts: int = 200) -> None:
    rng = random.Random(seed)
    con = sqlite3.connect(path)
    (n,) = con.execute("SELECT max(id) FROM t").fetchone()
    for _ in range(updates):
        con.execute("UPDATE t SET body=? WHERE id=?", (rng.randbytes(300).hex(), rng.randrange(n)))
    con.executemany("INSERT INTO t VALUES (?, ?)", ((n + 1 + i, rng.randbytes(300).hex()) for i in range(inserts)))
    con.commit()
    con.close()


def _folder(root: Path) -> Path:
    root.mkdir(parents=True)
    _db(root / "graph.db", 6000, seed=1)
    (root / "notes").mkdir()
    for i in range(20):
        (root / "notes" / f"n{i:02}.md").write_text(f"note {i}\n" * (50 + i))
    (root / "empty").mkdir()
    (root / "zero.bin").write_bytes(b"")
    (root / "run.sh").write_text("#!/bin/sh\necho hi\n")
    os.chmod(root / "run.sh", 0o755)
    os.symlink("notes/n00.md", root / "latest")
    return root


def _tree(root: Path):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                out[rel] = ("link", os.readlink(p))
            elif p.is_dir():
                out[rel] = ("dir",)
            else:
                out[rel] = ("file", p.read_bytes(), os.stat(p).st_mode & 0o111 != 0)
    return out


@pytest.fixture
def world(tmp_path):
    writer = _folder(tmp_path / "writer")
    return tmp_path, writer, IndexStore(tmp_path / "w-idx")


def test_first_snapshot_joins_an_empty_machine(world):
    tmp, writer, widx = world
    snap = snapshot(writer, None, widx, tmp / "g1.obj")
    assert snap.delta_bytes == (tmp / "g1.obj").stat().st_size
    reader, ridx = tmp / "reader", IndexStore(tmp / "r-idx")
    result = apply(snap.delta.object.path, reader, None, ridx)
    assert result.head == snap.index
    assert _tree(reader) == _tree(writer)
    assert verify(reader, snap.index, ridx) == []
    assert not [p for p in os.listdir(reader) if p.startswith(".folderkit-")]
    assert not [p for p in os.listdir(tmp) if p.startswith(".folderkit-")]  # staging beside, removed


def test_unchanged_folder_has_an_empty_delta(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    g2 = snapshot(writer, g1.index, widx, tmp / "g2.obj")
    assert g2.unchanged and not g1.unchanged
    assert g2.delta.chunks == 0 and g2.delta.index_files == 0


def test_snapshot_over_a_read_only_writer_copy(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    _mutate_db(writer / "graph.db", seed=8)
    frozen = tmp / "frozen"
    shutil.copytree(writer, frozen, symlinks=True)
    for dirpath, dirnames, filenames in os.walk(frozen):
        for name in filenames:
            os.chmod(os.path.join(dirpath, name), 0o444 | (os.stat(os.path.join(dirpath, name)).st_mode & 0o111))
    for dirpath, _, _ in os.walk(frozen, topdown=False):
        os.chmod(dirpath, 0o555)
    try:
        before = _tree(frozen)
        g2 = snapshot(frozen, g1.index, widx, tmp / "g2.obj")
        assert _tree(frozen) == before
    finally:
        for dirpath, _, _ in os.walk(frozen):
            os.chmod(dirpath, 0o755)
    assert not g2.unchanged and g2.delta_bytes == (tmp / "g2.obj").stat().st_size


def test_chunk_size_is_the_constant(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    assert widx.manifest(g1.index)["chunk_kib"] == [4, 16, 64] == list(folderkit.CHUNK_KIB)
    db = next(e for e in widx.manifest(g1.index)["entries"] if e["path"] == "graph.db")
    assert widx.blob_index(db["index"]).avg_size == 16 * 1024
    # A generation chunked otherwise cannot be a base.
    from tools.network.folderkit.folder import _snapshot

    other = _snapshot(writer, None, IndexStore(tmp / "o-idx"), tmp / "o.obj", (16, 64, 256))
    oidx = IndexStore(tmp / "o-idx")
    with pytest.raises(FolderError):
        snapshot(writer, other.index, oidx, tmp / "g2.obj")


def test_folder_bytes_is_the_sum_of_file_sizes(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    total = sum(p.stat().st_size for p in writer.rglob("*") if p.is_file() and not p.is_symlink())
    assert widx.folder_bytes(g1.index) == total


def test_catch_up_generation_1_to_5_in_one_step(world):
    tmp, writer, widx = world
    gens = [snapshot(writer, None, widx, tmp / "g1.obj")]
    g1_copy = tmp / "g1-files"
    shutil.copytree(writer, g1_copy, symlinks=True)
    step_bytes = []
    for g in range(2, 6):
        _mutate_db(writer / "graph.db", seed=g)
        (writer / "notes" / f"n{g:02}.md").write_text(f"edited in {g}\n")
        if g == 3:
            os.rename(writer / "notes" / "n10.md", writer / "moved-n10.md")
            (writer / "new").mkdir()
            (writer / "new" / "f.txt").write_text("fresh\n")
        if g == 4:
            shutil.rmtree(writer / "empty")
            os.unlink(writer / "latest")
            os.symlink("moved-n10.md", writer / "latest")
        snap = snapshot(writer, gens[-1].index, widx, tmp / f"g{g}.obj")
        gens.append(snap)
        step_bytes.append(snap.delta_bytes)

    # The lagging machine has only generation-1 files and the generation-1 index.
    lagger, lidx = tmp / "lagger", IndexStore(tmp / "l-idx")
    apply(gens[0].delta.object.path, lagger, None, lidx)
    assert _tree(lagger) == _tree(g1_copy)

    # A holder of generation 5 (here the writer) builds "5 minus 1".
    jump = build_delta(writer, gens[-1].index, gens[0].index, widx, tmp / "1to5.obj")
    result = apply(jump.object.path, lagger, gens[0].index, lidx)
    assert result.head == gens[-1].index
    assert verify(lagger, gens[-1].index, lidx) == []
    assert _tree(lagger) == _tree(writer)
    # One jump never costs more than the steps it replaces.
    assert jump.bytes <= sum(step_bytes)
    # The moved file was rebuilt from its old copy: no chunk of it was sent.
    assert "moved-n10.md" in result.rebuilt
    assert "empty" in result.removed


def test_two_holders_build_identical_delta_bytes(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    _mutate_db(writer / "graph.db", seed=9)
    g2 = snapshot(writer, g1.index, widx, tmp / "g2.obj")
    # A second holder reaches generation 2 by applying, with its own index store.
    holder, hidx = tmp / "holder", IndexStore(tmp / "h-idx")
    apply(g1.delta.object.path, holder, None, hidx)
    apply(g2.delta.object.path, holder, g1.index, hidx)
    mine = build_delta(writer, g2.index, g1.index, widx, tmp / "mine.obj")
    theirs = build_delta(holder, g2.index, g1.index, hidx, tmp / "theirs.obj")
    assert mine.object.sha256 == theirs.object.sha256 == g2.delta.object.sha256
    whole_a = build_delta(writer, g2.index, None, widx, tmp / "wa.obj")
    whole_b = build_delta(holder, g2.index, None, hidx, tmp / "wb.obj")
    assert whole_a.object.sha256 == whole_b.object.sha256


def test_delta_from_another_base_is_refused(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    _mutate_db(writer / "graph.db", seed=2)
    g2 = snapshot(writer, g1.index, widx, tmp / "g2.obj")
    _mutate_db(writer / "graph.db", seed=3)
    g3 = snapshot(writer, g2.index, widx, tmp / "g3.obj")
    reader, ridx = tmp / "reader", IndexStore(tmp / "r-idx")
    apply(g1.delta.object.path, reader, None, ridx)
    with pytest.raises(FolderError):
        apply(g3.delta.object.path, reader, g1.index, ridx)
    assert verify(reader, g1.index, ridx) == []


def test_locally_damaged_seed_is_reported(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    reader, ridx = tmp / "reader", IndexStore(tmp / "r-idx")
    apply(g1.delta.object.path, reader, None, ridx)
    _mutate_db(writer / "graph.db", seed=4)
    g2 = snapshot(writer, g1.index, widx, tmp / "g2.obj")
    # Damage, same size, inside a chunk generation 2 reuses from the seed.
    db1 = next(e for e in ridx.manifest(g1.index)["entries"] if e["path"] == "graph.db")
    db2 = next(e for e in widx.manifest(g2.index)["entries"] if e["path"] == "graph.db")
    reused = set(widx.blob_index(db2["index"]).ids())
    offset = 0
    for cid, size in ridx.blob_index(db1["index"]).chunks:
        if cid in reused:
            break
        offset += size
    with open(reader / "graph.db", "r+b") as f:
        f.seek(offset + 100)
        f.write(os.urandom(64))
    with pytest.raises(LocalDamage):
        apply(g2.delta.object.path, reader, g1.index, ridx)
    # Recovery: join with nothing.
    whole = build_delta(writer, g2.index, None, widx, tmp / "whole.obj")
    apply(whole.object.path, reader, None, ridx)
    assert verify(reader, g2.index, ridx) == []


def test_offered_index_bundle_lets_a_holder_build_the_delta(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    lagger, lidx = tmp / "lagger", IndexStore(tmp / "l-idx")
    apply(g1.delta.object.path, lagger, None, lidx)
    _mutate_db(writer / "graph.db", seed=5)
    g2 = snapshot(writer, g1.index, widx, tmp / "g2.obj")
    # A holder that never kept the generation-1 index.
    holder, hidx = tmp / "holder", IndexStore(tmp / "h-idx")
    apply(build_delta(writer, g2.index, None, widx, tmp / "w.obj").object.path, holder, None, hidx)
    assert not hidx.has_index(g1.index)
    offered = lidx.bundle(g1.index, tmp / "offer.obj")
    assert hidx.import_bundle(offered.path) == g1.index
    d = build_delta(holder, g2.index, g1.index, hidx, tmp / "d.obj")
    assert d.object.sha256 == g2.delta.object.sha256
    apply(d.object.path, lagger, g1.index, lidx)
    assert verify(lagger, g2.index, lidx) == []


def test_steps_and_changed_files(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    reader, ridx = tmp / "reader", IndexStore(tmp / "r-idx")
    apply(g1.delta.object.path, reader, None, ridx)
    _mutate_db(writer / "graph.db", seed=6)
    os.rename(writer / "notes" / "n01.md", writer / "notes" / "renamed.md")
    g2 = snapshot(writer, g1.index, widx, tmp / "g2.obj")
    changed, deleted = folderkit.changed_files(g1.index, g2.index, widx)
    assert changed == ["graph.db", "notes/renamed.md"] and deleted == ["notes/n01.md"]

    # The folder service's own layout: staging beside the folder, not in it.
    delta = folderkit.unpack_delta(g2.delta.object.path, tmp / "staging" / "store", ridx)
    assert (delta.base, delta.head) == (g1.index, g2.index)
    staged = folderkit.extract(delta.head, g1.index, reader, delta.store, tmp / "staging" / "files", ridx)
    assert sorted(staged.files) == changed
    assert verify(reader, g1.index, ridx) == []  # extract leaves the folder alone
    folderkit.swap_in(staged, reader, ridx)
    assert verify(reader, g2.index, ridx) == []
    assert _tree(reader) == _tree(writer)


def test_remove_manifest_keeps_shared_blob_indexes(world):
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    _mutate_db(writer / "graph.db", seed=7)
    g2 = snapshot(writer, g1.index, widx, tmp / "g2.obj")
    freed = widx.remove_manifest(g1.index, keep=[g2.index])
    assert freed > 0 and not widx.has_manifest(g1.index)
    assert widx.has_index(g2.index)  # the unchanged notes' blob indexes survived
    with pytest.raises(FolderError):
        widx.remove_manifest(g2.index, keep=[g2.index])


def test_apply_never_changes_an_existing_file_in_place(world):
    """Only new-file-then-rename and unlink touch the machine copy.

    Every file of the reader is hard-linked into a "lower" first, as an
    overlay lower would be; after applying, every lower file still has
    its old bytes and mode, and an unchanged file keeps its inode.
    """
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    reader, ridx = tmp / "reader", IndexStore(tmp / "r-idx")
    apply(g1.delta.object.path, reader, None, ridx)

    _mutate_db(writer / "graph.db", seed=11)
    (writer / "notes" / "n03.md").write_text("rewritten\n")
    os.chmod(writer / "run.sh", 0o644)  # exec bit only
    os.unlink(writer / "notes" / "n04.md")
    os.rename(writer / "notes" / "n05.md", writer / "n05-moved.md")
    g2 = snapshot(writer, g1.index, widx, tmp / "g2.obj")

    lower = tmp / "lower"
    before = {}
    for path in sorted(p for p in reader.rglob("*") if p.is_file() and not p.is_symlink()):
        rel = path.relative_to(reader).as_posix()
        link = lower / rel
        link.parent.mkdir(parents=True, exist_ok=True)
        os.link(path, link)
        st = path.stat()
        before[rel] = (link.read_bytes(), st.st_mode, st.st_ino, st.st_mtime_ns)

    result = apply(g2.delta.object.path, reader, g1.index, ridx)
    assert {"graph.db", "notes/n03.md", "run.sh", "n05-moved.md"} <= set(result.rebuilt)
    assert verify(reader, g2.index, ridx) == []
    assert not os.stat(reader / "run.sh").st_mode & 0o111

    for rel, (data, mode, ino, mtime) in before.items():
        st = (lower / rel).stat()
        assert (lower / rel).read_bytes() == data, rel
        assert (st.st_mode, st.st_mtime_ns) == (mode, mtime), rel
    assert os.stat(reader / "notes" / "n00.md").st_ino == before["notes/n00.md"][2]  # kept, not rewritten
    assert os.stat(reader / "graph.db").st_ino != before["graph.db"][2]  # replaced by rename


def test_machine_on_a_lost_commit_catches_up_to_the_winner(world):
    """Concurrent commits (design case 3): B applied a commit that lost.

    Its manifest is no ancestor of the winning head; the holder builds
    "winner minus B's manifest" from the index B offers, and B ends at
    the winner.
    """
    tmp, writer, widx = world
    g1 = snapshot(writer, None, widx, tmp / "g1.obj")
    other = tmp / "other"
    shutil.copytree(writer, other, symlinks=True)
    oidx = IndexStore(tmp / "o-idx")
    oidx.import_bundle(widx.bundle(g1.index, tmp / "b1.obj").path)

    _mutate_db(writer / "graph.db", seed=21)
    winner = snapshot(writer, g1.index, widx, tmp / "win.obj")
    _mutate_db(other / "graph.db", seed=22)
    (other / "notes" / "only-on-b.md").write_text("lost\n")
    loser = snapshot(other, g1.index, oidx, tmp / "lose.obj")
    assert loser.index != winner.index

    lagger, lidx = tmp / "b", IndexStore(tmp / "b-idx")
    apply(g1.delta.object.path, lagger, None, lidx)
    apply(loser.delta.object.path, lagger, g1.index, lidx)
    assert not widx.has_index(loser.index)
    widx.import_bundle(lidx.bundle(loser.index, tmp / "offer.obj").path)
    d = build_delta(writer, winner.index, loser.index, widx, tmp / "fix.obj")
    apply(d.object.path, lagger, loser.index, lidx)
    assert verify(lagger, winner.index, lidx) == []
    assert not (lagger / "notes" / "only-on-b.md").exists()


# ── what a peer or a session can put in a manifest or a delta (review of
#    418597963, blockers 1 and 2) ────────────────────────────────────────


def _manifest(entries):
    return {"format": "autonomy.folder.index/1", "digest": "sha256",
            "chunk_kib": [4, 16, 64], "entries": entries}


def _file(path):
    return {"path": path, "type": "file", "exec": False, "size": 1,
            "sha256": "a" * 64, "index": "b" * 64}


def test_a_manifest_with_a_path_below_a_symlink_is_refused():
    with pytest.raises(FolderError, match="not inside a directory"):
        folderkit.check_manifest(_manifest([
            {"path": "a", "type": "symlink", "target": "../../../.."},
            _file("a/x"),
        ]))


def test_a_manifest_with_a_path_whose_directory_it_does_not_list_is_refused():
    # The directory could be a symlink left by an older generation.
    with pytest.raises(FolderError, match="not inside a directory"):
        folderkit.check_manifest(_manifest([_file("a/x")]))
    with pytest.raises(FolderError, match="not inside a directory"):
        folderkit.check_manifest(_manifest([_file("a"), _file("a/x")]))
    folderkit.check_manifest(_manifest([{"path": "a", "type": "dir"}, _file("a/x")]))


def test_a_malformed_manifest_entry_is_refused_not_a_crash():
    for entries in ([{"type": "file"}], ["x"], None,
                    [{"path": "s", "type": "symlink"}],
                    [{"path": "f", "type": "file", "sha256": "a" * 64, "index": "b" * 64}]):
        with pytest.raises(FolderError):
            folderkit.check_manifest(_manifest(entries))


def test_a_delta_carrying_such_a_manifest_changes_nothing(tmp_path):
    """The path a peer's catch-up delta or a session's candidate takes."""
    from tools.network.folderkit import pack
    from tools.network.idkit import canonical_json

    outside = tmp_path / "outside"
    outside.mkdir()
    manifest = canonical_json(_manifest([
        {"path": "a", "type": "symlink", "target": str(outside)},
        _file("a/x"),
    ]))
    head = folderkit.folder.sha256_bytes(manifest)
    obj = tmp_path / "evil.delta"
    pack.pack({"delta.json": canonical_json({"format": "autonomy.folder.delta/1",
                                             "base": None, "head": head}),
               "manifest.json": manifest}, obj)
    folder = tmp_path / "folder"
    indexes = IndexStore(tmp_path / "index")
    with pytest.raises((FolderError, folderkit.PackError)):
        apply(obj, folder, None, indexes)
    assert list(outside.iterdir()) == [] and not (folder / "a").exists()
    assert not indexes.has_manifest(head)


def test_a_directory_replaced_by_a_symlink_does_not_delete_through_it(tmp_path):
    """Generation 1 has d/x; generation 2 makes d a symlink to a directory
    outside that also holds an x. Removing the old d/x must not follow it."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x").write_text("not this folder's file\n")
    indexes = IndexStore(tmp_path / "index")

    writer = tmp_path / "writer"
    (writer / "d").mkdir(parents=True)
    (writer / "d" / "x").write_text("generation 1\n")
    g1 = snapshot(writer, None, indexes, tmp_path / "g1.delta")
    reader = tmp_path / "reader"
    apply(g1.delta.object.path, reader, None, indexes)

    shutil.rmtree(writer / "d")
    os.symlink(str(outside), writer / "d")
    g2 = snapshot(writer, g1.index, indexes, tmp_path / "g2.delta")
    apply(g2.delta.object.path, reader, g1.index, indexes, expect_head=g2.index)

    assert (reader / "d").is_symlink()
    assert (outside / "x").read_text() == "not this folder's file\n"
    assert verify(reader, g2.index, indexes) == []


def test_a_delta_that_leads_to_another_head_than_expected_is_refused(tmp_path):
    """A holder answers the head's name with a delta to some other content:
    the folder and the index store are left as they were."""
    indexes = IndexStore(tmp_path / "index")
    writer = tmp_path / "writer"
    writer.mkdir()
    (writer / "a.txt").write_text("generation 1\n")
    g1 = snapshot(writer, None, indexes, tmp_path / "g1.delta")
    reader, reader_indexes = tmp_path / "reader", IndexStore(tmp_path / "reader-index")
    apply(g1.delta.object.path, reader, None, reader_indexes, expect_head=g1.index)

    (writer / "a.txt").write_text("what the head row names\n")
    real = snapshot(writer, g1.index, indexes, tmp_path / "real.delta")
    (writer / "a.txt").write_text("what a bad holder sends\n")
    other = snapshot(writer, g1.index, indexes, tmp_path / "other.delta")
    assert other.index != real.index

    with pytest.raises(FolderError, match="not to the expected"):
        apply(other.delta.object.path, reader, g1.index, reader_indexes, expect_head=real.index)
    assert (reader / "a.txt").read_text() == "generation 1\n"
    assert not reader_indexes.has_manifest(other.index)
    apply(real.delta.object.path, reader, g1.index, reader_indexes, expect_head=real.index)
    assert (reader / "a.txt").read_text() == "what the head row names\n"


def test_only_a_sha256_names_an_index_file(tmp_path):
    indexes = IndexStore(tmp_path / "index")
    for name in ("../../etc/passwd", "A" * 64, "a" * 63, "", None):
        with pytest.raises(FolderError):
            indexes.manifest_path(name)
        with pytest.raises(FolderError):
            indexes.file_index_path(name)
