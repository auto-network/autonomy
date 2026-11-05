"""Deterministic pack: same files → same bytes, whatever order and time."""

from __future__ import annotations

import io
import os
import random
import tarfile
from pathlib import Path

import pytest

from tools.network.folderkit import pack


def _chunk_names(rng: random.Random, n: int):
    for _ in range(n):
        cid = "%064x" % rng.getrandbits(256)
        yield f"{cid[:4]}/{cid}.cacnk", rng.randbytes(rng.randint(0, 5000))


def _write_store(root: Path, files, order_seed: int, mtime: int) -> None:
    items = list(files)
    random.Random(order_seed).shuffle(items)
    for name, data in items:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.chmod(path, random.Random(name).choice([0o600, 0o644, 0o664]))
        os.utime(path, (mtime, mtime))


def test_same_chunks_written_differently_pack_identically(tmp_path):
    files = list(_chunk_names(random.Random(1), 200))
    a, b = tmp_path / "a", tmp_path / "b"
    _write_store(a, files, order_seed=1, mtime=1_000_000)
    _write_store(b, files, order_seed=2, mtime=2_000_000_000)
    meta = {"delta.json": b'{"x":1}'}
    pa = pack.pack_dir(a, tmp_path / "a.obj", prefix="store/", extra=meta)
    pb = pack.pack_dir(b, tmp_path / "b.obj", prefix="store/", extra=meta)
    assert pa.sha256 == pb.sha256
    assert (tmp_path / "a.obj").read_bytes() == (tmp_path / "b.obj").read_bytes()


def test_round_trip_and_repack_is_identical(tmp_path):
    files = list(_chunk_names(random.Random(2), 50))
    src = tmp_path / "src"
    _write_store(src, files, order_seed=3, mtime=12345)
    first = pack.pack_dir(src, tmp_path / "one.obj", prefix="store/")
    out = pack.unpack(first.path, tmp_path / "out")
    assert {n[len("store/"):]: p.read_bytes() for n, p in out.items()} == dict(files)
    again = pack.pack_dir(tmp_path / "out" / "store", tmp_path / "two.obj", prefix="store/")
    assert again.sha256 == first.sha256


def test_packed_object_sha_and_size_match_the_file(tmp_path):
    obj = pack.pack({"a": b"hello", "b/c": b""}, tmp_path / "o")
    assert obj.size == (tmp_path / "o").stat().st_size
    assert obj.sha256 == pack.file_sha256(tmp_path / "o")


def _raw_tar(tmp_path: Path, members) -> Path:
    path = tmp_path / "raw.tar"
    with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    return path


def _info(name, size=0, **kw):
    info = tarfile.TarInfo(name)
    info.size = size
    info.mode, info.mtime, info.uid, info.gid, info.uname, info.gname = 0o644, 0, 0, 0, "", ""
    for k, v in kw.items():
        setattr(info, k, v)
    return info


@pytest.mark.parametrize(
    "members",
    [
        [(_info("b", 1), b"x"), (_info("a", 1), b"y")],  # unsorted
        [(_info("a", 1), b"x"), (_info("a", 1), b"y")],  # duplicate
        [(_info("../evil", 1), b"x")],
        [(_info("/abs", 1), b"x")],
        [(_info("a", 1, mtime=5), b"x")],  # non-canonical metadata
        [(_info("link", 0, type=tarfile.SYMTYPE, linkname="/etc/passwd"), None)],
        [(_info("dir", 0, type=tarfile.DIRTYPE), None)],
    ],
)
def test_unpack_refuses_non_canonical_objects(tmp_path, members):
    raw = _raw_tar(tmp_path, members)
    with pytest.raises(pack.PackError):
        pack.unpack(raw, tmp_path / "dest")
    assert not (tmp_path / "dest").exists()


def test_accept_filter_restricts_layout(tmp_path):
    obj = pack.pack({"store/x": b"1", "other": b"2"}, tmp_path / "o")
    with pytest.raises(pack.PackError):
        pack.unpack(obj.path, tmp_path / "d", accept=lambda n: n.startswith("store/"))


def test_store_packs_identically_and_round_trips(tmp_path):
    files = list(_chunk_names(random.Random(4), 300))
    a, b = tmp_path / "a", tmp_path / "b"
    _write_store(a, files, order_seed=5, mtime=10)
    _write_store(b, files, order_seed=6, mtime=2_000_000_000)
    meta = {"delta.json": b"{}"}
    pa = pack.pack_store(a, tmp_path / "a.obj", extra=meta)
    pb = pack.pack_store(b, tmp_path / "b.obj", extra=meta)
    assert pa.sha256 == pb.sha256
    # Framing: three entries, not one per chunk.
    payload = sum(len(d) for _, d in files)
    assert pa.size - payload < 36 * len(files) + 6 * 1024 + 10240
    store, other = pack.unpack_store(pa.path, tmp_path / "out")
    assert set(other) == {"delta.json"}
    assert {p.relative_to(store).as_posix(): p.read_bytes() for p in store.rglob("*.cacnk")} == dict(files)


def test_empty_store_packs(tmp_path):
    (tmp_path / "s").mkdir()
    obj = pack.pack_store(tmp_path / "s", tmp_path / "o", extra={"delta.json": b"{}"})
    store, other = pack.unpack_store(obj.path, tmp_path / "out")
    assert list(store.iterdir()) == [] and set(other) == {"delta.json"}


def test_truncated_chunk_body_is_refused(tmp_path):
    table = pack._CHUNK_ROW.pack(bytes(32), 10)
    obj = pack.pack({pack.CHUNK_TABLE: table, pack.CHUNK_BODY: b"short"}, tmp_path / "o")
    with pytest.raises(pack.PackError):
        pack.unpack_store(obj.path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_non_chunk_files_are_refused_by_pack_store(tmp_path):
    (tmp_path / "s" / "abcd").mkdir(parents=True)
    (tmp_path / "s" / "abcd" / "notes.txt").write_text("x")
    with pytest.raises(pack.PackError):
        pack.pack_store(tmp_path / "s", tmp_path / "o")
