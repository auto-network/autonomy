"""What the page says of a removed computer until the network has let go of it."""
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
const at = Math.floor(Date.now() / 1000), row = (state, more) => ({machine_id: 'm', name: 'Old laptop', state,
  removed_at: at, until: 1798700000, next_try: null, ...more});
let removed = [];
global.fetch = async () => ({ ok: true, json: async () => ({ removed }) });
(async () => {
  const c = removedComputers(), out = [];
  const org = (slug) => (slug === 'reading-room' ? {name: 'Reading Room'} : undefined);
  for (const r of [row('ended'), row('ended', {organizations: ['reading-room']}), row('retrying', {next_try: 12}),
                   row('retrying', {next_try: 0}), row('ended', {untold: ['reading-room'], organizations: ['reading-room']}),
                   row('ended', {untold: ['reading-room', 'new']}), row('unsigned'), row('connected'), row('unknown'),
                   row('ended', {removed_at: at - 700}), row('ended', {removed_at: at - 700, untold: ['new']})]) {
    removed = [r]; await c.load();
    out.push(...c.rows.map((x) => [c.title(x, org), c.line(x), ...c.remains(x, org), c.unfinished(x) ? c.button(x, org) : '']));
    if (!c.rows.length) out.push(null);
  }
  console.log(JSON.stringify(out));
})();
"""


def test_it_never_says_removed_before_the_network_let_go():
    page = Path(__file__).resolve().parents[1] / "page.js"
    got = json.loads(subprocess.run(
        ["node", "-e", _JS], capture_output=True, text=True, timeout=30, check=True,
        env={**os.environ, "PAGE_JS": str(page), "TZ": "UTC", "LC_ALL": "en_US.UTF-8"}).stdout)
    gone = "Nobody who opens your address reaches Old laptop any more."
    still = "Somebody who opens your address can still reach Old laptop. "
    data = "What is already on it stays on it."
    addresses = "Until December 31, addresses of Reading Room may still lead to Old laptop."
    counts = ("Until December 31 Old laptop still counts as yours in %s: it can receive new notes, "
              "and start sessions where members have allowed that.")
    assert got == [
        ["Removed", gone, data, ""],
        ["Removed", gone, data, addresses, ""],
        ["Not disconnected yet", still + "Trying again in 12 seconds.", ""],
        ["Not disconnected yet", still + "Trying again now.", ""],
        ["Reading Room not told yet", gone, counts % "Reading Room", addresses, "Tell Reading Room"],
        ["Organizations not told yet", gone, counts % "Reading Room, new", "Tell the organizations"],
        ["Not disconnected yet", still + "Disconnect it with your password.", "Disconnect"],
        ["Still connected", "Somebody who opens your address can still reach Old laptop, until December 31 at the latest. "
         "Turn on your other computers to check again.", ""],
        ["May still be connected", "Somebody who opens your address may reach Old laptop until December 31. "
         "Turn on your other computers to find out.", ""],
        None,                   # through, and said for ten minutes
        ["new not told yet", gone, counts % "new", "Tell new"],
    ]
