"""The folder service compares every kept folder's head row with this
machine's copy about every 10 seconds, without an arrival event
(graph://0fba493b-78d requirement 6). No desync needed: nothing is pulled.
"""

from __future__ import annotations

import asyncio

from tools.network.shared_folders import service as service_mod
from tools.network.shared_folders.service import FolderService


class _Transfer:
    def install(self, _answer):
        pass


class _Nothing:
    """No folder is suspended or disabled on this machine."""

    def read(self, _org, _folder_id):
        return None

    def is_disabled(self, _org, _folder_id):
        return False


def _service(tmp_path, heads, clock):
    return FolderService(
        transfer=_Transfer(), read_head=lambda org, fid: heads.get((org, fid)),
        kept=lambda: {("acme", "docs"): []}, root=tmp_path, clock=clock,
        suspensions=_Nothing(), disabled=_Nothing(),
    )


def test_the_head_check_is_the_ten_second_loop_not_the_sweep():
    assert service_mod.HEAD_CHECK_S == 10
    assert service_mod.HEAD_CHECK_S < service_mod.SWEEP_S


def test_a_folder_waiting_out_a_failure_is_left_to_its_retry_timer(tmp_path):
    now = [1000.0]
    service = _service(tmp_path, {}, lambda: now[0])
    service._refresh_kept()
    address = ("acme", "docs")
    folder = service._folders[address]
    assert service._head_check_due(now[0]) == {address}
    folder.state, folder.retry_at = "failed", now[0] + 30
    assert service._head_check_due(now[0]) == set()
    now[0] += 31
    assert service._head_check_due(now[0]) == {address}


def test_the_loop_wakes_for_the_head_check_without_an_arrival(tmp_path):
    """With no arrival event at all, a pass runs again within HEAD_CHECK_S."""
    now = [1000.0]
    reads = []

    def read_head(org, fid):
        reads.append(now[0])
        return None

    service = FolderService(
        transfer=_Transfer(), read_head=read_head,
        kept=lambda: {("acme", "docs"): []}, root=tmp_path, clock=lambda: now[0],
        suspensions=_Nothing(), disabled=_Nothing(),
    )
    assert service._next_wait() <= service_mod.HEAD_CHECK_S

    async def run():
        service._wake = asyncio.Event()
        service._refresh_kept()
        service._queue.update(service._head_check_due(now[0]))
        await service.run_once()
        first = len(reads)
        now[0] += service_mod.HEAD_CHECK_S
        service._queue.update(service._head_check_due(now[0]))
        await service.run_once()
        return first, len(reads)

    first, second = asyncio.run(run())
    assert first >= 1 and second > first
