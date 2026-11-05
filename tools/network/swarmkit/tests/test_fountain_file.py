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
    Unavailable,
    ask,
    build_file_manifest,
    check_file_manifest,
    fetch_object,
    transfer_handler,
)

SEG = 64 * 1024
SYM = 1024


def write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)
    return str(path)


def holder(path, stripe, **kw):
    reg = FileRegistry(FountainStore(stripe=stripe), **kw)
    name = reg.seed(path, segment_size=SEG, symbol_size=SYM)
    return reg, name, transfer_handler(reg)


def dialer(handlers):
    async def dial():
        return [(f"h{i}", HandlerLink(h)) for i, h in enumerate(handlers)]
    return dial


async def _links(pairs):
    return [(n, HandlerLink(h)) for n, h in pairs]


def served(*handlers):
    return sum(h.metrics.served_bytes[a] for h in handlers
               for a in h.metrics.served_bytes)


class TestManifest:
    def test_deterministic_and_named_by_content(self, tmp_path):
        data = os.urandom(5 * SEG + 123)
        a = build_file_manifest(write(tmp_path / "a", data),
                                segment_size=SEG, symbol_size=SYM)
        b = build_file_manifest(write(tmp_path / "b", data),
                                segment_size=SEG, symbol_size=SYM)
        assert a == b
        assert len(a["segments"]) == 6
        assert a["object"] == hashlib.sha256(data).hexdigest()
        assert check_file_manifest(a) is a
        with pytest.raises(FountainError):
            check_file_manifest(dict(a, segments=a["segments"][:-1]))

    def test_empty_file_refused(self, tmp_path):
        with pytest.raises(FountainError):
            build_file_manifest(write(tmp_path / "e", b""))


class TestFetchObject:
    def test_two_holders_upload_about_once_and_progress_moves_forward(self, tmp_path):
        data = os.urandom(12 * SEG + 777)
        _, name, h0 = holder(write(tmp_path / "src", data), 0)
        _, same, h1 = holder(write(tmp_path / "copy", data), 1)
        assert same == name == hashlib.sha256(data).hexdigest()
        seen = []
        dest = str(tmp_path / "out")
        report = asyncio.run(fetch_object(
            name, dest, dialer([h0, h1]), window=3,
            progress=lambda p: seen.append((p.done, p.segments_done, p.peers)),
            idle_refresh=0.01,
            # K=64 per segment: a full 64-symbol batch from one in-process
            # holder would finish a segment before the other is asked.
            symbol_batch=8,
        ))
        with open(dest, "rb") as fh:
            assert fh.read() == data
        assert not os.path.exists(dest + ".part")
        assert report.segments == 13 and seen[-1][:2] == (len(data), 13)
        assert [d for d, _, _ in seen] == sorted(d for d, _, _ in seen)
        assert served(h0, h1) < 1.1 * len(data)
        assert set(report.symbols_from) == {"h0", "h1"} and seen[-1][2] == 2

    def test_holder_keeps_at_most_max_live_segments(self, tmp_path):
        reg, name, h = holder(write(tmp_path / "src", os.urandom(10 * SEG)), 0,
                              max_live=2)
        asyncio.run(fetch_object(name, str(tmp_path / "out"), dialer([h]),
                                 window=2, idle_refresh=0.01))
        assert len(reg.store._objects) <= 2
        assert reg.loads >= 10

    def test_changed_source_file_is_not_served(self, tmp_path):
        src = write(tmp_path / "src", os.urandom(3 * SEG))
        _, name, h = holder(src, 0)
        write(src, os.urandom(3 * SEG))
        with pytest.raises(FileFetchError):
            asyncio.run(fetch_object(name, str(tmp_path / "out"), dialer([h]),
                                     window=1, idle_refresh=0.01,
                                     segment_timeout=5, retries=0))
        assert not os.path.exists(str(tmp_path / "out"))
        assert not os.path.exists(str(tmp_path / "out.part"))

    def test_unknown_object_fails_cleanly(self, tmp_path):
        _, _, h = holder(write(tmp_path / "src", os.urandom(SEG)), 0)
        with pytest.raises(FileFetchError):
            asyncio.run(fetch_object("ab" * 32, str(tmp_path / "out"),
                                     dialer([h])))


class TestAssignedStripes:
    def test_holders_sharing_a_stripe_still_upload_about_once(self, tmp_path):
        """Both holders derive stripe 0 from their own view; the puller's
        assignment keeps their slices disjoint anyway."""
        data = os.urandom(8 * SEG)
        _, name, h0 = holder(write(tmp_path / "a", data), 0)
        _, _, h1 = holder(write(tmp_path / "b", data), 0)
        asyncio.run(fetch_object(name, str(tmp_path / "out"), dialer([h0, h1]),
                                 window=2, idle_refresh=0.01, symbol_batch=8))
        ids = [set().union(*h.metrics.served_ids.values()) for h in (h0, h1)]
        assert not ids[0] & ids[1]
        assert served(h0, h1) < 1.1 * len(data)


class TestRecordsAcrossProcesses:
    def test_second_registry_on_the_same_root_serves_what_the_first_seeded(
            self, tmp_path):
        data = os.urandom(3 * SEG + 9)
        root = str(tmp_path / "records")
        seeder = FileRegistry(FountainStore(), root=root)
        name = seeder.seed(write(tmp_path / "src", data), attrs={"org": "o1"},
                           segment_size=SEG, symbol_size=SYM)
        server = FileRegistry(FountainStore(), root=root)   # the other process
        assert server.holds(name) and server.attrs(name) == {"org": "o1"}
        dest = str(tmp_path / "out")
        asyncio.run(fetch_object(name, dest, dialer([transfer_handler(server)]),
                                 idle_refresh=0.01))
        with open(dest, "rb") as fh:
            assert fh.read() == data
        seeder.unseed(name)
        server.refresh(force=True)
        assert not server.holds(name)

    def test_unchanged_file_is_not_rehashed_by_the_other_process(self, tmp_path):
        root = str(tmp_path / "records")
        src = write(tmp_path / "src", os.urandom(2 * SEG))
        name = FileRegistry(FountainStore(), root=root).seed(
            src, segment_size=SEG, symbol_size=SYM)
        other = FileRegistry(FountainStore(), root=root)
        assert other._known_manifest(src)["object"] == name

    def test_finished_segments_of_a_pull_are_served_by_the_other_process(
            self, tmp_path):
        data = os.urandom(4 * SEG)
        _, name, h = holder(write(tmp_path / "src", data), 0)
        root = str(tmp_path / "records")
        puller = FileRegistry(FountainStore(stripe=1), root=root)
        seen = {}

        def look(progress):
            if progress.segments_done == 2 and not seen:
                other = FileRegistry(FountainStore(), root=root)
                manifest = other.manifest(name)
                seen["partial"] = not other.holds(name)
                seen["first"] = other.ensure(manifest["segments"][0])

        asyncio.run(fetch_object(name, str(tmp_path / "out"), dialer([h]),
                                 registry=puller, window=1, progress=look,
                                 idle_refresh=0.01))
        assert seen == {"partial": True, "first": True}
        assert FileRegistry(FountainStore(), root=root).holds(name)


class TestPullerServes:
    def test_finished_puller_is_a_complete_holder(self, tmp_path):
        data = os.urandom(6 * SEG + 3)
        _, name, h = holder(write(tmp_path / "src", data), 0)
        mine = FileRegistry(FountainStore(stripe=1))
        dest = str(tmp_path / "mine")
        asyncio.run(fetch_object(name, dest, dialer([h]), registry=mine,
                                 idle_refresh=0.01))
        assert mine.holds(name) and mine.path(name) == dest
        other = str(tmp_path / "other")
        asyncio.run(fetch_object(name, other, dialer([transfer_handler(mine)]),
                                 idle_refresh=0.01))
        with open(other, "rb") as fh:
            assert fh.read() == data

    def test_puller_serves_what_it_has_while_pulling(self, tmp_path):
        data = os.urandom(8 * SEG)
        _, name, h = holder(write(tmp_path / "src", data), 0)
        a_reg = FileRegistry(FountainStore(stripe=1))
        a = transfer_handler(a_reg)

        async def run():
            # A starts first; B pulls from the holder AND from A.
            ta = asyncio.create_task(fetch_object(
                name, str(tmp_path / "a"), dialer([h]), registry=a_reg,
                window=1, idle_refresh=0.01, symbol_batch=4))
            while not a_reg.store._packets and not a_reg._live:
                await asyncio.sleep(0)
            rb = await fetch_object(
                name, str(tmp_path / "b"),
                lambda: _links([("h", h), ("a", a)]),
                window=2, idle_refresh=0.01, symbol_batch=4)
            await ta
            return rb

        rb = asyncio.run(run())
        assert rb.symbols_from["a"] > 0, rb.symbols_from
        for p in ("a", "b"):
            with open(tmp_path / p, "rb") as fh:
                assert fh.read() == data


class TestAsk:
    def test_answer_seeds_and_returns_name_or_reason(self, tmp_path):
        data = os.urandom(2 * SEG + 5)
        built = write(tmp_path / "built", data)

        async def answer(query):
            if query.get("base") == "known":
                return built
            raise Unavailable("no-base")

        reg = FileRegistry(FountainStore())
        h = transfer_handler(reg, answer=answer)
        links = [("h0", HandlerLink(h))]
        yes = asyncio.run(ask(links, {"base": "known"}))
        no = asyncio.run(ask(links, {"base": "other"}))
        assert no == {"h0": {"error": "no-base"}}
        assert yes == {"h0": {"object": hashlib.sha256(data).hexdigest(),
                              "size": len(data)}}
        dest = str(tmp_path / "out")
        asyncio.run(fetch_object(yes["h0"]["object"], dest, dialer([h]),
                                 idle_refresh=0.01))
        with open(dest, "rb") as fh:
            assert fh.read() == data

    def test_no_answer_callback_is_unavailable(self):
        h = transfer_handler(FileRegistry(FountainStore()))
        got = asyncio.run(ask([("h0", HandlerLink(h))], {"x": 1}))
        assert got == {"h0": {"error": "unavailable"}}


class TestUnseed:
    def test_unseed_stops_serving(self, tmp_path):
        reg, name, h = holder(write(tmp_path / "src", os.urandom(2 * SEG)), 0)
        reg.unseed(name)
        assert not reg.holds(name)
        with pytest.raises(FileFetchError):
            asyncio.run(fetch_object(name, str(tmp_path / "out"), dialer([h])))


class TestDiscard:
    def test_discard_forgets_object_and_cursor(self):
        store = FountainStore()
        aid = store.add_object(os.urandom(5000), 256)
        assert store.serve(aid, 4, [])
        store.discard(aid)
        assert store.manifest(aid) is None and store.object(aid) is None
        assert aid not in store._pools
