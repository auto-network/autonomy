"""What the Synchronization page says while a computer stays on older session images (auto-u9a6r)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH")

_JS = r"""
global.window = {}; eval(require('fs').readFileSync(process.env.PAGE_JS, 'utf8'));
const renewal = { failed_since: '2026-12-23T18:54:32+00:00', reason: 'Building them failed.',
                  next_try_at: '2026-12-24T18:54:32+00:00', trying: false };
let answer = { state: 'ready', renewal: null }, ok = true; const calls = [];
global.fetch = async (url, init) => { calls.push((init.method || 'GET') + ' ' + url); return { ok, json: async () => answer }; };
(async () => {
  const c = imagesRenewal(), out = [];
  await c.init(); out.push(c.renewal);
  answer = { state: 'ready', renewal }; await c.load(); out.push(c.text());
  ok = false; await c.tryNow(); out.push(c.error, c.renewal.trying);
  ok = true; answer = { state: 'ready', renewal: { ...renewal, trying: true } }; await c.tryNow();
  out.push(c.error, c.renewal.trying, c.text(), Boolean(c.timer));
  answer = { state: 'ready', renewal: { ...renewal, waits: 'It waits for free disk space: 5 GB are free.' } }; await c.load();
  out.push(c.text(), Boolean(c.timer));
  answer = { state: 'ready', renewal: null }; await c.load(); out.push(c.renewal);
  c.destroy();
  console.log(JSON.stringify({ out, calls }));
})();
"""


def test_it_says_since_when_why_and_when_next_and_goes_when_built():
    page = Path(__file__).resolve().parents[1] / "page.js"
    got = json.loads(subprocess.run(
        ["node", "-e", _JS], capture_output=True, text=True, timeout=30, check=True,
        env={**os.environ, "PAGE_JS": str(page), "TZ": "UTC", "LC_ALL": "en_US.UTF-8"}).stdout)
    nothing, text, error, trying, no_error, now, building, looks, waits, goes_on, gone = got["out"]
    assert nothing is None and gone is None
    assert "has failed since Wednesday" in text and "Building them failed. It tries again by itself on Thursday" in text
    assert error == "It could not be started. Try again." and trying is False
    assert no_error == "" and now is True and looks is True and "tries again" not in building
    assert waits.endswith("Building them failed. It waits for free disk space: 5 GB are free.") and goes_on is True
    assert got["calls"][2:4] == ["POST /api/session-images/try"] * 2
