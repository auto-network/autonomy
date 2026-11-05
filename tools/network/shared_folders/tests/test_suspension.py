"""A folder whose updates keep failing is suspended on this machine after
10 retries, and only a manual Resume restarts it (graph://0fba493b-78d v10)."""
from __future__ import annotations

import asyncio

import pytest

from tools.graph.schemas.registry import validate_payload
from tools.network.shared_folders.arrival import Arrival
from tools.network.shared_folders.interfaces import DeltaReply
from tools.network.shared_folders.service import (
    BACKOFF_MAX_S,
    MAX_RETRIES,
    FolderService,
)

ORG, FID = "autonomy", "librarian-db"
HEAD = {"generation": 1, "manifest_sha256": "a" * 64, "committed_at": 1,
        "delta_sha256": "b" * 64, "delta_bytes": 1, "folder_bytes": 1}


class NoHolders:
    """Every machine answers 'not a holder': the update fails each time."""

    def __init__(self):
        self.asked = 0

    def install(self, answer):
        pass

    async def ask_holders(self, request, **_kw):
        self.asked += 1
        return [DeltaReply("A", "not_holder")]


class Store:
    def __init__(self):
        self.rows = {}

    def read(self, org, folder_id):
        return self.rows.get((org, folder_id))

    def write(self, org, folder_id, payload):
        validate_payload("autonomy.machine.shared-folder-suspension", 1, payload)
        self.rows[(org, folder_id)] = payload

    def clear(self, org, folder_id):
        self.rows.pop((org, folder_id), None)


def _service(tmp_path, transfer, store, clock):
    return FolderService(transfer=transfer, root=tmp_path, machine="B",
                         read_head=lambda o, f: HEAD, kept=lambda: {(ORG, FID): None},
                         clock=lambda: clock[0], suspensions=store)


def run(coro):
    return asyncio.run(coro)


def _fail_until_suspended(service, clock):
    delays = []
    for _ in range(MAX_RETRIES + 1):
        run(service.run_once())
        folder = service._folder(ORG, FID)
        if folder.state == "suspended":
            break
        delays.append(folder.retry_at - clock[0])
        clock[0] = folder.retry_at                 # the retry comes due
    return delays


def test_eleven_failures_in_a_row_suspend_the_folder_on_this_machine(tmp_path):
    clock, store, transfer = [1_000.0], Store(), NoHolders()
    service = _service(tmp_path, transfer, store, clock)
    delays = _fail_until_suspended(service, clock)
    # 30 s doubling to 10 minutes between the attempts.
    assert delays == [30, 60, 120, 240, 480, 600, 600, 600, 600, 600]
    assert transfer.asked == MAX_RETRIES + 1
    status = service.local_status(ORG)[FID]
    assert status["state"] == "suspended" and status["reason"] == "no_holders"
    assert status["failures"] == MAX_RETRIES + 1
    assert store.rows[(ORG, FID)]["failures"] == MAX_RETRIES + 1


def test_a_new_head_or_a_retry_time_does_not_restart_a_suspended_folder(tmp_path):
    clock, store, transfer = [1_000.0], Store(), NoHolders()
    service = _service(tmp_path, transfer, store, clock)
    _fail_until_suspended(service, clock)
    asked = transfer.asked
    service._loop = None
    service._enqueue(Arrival(frozenset({FID}), frozenset(), False, "sync"))   # a new head
    clock[0] += 10 * BACKOFF_MAX_S
    run(service.run_once())
    assert transfer.asked == asked
    assert service.local_status(ORG)[FID]["state"] == "suspended"


def test_a_restart_does_not_resume_it(tmp_path):
    clock, store = [1_000.0], Store()
    _fail_until_suspended(_service(tmp_path, NoHolders(), store, clock), clock)
    transfer = NoHolders()
    restarted = _service(tmp_path, transfer, store, clock)
    run(restarted.run_once())
    assert transfer.asked == 0
    assert restarted.local_status(ORG)[FID]["state"] == "suspended"


def test_resume_clears_the_suspension_and_tries_again_from_the_start(tmp_path):
    clock, store, transfer = [1_000.0], Store(), NoHolders()
    service = _service(tmp_path, transfer, store, clock)
    _fail_until_suspended(service, clock)
    reply = service.resume(ORG, FID)
    assert reply["resumed"] is True and reply["local"]["state"] == "behind"
    assert (ORG, FID) not in store.rows
    asked = transfer.asked
    run(service.run_once())
    assert transfer.asked == asked + 1
    folder = service._folder(ORG, FID)
    assert folder.state == "failed" and folder.failures == 1     # counting from the start
    assert service.resume(ORG, FID)["resumed"] is False           # not suspended: no change


def test_a_suspension_row_is_refused_without_a_known_reason():
    validate_payload("autonomy.machine.shared-folder-suspension", 1,
                     {"reason": "no_holders", "failures": 11, "suspended_at": 1})
    from tools.graph.schemas.registry import SchemaValidationError
    with pytest.raises(SchemaValidationError):
        validate_payload("autonomy.machine.shared-folder-suspension", 1,
                         {"reason": "it broke", "failures": 11, "suspended_at": 1})


def test_the_suspension_lives_in_this_machines_own_store(tmp_path, monkeypatch):
    from tools.graph import ops
    from tools.graph.db import GraphDB
    from tools.network.shared_folders.service import MachineSuspensions

    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    try:
        store = MachineSuspensions()
        payload = {"reason": "transfer_failed", "detail": "x", "failures": 11, "suspended_at": 5}
        store.write(ORG, FID, payload)
        assert (orgs.parent / "machine.db").exists()
        assert MachineSuspensions().read(ORG, FID) == payload      # a new process sees it
        row = ops.read_set_key("autonomy.machine.shared-folder-suspension",
                               f"{ORG}:{FID}", org="machine", peers=[])
        assert row["payload"] == payload
        MachineSuspensions().clear(ORG, FID)
        assert MachineSuspensions().read(ORG, FID) is None
    finally:
        GraphDB.close_all_pooled()
