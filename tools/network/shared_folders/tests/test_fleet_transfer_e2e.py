"""The folder service over the real fleet transfer, end to end on one
FleetDirectServer: machine A holds the folder and answers "head, given my
manifest" through fountain.ask; machine B, a co-member admitted by the org
hello, asks and pulls with RaptorQ through the same listener fleet sync
serves (graph://0fba493b-78d v6, components 1, 5 and 6)."""
from __future__ import annotations

import asyncio
import os
import random
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.network import folderkit

try:
    folderkit.desync_path()
except folderkit.DesyncError as exc:  # not in the images yet
    pytest.skip(f"desync unavailable: {exc}", allow_module_level=True)

from tools.network import fleet_transfer as ft
from tools.network.fleet_sync.tests.test_org_channel_routing import ORG
from tools.network.shared_folders import state as st
from tools.network.shared_folders.arrival import Arrival
from tools.network.shared_folders.interfaces import FleetTransferAdapter
from tools.network.shared_folders.service import FolderService
from tools.network.swarmkit.fountain_file import ask, fetch_object
from tools.network.tests.test_fleet_transfer import _dial, pair  # noqa: F401 — fixture

SLUG, FID = "autonomy", "librarian-db"


def _shim(transfer, dial=None):
    """The fleet_transfer surface for one machine of the pair: what the
    module does with the scheduler, done with this machine's own transfer
    and a dialer to the other."""

    async def ask_holders(query, *, org, progress=None, machines=None):
        links = [(name, link) for name, link in await dial()
                 if machines is None or name in machines]
        try:
            return await ask(links, dict(query, org=ORG))
        finally:
            for _, link in links:
                await link.close()

    async def fetch(name, dest, *, org, progress=None):
        return await fetch_object(name, dest, dial, registry=transfer.registry,
                                  attrs={"org": ORG}, progress=progress)

    async def offer(path, *, org):
        return await transfer.seed(path, org=ORG)

    return SimpleNamespace(
        TransferUnavailable=ft.TransferUnavailable, Unavailable=ft.Unavailable,
        transfer=transfer, unseed=transfer.unseed, ask_holders=ask_holders,
        fetch=fetch, offer=offer,
        set_answer=lambda answer: transfer.set_answer(answer, link=False),
        _scheduler=lambda: SimpleNamespace(
            _org_channels=lambda: {SLUG: SimpleNamespace(org=ORG)}),
    )


def _gen1(folder: Path):
    rng = random.Random(1)
    (folder / "lib.db").write_bytes(rng.randbytes(3 << 20))
    (folder / "notes").mkdir()
    for i in range(10):
        (folder / "notes" / f"{i}.txt").write_text(f"note {i}\n" * 40)


def _page(offset):
    def change(folder):
        with open(folder / "lib.db", "r+b") as fh:
            fh.seek(offset)
            fh.write(os.urandom(4096))
    return change


def test_a_co_member_joins_follows_a_commit_and_catches_up_over_the_fleet_channel(
        tmp_path, pair, monkeypatch):
    from tools.network.shared_folders import interfaces

    # 60 s in production (design note v9); short here, same code path.
    monkeypatch.setattr(interfaces, "CATCH_UP_IDLE_S", 0.5)
    a, b, served, pulled = pair
    head: dict = {}
    fetched = []

    def service(transfer_shim, name):
        return FolderService(
            transfer=FleetTransferAdapter(transfer_shim), root=tmp_path / name,
            machine=name, read_head=lambda org, fid: head.get("head"),
            kept=lambda: {(SLUG, FID): None})

    async def scenario():
        server = a.scheduler()
        await server.start()
        dial = _dial(f"ws://127.0.0.1:{server.port}", b, a)
        holder = service(_shim(served), "A")
        puller = service(_shim(pulled, dial), "B")
        holder.transfer.install(holder.answer)
        adir = st.FolderDir(tmp_path / "A" / SLUG / FID)
        bdir = st.FolderDir(tmp_path / "B" / SLUG / FID)

        async def sync(svc):
            svc._loop = asyncio.get_running_loop()
            svc._enqueue(Arrival(frozenset({FID}), frozenset(), False, "sync"))
            await svc.run_once()

        def commit(generation, mutate):
            work = tmp_path / f"writer-{generation}"
            if adir.current.exists():
                shutil.copytree(adir.current, work)
            else:
                work.mkdir()
            mutate(work)
            local = adir.read_state()
            parent = local.manifest_sha256 if local else None
            out = tmp_path / f"commit-{generation}.obj"
            index = folderkit.snapshot(work, parent, adir.indexes(), out).index
            holder.adopt_commit_delta(SLUG, FID, parent, index, out)
            head["head"] = {"generation": generation, "manifest_sha256": index,
                            "committed_at": generation, "delta_sha256": st.sha256_file(out),
                            "delta_bytes": out.stat().st_size,
                            "folder_bytes": adir.indexes().folder_bytes(index)}

        real_fetch = puller.transfer.fetch

        async def counting_fetch(name, dest, *, org, on_progress):
            fetched.append((name, Path(dest).parent.name))
            return await real_fetch(name, dest, org=org, on_progress=on_progress)

        puller.transfer.fetch = counting_fetch
        try:
            commit(1, _gen1)
            await sync(holder)
            assert adir.read_state().synced_elsewhere is False   # only A has it
            await sync(puller)                     # join from nothing
            joined = bdir.read_state().generation
            # B's 'applied' crossed the fleet channel: A knows B has it.
            assert adir.read_state().synced_elsewhere is True
            assert bdir.read_state().synced_elsewhere is True
            commit(2, _page(1 << 20))
            await sync(holder)
            await sync(puller)                     # one behind: the commit delta by name
            commit_name = head["head"]["delta_sha256"]
            for generation, offset in ((3, 100_000), (4, 2 << 20)):
                commit(generation, _page(offset))
                await sync(holder)
            await sync(puller)                     # two behind: one catch-up
            catch_ups = sorted(adir.deltas.glob("catchup-*"))
            assert catch_ups, "A built no catch-up delta"
            await asyncio.sleep(1.5)               # the timeout after the last request
            gone = [not p.exists() for p in catch_ups]
            names = [fetched[2][0]]
            return (joined, commit_name, puller.local_status(SLUG)[FID], gone,
                    [served.registry.holds(n) for n in names])
        finally:
            await server.stop()

    joined, commit_name, status, gone, still_held = asyncio.run(scenario())
    # The holder's catch-up was deleted and unseeded after the idle timeout.
    assert all(gone) and still_held == [False]
    files = lambda d: {p.relative_to(d).as_posix(): p.read_bytes()
                       for p in sorted(d.rglob("*")) if p.is_file()}
    assert joined == 1
    assert files(tmp_path / "B" / SLUG / FID / "current") == \
        files(tmp_path / "A" / SLUG / FID / "current")
    assert status["state"] == "current" and status["generation"] == 4
    # Joining at generation 1 and following generation 2 both pulled that
    # generation's commit delta by its name (generation 1's has no base: it
    # is the whole folder) straight into deltas/; the 2-to-4 catch-up went
    # to staging.
    assert fetched[1] == (commit_name, "deltas")
    assert [where for _, where in fetched] == ["deltas", "deltas", "staging"]
    # At generation 4 B holds none of them: each commit delta was dropped
    # when the next commit replaced it, and the catch-up once applied.
    assert not any(pulled.registry.holds(name) for name, _ in fetched)
