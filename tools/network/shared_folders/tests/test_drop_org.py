"""An organization that removed this machine (the host's close-out,
auto-od8ch): its folders stop being synced and served here, after a pass in
flight finishes; the other organizations' folders are untouched."""

from __future__ import annotations

import asyncio

from tools.network.shared_folders.service import FolderService


class _Transfer:
    def install(self, _answer):
        pass


class _Nothing:
    def read(self, _org, _folder_id):
        return None

    def is_disabled(self, _org, _folder_id):
        return False


def test_dropping_an_organization_waits_for_its_pass_and_forgets_only_its_folders(tmp_path):
    kept = {("acme", "docs"): [], ("acme", "data"): [], ("other", "docs"): []}
    service = FolderService(transfer=_Transfer(), read_head=lambda org, fid: None,
                            kept=lambda: dict(kept), root=tmp_path, clock=lambda: 1000.0,
                            suspensions=_Nothing(), disabled=_Nothing())
    service._refresh_kept()
    order = []

    async def run():
        busy = service._folders[("acme", "docs")]
        await busy.lock.acquire()                    # a pass in flight

        async def finish():
            await asyncio.sleep(0.05)
            order.append("pass finished")
            busy.lock.release()

        for address in [a for a in kept if a[0] == "acme"]:
            del kept[address]                        # the organization is no longer served
        finisher = asyncio.create_task(finish())
        await service.drop_org("acme")
        order.append("dropped")
        await finisher

    asyncio.run(run())
    assert order == ["pass finished", "dropped"]
    assert set(service._folders) == {("other", "docs")}
    assert service.local_status("acme") == {}
