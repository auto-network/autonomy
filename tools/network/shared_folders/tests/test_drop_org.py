"""An organization that removed this machine (the host's close-out,
auto-od8ch): its folders stop being synced and served here without waiting for a pass
in flight; the other organizations' folders are untouched."""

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


def test_dropping_an_organization_does_not_wait_for_its_pass_and_forgets_only_its_folders(tmp_path):
    kept = {("acme", "docs"): [], ("acme", "data"): [], ("other", "docs"): []}
    service = FolderService(transfer=_Transfer(), read_head=lambda org, fid: None,
                            kept=lambda: dict(kept), root=tmp_path, clock=lambda: 1000.0,
                            suspensions=_Nothing(), disabled=_Nothing())
    service._refresh_kept()

    async def run():
        busy = service._folders[("acme", "docs")]
        await busy.lock.acquire()                    # a pass in flight, never finishing here
        for address in [a for a in kept if a[0] == "acme"]:
            del kept[address]                        # the organization is no longer served
        await asyncio.wait_for(service.drop_org("acme"), timeout=1)
        assert busy.kept is False

    asyncio.run(run())
    assert set(service._folders) == {("other", "docs")}
    assert service.local_status("acme") == {}
