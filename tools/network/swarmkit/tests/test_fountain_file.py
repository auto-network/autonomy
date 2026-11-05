"""File-backed fountain transfer: segments, lazy holders, fetch to a path."""

from __future__ import annotations

import asyncio
import hashlib
import os

import pytest

from tools.network.swarmkit.fetch import HandlerLink
from tools.network.swarmkit.fountain import FountainError, FountainStore
from tools.network.swarmkit.fountain_file import (
    FileFetchError,
    FileRegistry,
    build_file_manifest,
    check_file_manifest,
    fetch_file,
    file_handler,
    file_id,
    request_file,
    resolve_object,
)

SEG = 64 * 1024
SYM = 1024


def write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)
    return str(path)


def holder(path, stripe, **kw):
    reg = FileRegistry(FountainStore(stripe=stripe), **kw)
    fid = reg.register_file(path, segment_size=SEG, symbol_size=SYM)
    return reg, fid, file_handler(reg)


def dialer(handlers):
    async def dial():
        return [(f"h{i}", HandlerLink(h)) for i, h in enumerate(handlers)]
    return dial


class TestManifest:
    def test_deterministic_and_checked(self, tmp_path):
        data = os.urandom(5 * SEG + 123)
        a = build_file_manifest(write(tmp_path / "a", data),
                                segment_size=SEG, symbol_size=SYM)
        b = build_file_manifest(write(tmp_path / "b", data),
                                segment_size=SEG, symbol_size=SYM)
        assert a == b and file_id(a) == file_id(b)
        assert len(a["segments"]) == 6
        assert a["object"] == hashlib.sha256(data).hexdigest()
        assert check_file_manifest(a) is a
        bad = dict(a, segments=a["segments"][:-1])
        with pytest.raises(FountainError):
            check_file_manifest(bad)

    def test_empty_file_refused(self, tmp_path):
        with pytest.raises(FountainError):
            build_file_manifest(write(tmp_path / "e", b""))


class TestFetchFile:
    def test_two_holders_upload_about_once_and_progress_moves_forward(self, tmp_path):
        data = os.urandom(12 * SEG + 777)
        src = write(tmp_path / "src", data)
        r0, fid, h0 = holder(src, 0)
        r1, _, h1 = holder(src, 1)
        seen = []
        dest = str(tmp_path / "out")

        report = asyncio.run(fetch_file(
            fid, dest, dialer([h0, h1]), window=3,
            progress=lambda p: seen.append((p.done, p.segments_done)),
            idle_refresh=0.01,
            # K=64 per segment: a full 64-symbol batch from one in-process
            # holder would finish a segment before the other is asked.
            symbol_batch=8,
        ))
        with open(dest, "rb") as fh:
            assert fh.read() == data
        assert not os.path.exists(dest + ".part")
        assert report.segments == 13 and seen[-1] == (len(data), 13)
        assert [d for d, _ in seen] == sorted(d for d, _ in seen)
        served = sum(h.metrics.served_bytes[a] for h in (h0, h1)
                     for a in h.metrics.served_bytes)
        assert served < 1.1 * len(data)
        assert set(report.symbols_from) == {"h0", "h1"}

    def test_holder_keeps_at_most_max_live_segments(self, tmp_path):
        data = os.urandom(10 * SEG)
        reg, fid, h = holder(write(tmp_path / "src", data), 0, max_live=2)
        asyncio.run(fetch_file(fid, str(tmp_path / "out"), dialer([h]),
                               window=2, idle_refresh=0.01))
        live = [a for a in reg.store._objects]
        assert len(live) <= 2
        assert reg.loads >= 10

    def test_changed_source_file_is_not_served(self, tmp_path):
        data = os.urandom(3 * SEG)
        src = write(tmp_path / "src", data)
        _, fid, h = holder(src, 0)
        write(src, os.urandom(3 * SEG))
        with pytest.raises(Exception):
            asyncio.run(fetch_file(fid, str(tmp_path / "out"), dialer([h]),
                                   window=1, idle_refresh=0.01,
                                   segment_timeout=5, retries=0))
        assert not os.path.exists(str(tmp_path / "out"))
        assert not os.path.exists(str(tmp_path / "out.part"))

    def test_unknown_file_fails_cleanly(self, tmp_path):
        _, _, h = holder(write(tmp_path / "src", os.urandom(SEG)), 0)
        with pytest.raises(FileFetchError):
            asyncio.run(fetch_file("ab" * 32, str(tmp_path / "out"),
                                   dialer([h])))


class TestProvide:
    def test_provide_registers_and_answers_or_declines(self, tmp_path):
        data = os.urandom(2 * SEG + 5)
        built = write(tmp_path / "built", data)

        async def provide(query):
            return built if query.get("base") == "known" else None

        reg = FileRegistry(FountainStore())
        h = file_handler(reg, provide=provide)
        links = [("h0", HandlerLink(h))]
        yes = asyncio.run(request_file(links, {"base": "known"}))
        no = asyncio.run(request_file(links, {"base": "other"}))
        assert no == {"h0": None}
        assert yes["h0"] == file_id(build_file_manifest(built))
        dest = str(tmp_path / "out")
        asyncio.run(fetch_file(yes["h0"], dest, dialer([h]), idle_refresh=0.01))
        with open(dest, "rb") as fh:
            assert fh.read() == data


class TestResolveObject:
    def test_holders_of_identical_bytes_resolve_to_one_file_id(self, tmp_path):
        data = os.urandom(3 * SEG + 1)
        _, fid0, h0 = holder(write(tmp_path / "a", data), 0)
        reg1, fid1, h1 = holder(write(tmp_path / "b", data), 1)
        _, _, h2 = holder(write(tmp_path / "c", os.urandom(SEG)), 2)
        assert fid0 == fid1
        links = [(f"h{i}", HandlerLink(h)) for i, h in enumerate((h0, h1, h2))]
        got = asyncio.run(resolve_object(links, hashlib.sha256(data).hexdigest()))
        assert got == {"h0": fid0, "h1": fid0, "h2": None}
        reg1.forget(fid1)
        got = asyncio.run(resolve_object(links[:2], hashlib.sha256(data).hexdigest()))
        assert got == {"h0": fid0, "h1": None}


class TestDiscard:
    def test_discard_forgets_object_and_cursor(self):
        store = FountainStore()
        aid = store.add_object(os.urandom(5000), 256)
        assert store.serve(aid, 4, [])
        store.discard(aid)
        assert store.manifest(aid) is None and store.object(aid) is None
        assert aid not in store._pools
