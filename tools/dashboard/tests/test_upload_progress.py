"""A launching VM session shows its bundle's upload as it goes: phase, share
sent, size, throughput and time left (auto-d5d6g)."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.dashboard import microvm_launch

LIFECYCLE = Path(__file__).resolve().parents[1] / "static" / "js" / "lib" / "lifecycle.js"


def test_the_upload_is_published_as_it_goes_and_cleared_after(monkeypatch):
    from tools.dashboard import server

    published = []

    class Monitor:
        async def update_phase(self, name, *, progress=None):
            published.append((name, progress))

    monkeypatch.setattr(server, "session_monitor", Monitor(), raising=False)
    now = [100.0]
    progress = microvm_launch._UploadProgress("auto-x", clock=lambda: now[0])

    async def go():
        for sent, at in ((10_000_000, 101.0), (20_000_000, 101.2), (60_000_000, 104.0),
                         (100_000_000, 105.0)):
            now[0] = at
            await progress(sent, 100_000_000)
        await progress.clear()

    asyncio.run(go())
    assert [p for _n, p in published] == [
        {"upload": {"sent": 10_000_000, "total": 100_000_000, "bytes_per_s": 10_000_000, "eta_s": 9.0}},
        # 101.2 is within UPLOAD_PROGRESS_S of the last: not published
        {"upload": {"sent": 60_000_000, "total": 100_000_000, "bytes_per_s": 15_000_000, "eta_s": 2.7}},
        {"upload": {"sent": 100_000_000, "total": 100_000_000, "bytes_per_s": 20_000_000, "eta_s": 0.0}},
        {}]


def test_the_create_body_reports_the_bytes_it_sent():
    seen = []

    async def progress(sent, total):
        seen.append((sent, total))

    bundle = b"x" * (3 * microvm_launch.BUNDLE_PIECE_BYTES + 5)

    # _create's counting wraps the multipart pieces; exercised through a fake call.
    async def run():
        from tools.dashboard import remote_api

        sent = bytearray()

        async def call(target, method, path, *, body=None, headers=None, **kw):
            async for piece in body:
                sent.extend(piece)
            return {"ok": False, "refusal": "x"}, None

        orig = remote_api.call
        remote_api.call = call
        try:
            await microvm_launch._create(("org", {}), {"session": "auto-x"}, bundle, progress=progress)
        finally:
            remote_api.call = orig
        return len(sent)

    total_sent = asyncio.run(run())
    assert seen[-1] == (len(bundle), len(bundle))          # capped at the bundle's size
    assert all(a <= b for (a, _), (b, _) in zip(seen, seen[1:])) and total_sent > len(bundle)


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary unavailable")
def test_the_phase_chip_and_bar_read_the_upload():
    script = """
      global.window = {};
      require(%s);
      const lc = window.Autonomy.lifecycle;
      const row = {state: 'LAUNCHING', startup_state: 'uploading_workspace',
                   phase_progress: {upload: {sent: 120e6, total: 270e6, bytes_per_s: 12e6, eta_s: 12.4}}};
      const bare = {state: 'LAUNCHING', startup_state: 'uploading_workspace'};
      console.log(JSON.stringify([lc.phaseChip(row), lc.uploadPct(row), lc.uploadDetail(row),
                                  lc.phaseChip(bare), lc.uploadPct(bare), lc.uploadDetail(bare)]));
    """ % json.dumps(str(LIFECYCLE))
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == ["Uploading workspace", 44, "44% · 120 MB of 270 MB · 12 MB/s · 13 s left",
                               "Uploading workspace", None, ""]
