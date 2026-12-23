"""The switch for Autonomy's guides on the Synchronization page, driven through the real page.js in node."""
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
let on = false, fails = false; const sent = [];
global.fetch = async (url, init) => {
  if (url !== '/api/network/guides') throw new Error(url);
  if (init.method === 'POST') { sent.push(JSON.parse(init.body)); if (!fails) on = sent.at(-1).on; }
  return { ok: !(fails && init.method === 'POST'), json: async () => ({ ok: true, available: true, answered: true, on }) };
};
(async () => {
  const c = guidesControl(), seen = [], box = { checked: false };
  const look = () => seen.push([c.available, c.on, box.checked, Boolean(c.error)]);
  look(); await c.init(); look();
  box.checked = true; await c.change(box); look();
  fails = true; box.checked = false; await c.change(box); look();
  fails = false; box.checked = false; await c.change(box); look();
  console.log(JSON.stringify({ seen, sent }));
})();
"""


def test_the_switch_shows_what_is_stored_and_a_failure_changes_nothing():
    page = Path(__file__).resolve().parents[1] / "page.js"
    out = json.loads(subprocess.run(["node", "-e", _JS], env={**os.environ, "PAGE_JS": str(page)},
                                    capture_output=True, text=True, timeout=30, check=True).stdout)
    assert out["sent"] == [{"on": True}, {"on": False}, {"on": False}]
    assert out["seen"] == [
        [False, False, False, False],   # hidden until the dashboard has answered
        [True, False, False, False],
        [True, True, True, False],
        [True, True, True, True],       # not stored: the tick goes back, and it says so
        [True, False, False, False],
    ]
