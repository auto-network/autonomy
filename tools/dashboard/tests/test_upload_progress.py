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


def test_the_upload_is_published_from_the_hosts_count_and_cleared_after(monkeypatch):
    """Home, 2026-12-02: counting the bytes handed to the network showed
    "100% at 745 MB" while the host had 293 MB. The view follows what the
    host has received (its /vm received_bytes)."""
    from tools.dashboard import remote_api, server

    published = []

    class Monitor:
        async def update_phase(self, name, *, progress=None):
            published.append(progress)

    monkeypatch.setattr(server, "session_monitor", Monitor(), raising=False)
    monkeypatch.setattr(microvm_launch, "UPLOAD_PROGRESS_S", 0.01)
    now = [100.0]
    received = iter([10_000_000, None, 60_000_000, 100_000_000])
    asked = []

    async def call_json(target, method, path, body=None, *, timeout=0, **kw):
        asked.append(path)
        now[0] += 2.0
        r = next(received, 100_000_000)
        return 200, ({"vm_state": "ALLOCATED"} if r is None else {"vm_state": "ALLOCATED", "received_bytes": r}), {}

    monkeypatch.setattr(remote_api, "call_json", call_json)
    progress = microvm_launch._UploadProgress("auto-x", clock=lambda: now[0])

    async def go():
        task = asyncio.create_task(progress.follow(("org", {}), "auto-x", 100_000_000))
        while len(asked) < 4:
            await asyncio.sleep(0.005)
        task.cancel()
        await progress.clear()

    asyncio.run(go())
    assert asked[0] == "/api/session/auto-x/vm"
    ups = [p["upload"] for p in published if p]
    assert [u["sent"] for u in ups][:3] == [10_000_000, 60_000_000, 100_000_000]
    assert ups[0]["bytes_per_s"] == 5_000_000 and ups[0]["eta_s"] == 18.0
    assert published[-1] == {}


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
