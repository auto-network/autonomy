"""The adapter between the folder service and tools.network.fleet_transfer
(session auto-1105-142824's interface note), against a fake of that module."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.network.shared_folders.interfaces import (
    DeltaRequest,
    FleetTransferAdapter,
    HolderAnswer,
    TransferUnavailable,
)

GENESIS = "g" * 64


class FakeFT:
    class TransferUnavailable(RuntimeError):
        pass

    class Unavailable(Exception):
        pass

    def __init__(self, replies=None, armed=True):
        self.replies = replies or {}
        self.armed = armed
        self.asked = []
        self.answer = None
        self.seeded = []
        self.unseeded = []
        self.fetched = []
        self.transfer = SimpleNamespace(seed=self._seed_genesis)

    def _scheduler(self):
        if not self.armed:
            raise self.TransferUnavailable("not armed")
        return SimpleNamespace(_org_channels=lambda: {"autonomy": SimpleNamespace(org=GENESIS)})

    async def ask_holders(self, query, *, org, progress=None, machines=None):
        self._scheduler()
        self.asked.append((query, org))
        self.ask_kwargs = {"progress": progress, "machines": machines}
        if progress is not None:
            progress(SimpleNamespace(done=5, total=9, peers=1, rate=2.0, eta=2.0))
        return self.replies

    def set_answer(self, answer):
        self.answer = answer

    async def _seed_genesis(self, path, *, org, on_idle=None, idle_after=600.0):
        self.seeded.append((path, org, on_idle, idle_after))
        return "name"

    async def offer(self, path, *, org):
        self._scheduler()
        return "offered"

    async def fetch(self, name, dest, *, org, progress=None):
        self._scheduler()
        self.fetched.append((name, dest, org))
        p = SimpleNamespace(done=10, total=40, peers=3, rate=5.0, eta=6.0)
        progress(p)
        return SimpleNamespace(pulled_from=["m1", "m2"])

    def unseed(self, name):
        self.unseeded.append(name)


def run(coro):
    return asyncio.run(coro)


def test_an_applied_report_is_sent_as_its_own_query_to_named_machines():
    ft = FakeFT(replies={"m1": {"error": "ack"}})
    replies = run(FleetTransferAdapter(ft).ask_holders(
        DeltaRequest("autonomy", "lib", "h" * 64, None, applied=True), machines=["m1"]))
    assert ft.ask_kwargs == {"progress": None, "machines": ["m1"]}
    assert ft.asked == [({"folder": "lib", "head": "h" * 64, "base": None, "applied": True},
                         "autonomy")]
    assert [r.kind for r in replies] == ["ack"]


def test_asking_sends_head_given_my_manifest_and_reads_every_answer():
    ft = FakeFT(replies={
        "m1": {"object": "o" * 64, "size": 123},
        "m2": {"error": "no-base"},
        "m3": {"error": "unreachable"},
        "m4": {"error": "not-holder"},
        "m5": {"error": "ack"},
    })
    replies = run(FleetTransferAdapter(ft).ask_holders(
        DeltaRequest("autonomy", "lib", "h" * 64, "b" * 64, "bundle")))
    assert ft.asked == [({"folder": "lib", "head": "h" * 64, "base": "b" * 64,
                          "base_bundle": "bundle"}, "autonomy")]
    assert [(r.machine, r.kind, r.object_id, r.size) for r in replies] == [
        ("m1", "object", "o" * 64, 123),
        ("m2", "need_manifest", None, 0),
        ("m3", "not_holder", None, 0),
        ("m4", "not_holder", None, 0),
        ("m5", "ack", None, 0),
    ]
    assert replies[2].reason == "unreachable"


def test_a_relay_catch_up_fetched_inside_the_ask_reports_progress():
    ft = FakeFT(replies={"m1": {"object": "o" * 64, "size": 9, "path": "relay"}})
    seen = []
    replies = run(FleetTransferAdapter(ft).ask_holders(
        DeltaRequest("autonomy", "lib", "h" * 64, "b" * 64), progress=seen.append))
    assert [(p.received_bytes, p.total_bytes) for p in seen] == [(5, 9)]
    assert ft.ask_kwargs["machines"] is None    # a request goes to every machine
    assert replies[0].object_id == "o" * 64


def test_a_machine_that_does_not_sync_says_so():
    adapter = FleetTransferAdapter(FakeFT(armed=False))
    with pytest.raises(TransferUnavailable):
        run(adapter.ask_holders(DeltaRequest("autonomy", "lib", "h" * 64, None)))
    with pytest.raises(TransferUnavailable):
        run(adapter.fetch("n", Path("/tmp/x"), org="autonomy", on_progress=lambda p: None))


def test_answers_map_genesis_to_the_org_and_seed_catch_ups_for_cleanup(tmp_path):
    ft = FakeFT()
    seen = []
    commit, catch_up = tmp_path / "commit", tmp_path / "catchup"
    # Requests name versions by sha256; these stand for five of them.
    COMMIT, CATCH_UP, LACKS_BASE, OTHER, X = ("c0" * 32, "ca" * 32, "1b" * 32, "07" * 32, "0f" * 32)

    async def answer(request, asker):
        seen.append((request, asker))
        if request.to_manifest == COMMIT:
            return HolderAnswer("object", commit)
        if request.to_manifest == CATCH_UP:
            return HolderAnswer("object", catch_up, catch_up=True, on_idle=print)
        if request.to_manifest == LACKS_BASE:
            return HolderAnswer("need_manifest")
        if request.applied:
            return HolderAnswer("ack")
        return HolderAnswer("not_holder")

    FleetTransferAdapter(ft).install(answer)
    assert run(ft.answer(GENESIS, {"folder": "lib", "head": COMMIT, "base": None}, "peer")) \
        == str(commit)
    assert ft.seeded == []                      # the transfer layer seeds a returned path
    assert seen[0] == (DeltaRequest("autonomy", "lib", COMMIT, None, None), "peer")
    assert run(ft.answer(GENESIS, {"folder": "lib", "head": CATCH_UP}, "peer")) == str(catch_up)
    # Deleted 60 s after the last request (operator decision, design note v9).
    assert ft.seeded == [(str(catch_up), GENESIS, print, 60.0)]
    with pytest.raises(FakeFT.Unavailable, match="no-base"):
        run(ft.answer(GENESIS, {"folder": "lib", "head": LACKS_BASE}, "peer"))
    with pytest.raises(FakeFT.Unavailable, match="not-holder"):
        run(ft.answer(GENESIS, {"folder": "lib", "head": OTHER}, "peer"))
    with pytest.raises(FakeFT.Unavailable, match="not-holder"):
        run(ft.answer("x" * 64, {"folder": "lib", "head": COMMIT}, "peer"))   # an org not synced here
    with pytest.raises(FakeFT.Unavailable, match="ack"):
        run(ft.answer(GENESIS, {"folder": "lib", "head": X, "applied": True}, "peer"))
    assert seen[-1][0].applied is True
    with pytest.raises(FakeFT.Unavailable, match="bad-query"):
        run(ft.answer(GENESIS, {"head": COMMIT}, "peer"))


def test_fetch_progress_carries_the_transfer_layers_numbers():
    ft = FakeFT()
    seen = []
    pulled_from = run(FleetTransferAdapter(ft).fetch("n" * 64, Path("/tmp/dest"),
                                                     org="autonomy", on_progress=seen.append))
    assert pulled_from == ["m1", "m2"]
    assert ft.fetched == [("n" * 64, "/tmp/dest", "autonomy")]
    (p,) = seen
    assert (p.received_bytes, p.total_bytes, p.peers, p.rate, p.eta) == (10, 40, 3, 5.0, 6.0)


def test_the_adapter_matches_the_real_module():
    """Every call the adapter makes exists in tools.network.fleet_transfer."""
    from tools.network import fleet_transfer as real

    for name in ("ask_holders", "offer", "fetch", "unseed", "set_answer",
                 "TransferUnavailable", "Unavailable", "_scheduler"):
        assert hasattr(real, name), name
    assert hasattr(real.transfer, "seed")
    import inspect
    assert {"on_idle", "idle_after"} <= set(inspect.signature(real.transfer.seed).parameters)
    assert "progress" in inspect.signature(real.fetch).parameters
    assert {"progress", "machines"} <= set(inspect.signature(real.ask_holders).parameters)
    from tools.network.swarmkit.fountain_file import FileReport
    assert isinstance(FileReport.pulled_from, property)


# ── names in another machine's request reach file paths (review of
#    418597963, blocker 3) ───────────────────────────────────────────────

HEAD, BASE = "a1" * 32, "b2" * 32


@pytest.mark.parametrize("query", [
    {"folder": "lib", "head": HEAD, "base": "../../../../etc/cron.d/x"},
    {"folder": "lib", "head": HEAD, "base": BASE.upper()},
    {"folder": "lib", "head": "../" + HEAD[3:]},
    {"folder": "lib", "head": HEAD[:-1]},
    {"folder": "../lib", "head": HEAD},
    {"folder": "lib", "head": HEAD, "base": BASE, "base_bundle": "../x"},
    {"folder": "lib", "head": 7},
    {"head": HEAD},
])
def test_a_request_whose_names_are_not_what_they_claim_never_reaches_the_service(query):
    ft = FakeFT()
    asked = []

    async def answer(request, peer):
        asked.append(request)
        return HolderAnswer("not_holder")

    FleetTransferAdapter(ft).install(answer)
    with pytest.raises(FakeFT.Unavailable, match="bad-query"):
        run(ft.answer(GENESIS, query, "peer-machine"))
    assert asked == []


def test_a_well_formed_request_reaches_the_service():
    ft = FakeFT()
    asked = []

    async def answer(request, peer):
        asked.append(request)
        return HolderAnswer("not_holder")

    FleetTransferAdapter(ft).install(answer)
    with pytest.raises(FakeFT.Unavailable):
        run(ft.answer(GENESIS, {"folder": "lib", "head": HEAD, "base": BASE,
                                "base_bundle": BASE}, "peer-machine"))
    assert asked == [DeltaRequest("autonomy", "lib", HEAD, BASE, BASE)]


def test_a_delta_file_name_is_built_only_from_sha256_names(tmp_path):
    from tools.network.folderkit import FolderError
    from tools.network.shared_folders.state import FolderDir

    fdir = FolderDir(tmp_path / "lib")
    assert fdir.delta(None, HEAD).name == f"none-{HEAD}"
    assert fdir.delta(BASE, HEAD).name == f"{BASE}-{HEAD}"
    for base, head in (("../../x", HEAD), (BASE, "../x"), ("none", HEAD), (BASE, "")):
        with pytest.raises(FolderError):
            fdir.delta(base, head)
